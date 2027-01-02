"""Unit & integration tests for Phase 4 shadow deck gate (`deck_gate.py`)."""
from __future__ import annotations

import asyncio
import hashlib
import tempfile
from pathlib import Path
from typing import Any, Dict, List

import pytest
from pptx import Presentation

from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.held_deck import HeldDeck, HeldDeckCandidate
from backend.app.models.question import Question, generate_uuid
from backend.app.services.ingestion.deck_check import DECK_REASON
from backend.app.services.ingestion.deck_gate import (
    GATE_VERSION,
    evaluate_deck_gate,
    run_shadow_gate,
)
from backend.app.services.ingestion.question_extractor import QuestionExtractor
from backend.app.services.ingestion.slide_classifier import SlideClassifier


def _make_slides(
    *,
    question: int = 0,
    answer: int = 0,
    round_header: int = 0,
    other: int = 0,
) -> List[Dict[str, Any]]:
    slides: List[Dict[str, Any]] = []
    idx = 1
    for _ in range(round_header):
        slides.append({
            "slide_number": idx,
            "slide_type": "ROUND_HEADER",
            "title": f"Round {idx}",
            "extracted_text": f"Round {idx}",
            "speaker_notes": "",
            "shapes": [],
        })
        idx += 1
    for _ in range(question):
        slides.append({
            "slide_number": idx,
            "slide_type": "QUESTION",
            "title": f"Q{idx}",
            "extracted_text": f"Which element has atomic number {idx}?",
            "speaker_notes": "",
            "shapes": [],
        })
        idx += 1
    for _ in range(answer):
        slides.append({
            "slide_number": idx,
            "slide_type": "ANSWER",
            "title": f"Ans {idx}",
            "extracted_text": f"Answer: Element {idx}",
            "speaker_notes": "",
            "shapes": [],
        })
        idx += 1
    for _ in range(other):
        slides.append({
            "slide_number": idx,
            "slide_type": "CONTENT",
            "title": "Info",
            "extracted_text": "Welcome to the annual event schedule and rules overview.",
            "speaker_notes": "",
            "shapes": [],
        })
        idx += 1
    return slides


def _make_questions(n: int) -> List[Dict[str, Any]]:
    return [
        {
            "question_text": f"Synthetic question #{i + 1}?",
            "answer": f"Synthetic answer #{i + 1}",
            "question_format": "STANDARD_QA",
            "source_slide_range": f"Slide {i * 2 + 1}-{i * 2 + 2}",
            "anomalies_json": [],
        }
        for i in range(n)
    ]


# ------------------------------------------------------------------ NEAR_ZERO_YIELD

def test_near_zero_yield_threshold_and_slide_count_floor():
    # slide_count == 11 (below floor 12): NEAR_ZERO_YIELD must NOT fire even with 0..2 extracted
    slides_11 = _make_slides(question=6, answer=5)
    for count in (0, 1, 2):
        ev_11 = evaluate_deck_gate(
            filename="small_deck.pptx",
            slides=slides_11,
            extracted_questions=_make_questions(count),
        )
        assert "NEAR_ZERO_YIELD" not in ev_11.metrics["triggered_codes"]

    # slide_count == 15 with 1 extracted (pitch-like deck): fires NEAR_ZERO_YIELD with singular wording
    slides_15 = _make_slides(question=5, other=10)
    ev_15_one = evaluate_deck_gate(
        filename="pitch_one.pptx",
        slides=slides_15,
        extracted_questions=_make_questions(1),
    )
    assert ev_15_one.triggered is True
    assert ev_15_one.reason_code == "NEAR_ZERO_YIELD"
    assert ev_15_one.reason_text == "1 question extracted from 15 slides"

    # slide_count == 12 with 0 or 2 extracted: fires NEAR_ZERO_YIELD with plural wording
    slides_12 = _make_slides(question=6, answer=6)
    for count in (0, 2):
        ev_12 = evaluate_deck_gate(
            filename="low_extract.pptx",
            slides=slides_12,
            extracted_questions=_make_questions(count),
        )
        assert ev_12.triggered is True
        assert "NEAR_ZERO_YIELD" in ev_12.metrics["triggered_codes"]
        assert ev_12.reason_text == f"{count} questions extracted from 12 slides"

    # slide_count == 12 with 3 extracted: NEAR_ZERO_YIELD must NOT fire
    ev_12_three = evaluate_deck_gate(
        filename="three_extract.pptx",
        slides=slides_12,
        extracted_questions=_make_questions(3),
    )
    assert "NEAR_ZERO_YIELD" not in ev_12_three.metrics["triggered_codes"]


# ------------------------------------------------------------------ YIELD_GAP

def test_yield_gap_both_sides_and_question_slide_floor():
    # Floor: 9 QUESTION slides -> neither low (1/9=0.11) nor high (18/9=2.0) fires
    q9 = _make_slides(question=9, answer=9)
    ev_low_floor = evaluate_deck_gate(
        filename="floor_low.pptx",
        slides=q9,
        extracted_questions=_make_questions(1),
    )
    ev_high_floor = evaluate_deck_gate(
        filename="floor_high.pptx",
        slides=q9,
        extracted_questions=_make_questions(18),
    )
    assert "YIELD_GAP" not in ev_low_floor.metrics["triggered_codes"]
    assert "YIELD_GAP" not in ev_high_floor.metrics["triggered_codes"]

    # 10 QUESTION slides: low boundary <= 0.6 (6/10 = 0.6) fires; 7/10 = 0.7 does not
    q10 = _make_slides(question=10, answer=10)
    ev_low_hit = evaluate_deck_gate(
        filename="low_yield.pptx",
        slides=q10,
        extracted_questions=_make_questions(6),
    )
    ev_low_ok = evaluate_deck_gate(
        filename="low_ok.pptx",
        slides=q10,
        extracted_questions=_make_questions(7),
    )
    assert "YIELD_GAP" in ev_low_hit.metrics["triggered_codes"]
    assert "YIELD_GAP" not in ev_low_ok.metrics["triggered_codes"]

    # 10 QUESTION slides: high boundary >= 1.5 (15/10 = 1.5) fires; 14/10 = 1.4 does not
    ev_high_hit = evaluate_deck_gate(
        filename="high_yield.pptx",
        slides=q10,
        extracted_questions=_make_questions(15),
    )
    ev_high_ok = evaluate_deck_gate(
        filename="high_ok.pptx",
        slides=q10,
        extracted_questions=_make_questions(14),
    )
    assert "YIELD_GAP" in ev_high_hit.metrics["triggered_codes"]
    assert "YIELD_GAP" not in ev_high_ok.metrics["triggered_codes"]


# ------------------------------------------------------------------ SECRET_IN_DECK

def test_secret_in_deck_fires_on_single_hit_without_leaking_text():
    slides = _make_slides(question=10, answer=10)
    placeholder_email = "facilitator-demo@example.invalid"
    placeholder_secret = "DemoPass9876"
    slides.append({
        "slide_number": 99,
        "slide_type": "CONTENT",
        "title": "Portal access",
        "extracted_text": f"Login Email: {placeholder_email}\nPassword: {placeholder_secret}",
        "speaker_notes": "",
        "shapes": [],
    })
    ev = evaluate_deck_gate(
        filename="with_creds.pptx",
        slides=slides,
        extracted_questions=_make_questions(10),
    )
    assert ev.triggered is True
    assert ev.reason_code == "SECRET_IN_DECK"
    assert placeholder_email not in ev.reason_text
    assert placeholder_secret not in ev.reason_text

    # Quiz scoring phrases and trivia about the word "password" must NOT false-positive
    benign = _make_slides(question=10, answer=10)
    benign[0]["extracted_text"] = "+20 for direct, +10 for a pass. Pass rules apply."
    benign[1]["extracted_text"] = "Which film features the spoken password 'Fidelio'?"
    ev_benign = evaluate_deck_gate(
        filename="benign_quiz.pptx",
        slides=benign,
        extracted_questions=_make_questions(10),
    )
    assert "SECRET_IN_DECK" not in ev_benign.metrics["triggered_codes"]

    # Credentials header + login keyword without explicit '@' email or 'password:'
    cred_login_slides = _make_slides(question=8, answer=8)
    cred_login_slides.append({
        "slide_number": 9,
        "slide_type": "CONTENT",
        "title": "Demo Portal",
        "extracted_text": "Portal Credentials :\nLogin with sample_team_01 and sample_code_99",
        "speaker_notes": "",
        "shapes": [],
    })
    ev_cred_login = evaluate_deck_gate(
        filename="cred_login.pptx",
        slides=cred_login_slides,
        extracted_questions=_make_questions(8),
    )
    assert ev_cred_login.triggered is True
    assert ev_cred_login.reason_code == "SECRET_IN_DECK"
    assert "sample_team_01" not in ev_cred_login.reason_text
    assert "sample_code_99" not in ev_cred_login.reason_text

    # Speaker bio containing "Credentials:" without login context must NOT false-positive
    bio_slides = _make_slides(question=10, answer=10)
    bio_slides[0]["extracted_text"] = "Speaker Credentials: PhD in Astrophysics, Fellow of the Royal Society."
    ev_bio = evaluate_deck_gate(
        filename="speaker_bio.pptx",
        slides=bio_slides,
        extracted_questions=_make_questions(10),
    )
    assert "SECRET_IN_DECK" not in ev_bio.metrics["triggered_codes"]


# ------------------------------------------------------------------ BULK_FAULT

def test_bulk_fault_adopts_pr114_deck_check():
    slides = _make_slides(question=8, answer=8)
    ev = evaluate_deck_gate(
        filename="bulk_fault.pptx",
        slides=slides,
        extracted_questions=_make_questions(8),
        deck_check={
            "whole_deck_held": True,
            "questions": 8,
            "questions_without_answer": 6,
            "answer_slides_without_question": [4, 7],
            "held": 8,
        },
    )
    assert ev.triggered is True
    assert ev.reason_code == "BULK_FAULT"
    assert DECK_REASON in ev.reason_text

    ev_clean = evaluate_deck_gate(
        filename="bulk_ok.pptx",
        slides=slides,
        extracted_questions=_make_questions(8),
        deck_check={"whole_deck_held": False, "questions": 8, "questions_without_answer": 0},
    )
    assert ev_clean.triggered is False


# ------------------------------------------------------------------ NO_ANSWER_LAYER reconciliation

def test_no_answer_layer_overlaps_pr114_so_pr114_wins():
    """Confirm NO_ANSWER_LAYER (QUESTION>=5 & ANSWER+ANSWER_TRANSITION==0) and PR #114
    can fire on the exact same deck; therefore NO_ANSWER_LAYER is dropped cleanly."""
    slides: List[Dict[str, Any]] = []
    for i in range(6):
        q_num = i + 1
        q_text = (
            f"Q{q_num}. Which historic strait separates Asia from North America near Alaska and Russia?"
            if i % 2 == 0
            else f"Q{q_num}. Identify the scientist who formulated the planetary laws of motion?"
        )
        slides.append({
            "slide_number": q_num,
            "title": f"Q{q_num}",
            "extracted_text": q_text,
            "speaker_notes": "",
            "image_paths": [],
            "shapes": [
                {"id": 1, "type": "TEXT_BOX", "text": q_text},
            ],
        })

    types = SlideClassifier().classify_deck(slides)
    for s, st in zip(slides, types):
        s["slide_type"] = st

    q_slides = sum(1 for s in slides if s["slide_type"] == "QUESTION")
    a_plus_t = sum(1 for s in slides if s["slide_type"] in ("ANSWER", "ANSWER_TRANSITION"))
    assert q_slides >= 5 and a_plus_t == 0  # NO_ANSWER_LAYER condition is satisfied

    extractor = QuestionExtractor()
    qs = extractor.extract_from_slides(slides, doc_title="No Answer Deck", doc_year=2025)
    assert extractor.deck_check is not None
    assert extractor.deck_check["whole_deck_held"] is True  # PR #114 ALSO fires on the exact same deck!

    ev = evaluate_deck_gate(
        filename="overlap_check.pptx",
        slides=slides,
        extracted_questions=qs,
        deck_check=extractor.deck_check,
        analysis=extractor._last_analysis,
    )
    assert "NO_ANSWER_LAYER" not in ev.metrics["triggered_codes"]
    assert "BULK_FAULT" in ev.metrics["triggered_codes"]


# ------------------------------------------------------------------ Shadow persistence + non-interference

def test_shadow_gate_writes_shadow_row_without_modifying_pipeline(monkeypatch):
    """Run IngestionPipeline in explicit shadow mode on a NEAR_ZERO_YIELD deck and verify
    Document completes normally while HeldDeck is recorded cleanly as status='shadow'."""
    from backend.app.config import settings
    from backend.app.services.ingestion.pipeline import IngestionPipeline

    monkeypatch.setattr(settings, "DECK_GATE_MODE", "shadow")

    prs = Presentation()
    blank = prs.slide_layouts[1]
    for i in range(14):
        s = prs.slides.add_slide(blank)
        s.shapes.title.text = f"Agenda Item {i + 1}"
        s.placeholders[1].text = f"Quarterly logistics update and briefing section {i + 1}."

    with tempfile.TemporaryDirectory(prefix="qshala_shadow_test_") as tmpdir:
        deck_path = Path(tmpdir) / "briefing_non_quiz.pptx"
        prs.save(str(deck_path))
        sha = hashlib.sha256(deck_path.read_bytes()).hexdigest()

        doc_id = generate_uuid()
        db = SessionLocal()
        try:
            doc = Document(
                id=doc_id,
                filename="briefing_non_quiz.pptx",
                title="Briefing Non Quiz",
                file_type="pptx",
                storage_path=str(deck_path),
                source="MANUAL",
                file_sha256=sha,
                processing_status="PENDING",
            )
            db.add(doc)
            db.commit()
        finally:
            db.close()

        monkeypatch.setattr("backend.app.services.ingestion.pipeline.USE_QSHALA_TAGGER", False)

        db = SessionLocal()
        try:
            pipeline = IngestionPipeline(db=db)
            asyncio.run(pipeline.run(doc_id))
        finally:
            db.close()

        verify = SessionLocal()
        try:
            shadow_rows = (
                verify.query(HeldDeck)
                .filter(HeldDeck.document_id == doc_id, HeldDeck.status == "shadow")
                .all()
            )
            assert len(shadow_rows) == 1
            row = shadow_rows[0]
            assert row.gate_version == GATE_VERSION
            assert row.reason_code == "NEAR_ZERO_YIELD"
            assert row.slide_count == 14
            assert verify.query(Question).filter(Question.document_id == doc_id).count() == 0
        finally:
            verify.close()


def test_run_shadow_gate_swallows_errors_and_never_aborts_caller():
    slides = _make_slides(question=10, answer=10)
    qs = _make_questions(1)

    class _BoomSession:
        def begin_nested(self):
            raise RuntimeError("simulated shadow DB write failure")

    # Must return None and never raise
    res = run_shadow_gate(
        _BoomSession(),  # type: ignore[arg-type]
        doc=type("D", (), {"id": "doc-x", "filename": "x.pptx", "file_sha256": "b" * 64})(),
        slides=slides,
        extracted_questions=qs,
    )
    assert res is None


def test_shadow_gate_falls_back_to_raw_uploads_r2_when_storage_path_deleted():
    """Simulate Cloud Run worker cleanup (`DELETE_RAW_DECK_AFTER_PARSE`) deleting local disk
    before shadow gate pinning: pinning must fall back to server-side copy from `raw-uploads/<doc_id><ext>`."""
    from backend.app.services.storage.r2_storage import CloudflareR2Service

    payload = b"synthetic-worker-deck-bytes"
    sha = hashlib.sha256(payload).hexdigest()
    doc_id = generate_uuid()
    raw_key = f"raw-uploads/{doc_id}.pptx"

    class _FakeWorkerR2:
        is_configured = True

        def __init__(self):
            self.objects = {raw_key: payload}

        def object_exists(self, key: str) -> bool:
            return key.lstrip("/").replace("\\", "/") in self.objects

        def pin_quarantine_source(
            self,
            source_sha256: str,
            filename: str,
            *,
            file_path=None,
            data=None,
            source_r2_key=None,
        ) -> str:
            key = CloudflareR2Service.quarantine_key(self, source_sha256, filename)
            if key not in self.objects:
                assert source_r2_key is not None
                clean_src = source_r2_key.lstrip("/").replace("\\", "/")
                self.objects[key] = self.objects[clean_src]
            return key

    fake_r2 = _FakeWorkerR2()
    slides = _make_slides(question=10, answer=10)
    qs = _make_questions(1)  # triggers NEAR_ZERO_YIELD (<3 extracted, >=12 slides)

    db = SessionLocal()
    try:
        doc = Document(
            id=doc_id,
            filename="worker_deck.pptx",
            title="Worker Deck",
            file_type="pptx",
            storage_path="/nonexistent/deleted-by-worker/worker_deck.pptx",
            file_sha256=sha,
        )
        db.add(doc)
        db.commit()

        run_shadow_gate(
            db,
            doc=doc,
            slides=slides,
            extracted_questions=qs,
            source_path=doc.storage_path,
            source_sha256=sha,
            r2=fake_r2,
        )
        db.commit()
    finally:
        db.close()

    verify = SessionLocal()
    try:
        row = (
            verify.query(HeldDeck)
            .filter(HeldDeck.document_id == doc_id, HeldDeck.status == "shadow")
            .one()
        )
        expected_key = f"quarantine/{sha}/worker_deck.pptx"
        assert row.quarantine_r2_key == expected_key
        assert fake_r2.objects[expected_key] == payload
    finally:
        verify.close()


def test_zero_questions_and_small_bulk_fault_edge_cases():
    # Short 5-slide 0-question deck must trigger ZERO_QUESTIONS (previously escaped >=12 floor)
    slides_5 = _make_slides(other=5)
    ev_5 = evaluate_deck_gate(filename="short_empty.pptx", slides=slides_5, extracted_questions=[])
    assert ev_5.triggered is True
    assert ev_5.reason_code == "ZERO_QUESTIONS"
    assert ev_5.reason_text == "0 questions extracted from 5 slides"

    # Small 2-question deck with 100% unanswered must trigger whole_deck_held -> BULK_FAULT
    from backend.app.services.ingestion.deck_check import check_deck
    unanswered_2 = [
        {"question_text": "Synthetic question A?", "answer": "", "source_slide_range": "1-2"},
        {"question_text": "Synthetic question B?", "answer": "", "source_slide_range": "3-4"},
    ]
    fake_analysis = type("A", (), {"roles": {}, "units": []})()
    dc2 = check_deck(fake_analysis, unanswered_2, [])
    assert dc2 is not None and dc2["whole_deck_held"] is True
    ev_small_bulk = evaluate_deck_gate(
        filename="two_unanswered.pptx",
        slides=_make_slides(question=2),
        extracted_questions=unanswered_2,
        deck_check=dc2,
    )
    assert ev_small_bulk.triggered is True
    assert ev_small_bulk.reason_code == "BULK_FAULT"


def test_blocking_hold_mode_stops_deck_before_questions_and_allows_reupload(monkeypatch):
    """When DECK_GATE_MODE='hold', a failing deck is held before creating Question/Slide rows,
    sets Document/IngestionJob status to HELD, and can be re-uploaded under the same filename."""
    from backend.app.config import settings
    from backend.app.models.document import Slide
    from backend.app.models.job import IngestionJob
    from backend.app.services.deck_names import existing_deck_names, find_deck_in_index
    from backend.app.services.ingestion.pipeline import INGESTION_STATUS_REGISTRY, IngestionPipeline
    from backend.worker import _write_terminal_job_status

    monkeypatch.setattr(settings, "DECK_GATE_MODE", "hold")
    monkeypatch.setattr("backend.app.services.ingestion.pipeline.USE_QSHALA_TAGGER", False)

    prs = Presentation()
    blank = prs.slide_layouts[1]
    for i in range(14):
        s = prs.slides.add_slide(blank)
        s.shapes.title.text = f"Briefing Topic {i + 1}"
        s.placeholders[1].text = f"Overview agenda item {i + 1} without questions."

    with tempfile.TemporaryDirectory(prefix="qshala_hold_mode_") as tmpdir:
        deck_path = Path(tmpdir) / "briefing_hold_mode.pptx"
        prs.save(str(deck_path))
        sha = hashlib.sha256(deck_path.read_bytes()).hexdigest()

        def _upload_and_run():
            doc_id = generate_uuid()
            job_id = generate_uuid()
            db = SessionLocal()
            try:
                db.add(
                    Document(
                        id=doc_id,
                        filename="briefing_hold_mode.pptx",
                        title="Briefing Hold Mode",
                        file_type="pptx",
                        storage_path=str(deck_path),
                        file_sha256=sha,
                    )
                )
                db.add(
                    IngestionJob(
                        id=job_id,
                        source_type="MANUAL_UPLOAD",
                        filename="briefing_hold_mode.pptx",
                        status="PROCESSING",
                        document_id=doc_id,
                    )
                )
                db.commit()
            finally:
                db.close()

            asyncio.run(IngestionPipeline().run(doc_id))
            _write_terminal_job_status(doc_id, job_id=job_id)
            return doc_id, job_id

        doc_id_1, job_id_1 = _upload_and_run()
        reg1 = INGESTION_STATUS_REGISTRY.get(doc_id_1) or {}
        assert reg1.get("status") == "HELD"
        assert any("Pre-parser" in e.get("msg", "") for e in reg1.get("events") or [])

        verify = SessionLocal()
        try:
            doc1 = verify.get(Document, doc_id_1)
            job1 = verify.get(IngestionJob, job_id_1)
            assert doc1 is not None and doc1.processing_status == "HELD"
            assert doc1.question_count == 0
            assert job1 is not None and job1.status == "HELD"
            assert verify.query(Slide).filter(Slide.document_id == doc_id_1).count() == 0
            assert verify.query(Question).filter(Question.document_id == doc_id_1).count() == 0
            held_rows = verify.query(HeldDeck).filter(HeldDeck.source_sha256 == sha, HeldDeck.status == "held").all()
            assert len(held_rows) == 1
            assert held_rows[0].reason_code == "NEAR_ZERO_YIELD"
            # Held document must NOT block re-uploading a file with the same filename
            assert find_deck_in_index(existing_deck_names(verify), "briefing_hold_mode.pptx") is None
        finally:
            verify.close()

        # Re-uploading same SHA must supersede the first open hold instead of duplicating it
        doc_id_2, _ = _upload_and_run()
        verify2 = SessionLocal()
        try:
            active_holds = verify2.query(HeldDeck).filter(HeldDeck.source_sha256 == sha, HeldDeck.status == "held").all()
            superseded = verify2.query(HeldDeck).filter(HeldDeck.document_id == doc_id_1).one()
            assert len(active_holds) == 1
            assert active_holds[0].document_id == doc_id_2
            assert superseded.status == "resolved_deleted"
        finally:
            verify2.close()
