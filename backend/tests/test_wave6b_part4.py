"""Regression tests for Wave 6B Part 4 (OCR vs visual-description leak extraction & deduplicator hardening)."""
import uuid

import numpy as np

from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.question import Question
from backend.app.services.deduplication.deduplicator import Deduplicator
from backend.app.services.ingestion.anomaly_rules import (
    HIGH,
    LOW,
    MEDIUM,
    anomaly_codes,
    extract_ocr_text,
)


def _row(**kw):
    base = {
        "question_format": "VISUAL_CLUE",
        "question_text": "Identify this company.",
        "answer": "Fastag",
        "options": None,
        "format_payload": {"type": "VISUAL_CLUE"},
        "question_images": ["https://cdn.example/q1.png"],
        "answer_images": [],
        "topic": "Business",
        "subtopic": "Brands",
        "visual_clues": None,
    }
    base.update(kw)
    return base


def test_extract_ocr_text_ignores_visual_description_and_no_text_markers():
    vc_none = (
        "There is no text visible on the image. "
        "The visual content shows a bronze statue of Steve Jobs holding a phone."
    )
    assert extract_ocr_text(vc_none) == ""
    assert "VISUAL_ANSWER_IN_IMAGE" not in anomaly_codes(
        _row(answer="Steve Jobs", visual_clues=vc_none)
    )

    vc_md = (
        "### 1. Text Transcription (OCR)\n"
        "* No text or captions are visible in this image.\n\n"
        "**2. Visual Content & Quiz Clues:**\n"
        "The World Bank headquarters facade."
    )
    assert extract_ocr_text(vc_md) == ""
    assert "VISUAL_ANSWER_IN_IMAGE" not in anomaly_codes(
        _row(answer="The World Bank", visual_clues=vc_md)
    )

    vc_desc_only = (
        "nearmap current clear change\n"
        "This aerial image shows a massive solar farm near Disney World in Florida."
    )
    assert extract_ocr_text(vc_desc_only) == "nearmap current clear change"
    assert "VISUAL_ANSWER_IN_IMAGE" not in anomaly_codes(
        _row(answer="Disney", visual_clues=vc_desc_only)
    )


def test_visual_ocr_exact_and_partial_leak_detection():
    vc_exact = "Text transcription: FASTag, Easy to Cruise.\nVisual description: Official logo."
    assert anomaly_codes(_row(answer="Fastag", visual_clues=vc_exact))["VISUAL_ANSWER_IN_IMAGE"] == LOW

    # Slash alternative verbatim in OCR is detected too (LOW: information only, never a hold)
    vc_alt = "### 1. Text Transcription\n* **Plassey**\n### 2. Visual Description\nHistorical map."
    assert anomaly_codes(
        _row(answer="Plassey/ Battle of Plassey", question_text="Which 1757 engagement?", visual_clues=vc_alt)
    )["VISUAL_ANSWER_IN_IMAGE"] == LOW

    # Numeric-only date watermark must not false-positive
    vc_num = "### 1. Text Transcription\n* 2020\n### 2. Visual Description\nStamp."
    assert "VISUAL_ANSWER_IN_IMAGE" not in anomaly_codes(
        _row(answer="2020", question_text="Which year did this happen?", visual_clues=vc_num)
    )

    # Multi-token partial overlap -> MEDIUM (kept in separate partial review batch)
    vc_partial = "OCR text: INCOME TAX-150 YEARS OF BUILDING INDIA, CHANAKYA"
    codes = anomaly_codes(
        _row(answer="Income tax & Chanakya", question_text="To celebrate 150 years of a fiscal concept in 2010", visual_clues=vc_partial)
    )
    assert codes.get("VISUAL_ANSWER_PARTIAL_OCR") == MEDIUM
    assert "VISUAL_ANSWER_IN_IMAGE" not in codes


def test_disjoint_answers_rejected_even_above_0_97_when_stems_differ():
    assert not Deduplicator.is_plausible_semantic_duplicate(
        "This video features an example from Warren Buffett on inflation.",
        "Inflation",
        "This video features an example from Warren Buffett on Punjab National Bank.",
        "Punjab National Bank",
        0.985,
        0.92,
    )
    assert Deduplicator.is_plausible_semantic_duplicate(
        "What flagship prize is awarded annually in Stockholm for physics?",
        "Nobel Prize",
        "What flagship prize is awarded annually in Stockholm for physics?",
        "Alfred Nobel Award",
        0.99,
        0.92,
    )


def test_dedup_excludes_confirmed_duplicate_and_follows_chains():
    db = SessionLocal()
    doc1 = str(uuid.uuid4())
    doc2 = str(uuid.uuid4())
    q_root_id = str(uuid.uuid4())
    q_chain_id = str(uuid.uuid4())
    q_conf_id = str(uuid.uuid4())
    vec = (np.ones(768, dtype=np.float32) / np.sqrt(768)).tolist()
    try:
        db.add_all([
            Document(id=doc1, filename="d1.pptx", title="Deck 1", file_type="pptx", storage_path="x", processing_status="COMPLETED"),
            Document(id=doc2, filename="d2.pptx", title="Deck 2", file_type="pptx", storage_path="x", processing_status="COMPLETED"),
        ])
        db.flush()
        db.add(Question(
            id=q_root_id, document_id=doc1,
            content_hash=Deduplicator.compute_hash("Which sovereign wealth fund manages Norway oil revenues?", "Government Pension Fund Global"),
            question_text="Which sovereign wealth fund manages Norway oil revenues?",
            answer="Government Pension Fund Global",
            topic="Finance",
            duplicate_status="UNIQUE",
            embedding=vec,
        ))
        db.flush()
        db.add(Question(
            id=q_chain_id, document_id=doc1,
            content_hash=Deduplicator.compute_hash("Name Norway's sovereign wealth fund backed by petroleum income?", "Government Pension Fund Global"),
            question_text="Name Norway's sovereign wealth fund backed by petroleum income?",
            answer="Government Pension Fund Global",
            topic="Finance",
            duplicate_status="POSSIBLE_DUPLICATE",
            duplicate_of_id=q_root_id,
            embedding=vec,
        ))
        db.add(Question(
            id=q_conf_id, document_id=doc2,
            content_hash=Deduplicator.compute_hash("Which fund invests Norway's oil surplus globally?", "Norway Oil Fund"),
            question_text="Which fund invests Norway's oil surplus globally?",
            answer="Norway Oil Fund",
            topic="Finance",
            duplicate_status="CONFIRMED_DUPLICATE",
            duplicate_of_id=q_root_id,
            embedding=vec,
        ))
        db.commit()

        assert Deduplicator._resolve_canonical_target(db, q_chain_id) == q_root_id

        dedup = Deduplicator()
        cand = {
            "question_text": "Which fund invests Norway's oil surplus globally for citizens?",
            "answer": "Norway Oil Fund",
            "question_format": "STANDARD_QA",
        }
        kept, _, _ = dedup.deduplicate_batch(db, [cand], [vec], str(uuid.uuid4()), threshold=0.92)
        assert len(kept) == 1
        assert kept[0]["duplicate_status"] == "POSSIBLE_DUPLICATE"
        assert kept[0]["duplicate_of_id"] == q_root_id
        assert kept[0]["duplicate_of_id"] != q_conf_id
    finally:
        db.query(Question).filter(Question.id.in_([q_conf_id, q_chain_id, q_root_id])).delete(synchronize_session=False)
        db.query(Document).filter(Document.id.in_([doc1, doc2])).delete(synchronize_session=False)
        db.commit()
        db.close()


def test_visual_answer_in_image_is_information_only_never_high():
    # Owner rule (31 Dec 2026): a picture may show the answer or the company, so the question may stay live.
    vc = "Text transcription: FASTag, Easy to Cruise.\nVisual description: Official logo."
    codes = anomaly_codes(_row(answer="Fastag", visual_clues=vc))
    assert codes["VISUAL_ANSWER_IN_IMAGE"] == LOW
    assert HIGH not in codes.values()
