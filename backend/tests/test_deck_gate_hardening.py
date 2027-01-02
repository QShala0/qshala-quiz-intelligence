"""Gaps found when the blocking deck gate was verified: credential text must never be stored or ingested, and a held
deck must behave as a finished state everywhere."""
import asyncio
import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pptx import Presentation

from backend.app.config import settings
from backend.app.database import SessionLocal, engine
from backend.app.main import app
from backend.app.models.document import Document, Slide
from backend.app.models.held_deck import HeldDeck, HeldDeckCandidate
from backend.app.models.job import IngestionJob
from backend.app.models.question import Question
from backend.app.models.sharepoint import SharePointFile
from backend.app.services.ingestion import deck_gate
from backend.app.services.ingestion.pipeline import INGESTION_STATUS_REGISTRY, IngestionPipeline
from backend.app.services.ingestion.pre_parser import run_pre_parser, scan_pptx_raw_slides
from backend.app.services.sharepoint import importer

SECRET = "SyntheticPass99!"


@pytest.fixture
def made():
    """Ids created by the test; only these rows are removed afterwards."""
    ids = {"docs": [], "jobs": [], "sp": []}
    yield ids
    db = SessionLocal()
    try:
        for held in db.query(HeldDeck).filter(HeldDeck.document_id.in_(ids["docs"])).all():
            db.delete(held)
        db.query(IngestionJob).filter(IngestionJob.id.in_(ids["jobs"])).delete(synchronize_session=False)
        db.query(Question).filter(Question.document_id.in_(ids["docs"])).delete(synchronize_session=False)
        for doc in db.query(Document).filter(Document.id.in_(ids["docs"])).all():
            db.delete(doc)
        db.query(SharePointFile).filter(SharePointFile.id.in_(ids["sp"])).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _deck(path: Path, runs, order=None) -> Path:
    """Ten question and answer pairs; the body of slide 5 is made of `runs`, one text run each."""
    prs = Presentation()
    for i in range(10):
        for title, body in ((f"Question {i + 1}", f"Which synthetic city number {i} is on the map?"), ("Answer", f"City {i}")):
            slide = prs.slides.add_slide(prs.slide_layouts[1])
            slide.shapes.title.text = title
            frame = slide.placeholders[1].text_frame
            if len(prs.slides) == 5:
                for run in runs:
                    frame.paragraphs[0].add_run().text = run
            else:
                frame.text = body
    if order:
        ids = prs.slides._sldIdLst
        items = list(ids)
        for item in items:
            ids.remove(item)
        for i in order:
            ids.append(items[i])
    prs.save(str(path))
    return path


def _doc(made, path, **kw) -> str:
    doc_id = str(uuid.uuid4())
    made["docs"].append(doc_id)
    db = SessionLocal()
    try:
        db.add(Document(**{"id": doc_id, "filename": Path(path).name, "title": "Hardening", "file_type": "pptx",
                           "storage_path": str(path), **kw}))
        db.commit()
    finally:
        db.close()
    return doc_id


def _ingest(monkeypatch, made, path, mode="hold") -> str:
    monkeypatch.setattr(settings, "DECK_GATE_MODE", mode)
    monkeypatch.setattr("backend.app.services.ingestion.pipeline.USE_QSHALA_TAGGER", False)
    doc_id = _doc(made, path)
    asyncio.run(IngestionPipeline().run(doc_id))
    return doc_id


def test_pre_parser_reads_a_password_label_split_across_runs(tmp_path):
    deck = _deck(tmp_path / "split.pptx", ["Which portal opens with Pass", "word: ", SECRET, " at the venue?"])
    res = run_pre_parser(file_path=str(deck), file_ext=".pptx", filename=deck.name)
    assert res.reason_code == "SECRET_IN_DECK"
    assert res.secret_slides == ["5"]


def test_pre_parser_numbers_slides_in_the_order_people_see(tmp_path):
    deck = _deck(tmp_path / "moved.pptx", ["Password: ", SECRET], order=[4, *range(4), *range(5, 20)])
    assert run_pre_parser(file_path=str(deck), file_ext=".pptx").secret_slides == ["1"]
    assert len(scan_pptx_raw_slides(str(deck))) == 20


def test_secret_found_only_by_the_deck_gate_stores_no_candidate_text(tmp_path, monkeypatch, made):
    """Second line of defence: even when the pre-parser misses it, no candidate may carry the credential."""
    from backend.app.services.ingestion import pre_parser
    monkeypatch.setattr(pre_parser, "slide_has_secret", lambda slide: False)
    doc_id = _ingest(monkeypatch, made, _deck(tmp_path / "late.pptx", ["Which site has Password: ", SECRET, " on it?"]))
    db = SessionLocal()
    try:
        held = db.query(HeldDeck).filter(HeldDeck.document_id == doc_id).one()
        assert (held.status, held.reason_code, held.candidate_count) == ("held", "SECRET_IN_DECK", 0)
        assert db.query(HeldDeckCandidate).filter(HeldDeckCandidate.held_deck_id == held.id).count() == 0
        assert SECRET not in held.reason_text
    finally:
        db.close()


def test_deck_is_not_ingested_when_the_hold_cannot_be_saved(tmp_path, monkeypatch, made, caplog):
    def _boom(*a, **k):
        raise RuntimeError(f"insert failed, parameters: {SECRET}")
    monkeypatch.setattr(deck_gate, "record_held_deck", _boom)
    doc_id = _ingest(monkeypatch, made, _deck(tmp_path / "fault.pptx", ["Password: ", SECRET]))
    db = SessionLocal()
    try:
        doc = db.get(Document, doc_id)
        assert doc.processing_status == "FAILED"
        assert "nothing was imported" in doc.processing_error
        assert db.query(Question).filter(Question.document_id == doc_id).count() == 0
        assert db.query(Slide).filter(Slide.document_id == doc_id).count() == 0
    finally:
        db.close()
    assert SECRET not in caplog.text
    assert SECRET not in str(INGESTION_STATUS_REGISTRY[doc_id])


def test_shadow_mode_records_a_secret_deck_once(tmp_path, monkeypatch, made):
    doc_id = _ingest(monkeypatch, made, _deck(tmp_path / "shadow.pptx", ["Password: ", SECRET]), mode="shadow")
    db = SessionLocal()
    try:
        rows = db.query(HeldDeck).filter(HeldDeck.document_id == doc_id).all()
        assert [(r.status, r.reason_code) for r in rows] == [("shadow", "SECRET_IN_DECK")]
        assert db.get(Document, doc_id).processing_status == "COMPLETED"
    finally:
        db.close()


def test_cancelling_a_held_deck_changes_nothing(tmp_path, made):
    doc_id = _doc(made, tmp_path / "held.pptx", processing_status="HELD")
    job_id = str(uuid.uuid4())
    made["jobs"].append(job_id)
    db = SessionLocal()
    try:
        db.add(IngestionJob(id=job_id, source_type="MANUAL_UPLOAD", filename="held.pptx", status="HELD", document_id=doc_id))
        db.commit()
    finally:
        db.close()
    client = TestClient(app)
    assert client.post(f"/api/v1/jobs/{job_id}/cancel").json()["job"]["status"] == "HELD"
    assert client.post(f"/api/v1/documents/{doc_id}/cancel").status_code == 409
    db = SessionLocal()
    try:
        assert db.get(Document, doc_id).processing_status == "HELD"
        assert db.get(IngestionJob, job_id).status == "HELD"
    finally:
        db.close()


@pytest.mark.parametrize("sync_status", ["QUEUED", "HELD"])
def test_sharepoint_shows_a_held_deck_until_it_is_discarded_or_changed(tmp_path, made, sync_status):
    sp_id = f"sp-{uuid.uuid4()}"
    made["sp"].append(sp_id)
    name = f"{sp_id}.pptx"
    db = SessionLocal()
    try:
        db.add(SharePointFile(id=sp_id, name=name, etag="e1", sync_status=sync_status))
        db.commit()
        doc_id = _doc(made, tmp_path / name, processing_status="HELD", sharepoint_file_id=sp_id)
        hold = HeldDeck(filename=name, source_sha256="a" * 64, parser_version="t", gate_version="t",
                        reason_code="YIELD_GAP", reason_text="t", status="held", document_id=doc_id)
        db.add(hold)
        db.commit()

        def status(etag="e1"):
            cand = {"id": sp_id, "name": name, "size": 1, "etag": etag}
            importer.classify(db, [cand])
            return cand["status"]

        assert status() == "HELD"
        assert "HELD" not in importer._WANTED_ALWAYS      # a folder import must not fetch held decks again
        assert status("e2") == "CHANGED"                  # the deck was fixed in SharePoint
        hold.status = "resolved_deleted"
        db.commit()
        assert status() == "NEW"
    finally:
        db.close()


def test_gate_cli_switches_r2_off_even_when_it_is_configured():
    """A developer's .env configures R2, and blank variables do not override it, so the script must clear the settings."""
    root = Path(__file__).resolve().parents[2]
    code = (
        "import runpy; from backend.app.config import settings as s\n"
        "for n in ('R2_ACCOUNT_ID','R2_ACCESS_KEY_ID','R2_SECRET_ACCESS_KEY','R2_BUCKET_NAME','R2_PUBLIC_BASE_URL'):\n"
        "    setattr(s, n, 'x')\n"
        "runpy.run_path('backend/scripts/gate_check_deck.py', run_name='cli')\n"
        "from backend.app.services.storage.r2_storage import get_media_storage\n"
        "assert get_media_storage() is None and not s.GEMINI_API_KEY; print('r2 off')"
    )
    env = {**os.environ, "STARTUP_MAINTENANCE_MODE": "off", "REQUIRE_POSTGRES": "0", "DATABASE_URL": "sqlite:///:memory:"}
    out = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True, timeout=120)
    assert "r2 off" in out.stdout, out.stderr[-800:]


@pytest.mark.parametrize("answer, held", [("", True), ("Mars", False)])
def test_deck_with_one_question_is_held_only_when_it_has_no_answer(answer, held):
    ev = deck_gate.evaluate_deck_gate(
        filename="one.pptx", slides=[{"slide_number": 1, "slide_type": "QUESTION", "extracted_text": "Which planet is red?"}],
        extracted_questions=[{"question_text": "Which planet is red?", "answer": answer}], deck_check={"whole_deck_held": False})
    assert ev.triggered is held
    assert ev.reason_code == ("BULK_FAULT" if held else None)


def _tables_containing(needle: str):
    """Every table with the text anywhere in it, so a new place to store slide text cannot slip past this test."""
    con = sqlite3.connect(engine.url.database)
    try:
        tables = [r[0] for r in con.execute("select name from sqlite_master where type = 'table'")]
        return [t for t in tables if any(needle in repr(row) for row in con.execute(f'select * from "{t}"'))]
    finally:
        con.close()


@pytest.mark.parametrize("mode", ["hold", "shadow", "off"])
@pytest.mark.parametrize("pre_parser_sees_it", [True, False])
def test_credentials_are_never_stored_logged_or_sent_to_ai(tmp_path, monkeypatch, made, caplog, mode, pre_parser_sees_it):
    from backend.app.services.ai.local_provider import LocalEmbeddingProvider, LocalLLMProvider
    from backend.app.services.ingestion import pre_parser
    secret = f"Leak{uuid.uuid4().hex[:10]}!"
    if not pre_parser_sees_it:
        monkeypatch.setattr(pre_parser, "slide_has_secret", lambda slide: False)
    sent = []
    for cls in (LocalEmbeddingProvider, LocalLLMProvider):
        for name in [n for n in dir(cls) if not n.startswith("_") and asyncio.iscoroutinefunction(getattr(cls, n))]:
            def spy(original):
                async def call(self, *a, **k):
                    sent.append(repr((a, k)))
                    return await original(self, *a, **k)
                return call
            monkeypatch.setattr(cls, name, spy(getattr(cls, name)))
    caplog.set_level("DEBUG")

    deck = _deck(tmp_path / f"{mode}.pptx", ["Which portal uses login: quiz.master@example.invalid Password: ", secret, " today?"])
    doc_id = _ingest(monkeypatch, made, deck, mode=mode)

    assert _tables_containing(secret) == []
    assert secret not in caplog.text
    assert secret not in str(INGESTION_STATUS_REGISTRY[doc_id])
    assert not any(secret in call for call in sent)
    db = SessionLocal()
    try:
        assert db.get(Document, doc_id).processing_status == ("HELD" if mode == "hold" else "COMPLETED")
        held = db.query(HeldDeck).filter(HeldDeck.document_id == doc_id).all()
        assert [(h.status, h.reason_code) for h in held] == ([] if mode == "off" else [
            ("held" if mode == "hold" else "shadow", "SECRET_IN_DECK")])
        if mode != "hold":                                   # only the slide with the credential is lost
            assert db.query(Question).filter(Question.document_id == doc_id).count() == 9
            assert db.query(Slide).filter(Slide.document_id == doc_id).count() == 20
            assert sent, "the spy must have seen the other questions"
    finally:
        db.close()


def test_redaction_blanks_the_whole_slide_and_leaves_others_alone():
    clean = {"slide_number": 1, "title": "Q1", "extracted_text": "Which planet is red?", "shapes": [{"text": "x"}]}
    leaky = {"slide_number": 2, "title": "T", "extracted_text": "Password: abc123", "speaker_notes": "n", "hidden": True,
             "image_paths": ["/a.png"], "has_images": True, "shapes": [{"text": "Password: abc123"}], "metadata_json": {"image_count": 1}}
    before = dict(clean)
    assert deck_gate.redact_secret_slides([clean, leaky]) == [2]
    assert clean == before
    assert "abc123" not in str(leaky) and leaky["image_paths"] == [] and leaky["hidden"] is True
    assert deck_gate.slide_has_secret(leaky)
    assert deck_gate.redact_secret_slides([clean], known=["1"]) == [1]


def test_salvaged_deck_leaves_held_so_its_questions_can_be_used(tmp_path, monkeypatch, made):
    """Search, the quiz builder and the deck list read COMPLETED documents, so a salvaged deck must not stay HELD."""
    from backend.app.services.held_decks_service import salvage_held_candidates
    deck = _deck(tmp_path / "salvage.pptx", ["Which synthetic city is fifth?"])
    monkeypatch.setattr(deck_gate, "YIELD_GAP_LOW_RATIO", 1.0)          # hold a readable deck
    doc_id = _ingest(monkeypatch, made, deck)
    db = SessionLocal()
    try:
        held = db.query(HeldDeck).filter(HeldDeck.document_id == doc_id).one()
        assert (held.status, held.reason_code) == ("held", "YIELD_GAP")
        ids = [c.id for c in held.candidates if c.salvageable]
        res = salvage_held_candidates(db, held, ids, "usable", None)
        doc = db.get(Document, doc_id)
        assert res["document_id"] == doc_id
        assert (doc.processing_status, doc.processing_error) == ("COMPLETED", None)
        assert doc.question_count == len(ids) > 0
        assert held.status == "resolved_salvaged"
    finally:
        db.close()


def test_rerun_never_returns_credentials(tmp_path):
    from backend.app.services.held_decks_service import _extract_candidates_from_file
    deck = _deck(tmp_path / "rerun.pptx", ["Which site uses Password: ", SECRET, " today?"])
    rows = _extract_candidates_from_file(deck, "rerun-test", deck.name)
    assert len(rows) == 9
    assert SECRET not in str(rows)
