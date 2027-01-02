"""Unit and pipeline integration tests for the Stage 0 Pre-Parser."""
import asyncio
import tempfile
from pathlib import Path
from pptx import Presentation

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.models.document import Document, Slide
from backend.app.models.held_deck import HeldDeck
from backend.app.models.question import Question, generate_uuid
from backend.app.services.ingestion.pipeline import INGESTION_STATUS_REGISTRY, IngestionPipeline
from backend.app.services.ingestion.pre_parser import run_pre_parser


def test_pre_parser_catches_corrupt_and_empty_pptx():
    with tempfile.TemporaryDirectory(prefix="qshala_preparse_") as tmp:
        bad = Path(tmp) / "corrupt.pptx"
        bad.write_bytes(b"not-a-valid-zip-archive")
        res_bad = run_pre_parser(file_path=str(bad), file_ext=".pptx", filename="corrupt.pptx")
        assert not res_bad.passed
        assert res_bad.reason_code == "CORRUPT_OR_EMPTY"

        empty = Path(tmp) / "empty.pptx"
        Presentation().save(str(empty))
        res_empty = run_pre_parser(file_path=str(empty), file_ext=".pptx", filename="empty.pptx")
        assert not res_empty.passed
        assert res_empty.reason_code == "CORRUPT_OR_EMPTY"
        assert res_empty.slide_count == 0


def test_pre_parser_catches_collateral_without_quiz_signals():
    prs = Presentation()
    layout = prs.slide_layouts[1]
    for title_txt, body_txt in (
        ("Workshop Orientation", "Facilitator do: welcome participants to QShala developmental workshop."),
        ("Session Logistics", "Behavior narration: hand out notebooks and mail credentials if needed."),
    ):
        s = prs.slides.add_slide(layout)
        s.shapes.title.text = title_txt
        s.placeholders[1].text = body_txt

    with tempfile.TemporaryDirectory(prefix="qshala_preparse_") as tmp:
        deck = Path(tmp) / "collateral.pptx"
        prs.save(str(deck))
        res = run_pre_parser(file_path=str(deck), file_ext=".pptx", filename="collateral.pptx")
        assert not res.passed
        assert res.reason_code == "COLLATERAL_DECK"


def test_pre_parser_holds_secret_deck_before_slide_commit_and_emits_events(monkeypatch):
    monkeypatch.setattr(settings, "DECK_GATE_MODE", "hold")
    monkeypatch.setattr("backend.app.services.ingestion.pipeline.USE_QSHALA_TAGGER", False)

    prs = Presentation()
    layout = prs.slide_layouts[1]
    for idx in range(1, 5):
        s = prs.slides.add_slide(layout)
        s.shapes.title.text = f"Question {idx}"
        s.placeholders[1].text = f"Sample synthetic item {idx}?"
        if idx == 3:
            s.placeholders[1].text = "Portal login: demo-user@example.invalid password: SyntheticPassword99!"

    with tempfile.TemporaryDirectory(prefix="qshala_preparse_pipe_") as tmp:
        deck_path = Path(tmp) / "secret_preparse.pptx"
        prs.save(str(deck_path))
        doc_id = generate_uuid()

        db = SessionLocal()
        try:
            db.add(
                Document(
                    id=doc_id,
                    filename="secret_preparse.pptx",
                    title="Secret Preparse Test",
                    file_type="pptx",
                    storage_path=str(deck_path),
                )
            )
            db.commit()
        finally:
            db.close()

        # Fail loudly if PPTXParser is invoked after pre-parser catches SECRET_IN_DECK
        monkeypatch.setattr(
            "backend.app.services.ingestion.pipeline.PPTXParser",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("Full parser should not run when pre-parser holds")),
        )

        asyncio.run(IngestionPipeline().run(doc_id))

        reg = INGESTION_STATUS_REGISTRY.get(doc_id) or {}
        assert reg.get("status") == "HELD"
        events = [e.get("msg", "") for e in reg.get("events") or []]
        assert any("Pre-parser" in m for m in events)

        verify = SessionLocal()
        try:
            doc = verify.get(Document, doc_id)
            assert doc is not None
            assert doc.processing_status == "HELD"
            assert doc.question_count == 0
            assert verify.query(Slide).filter(Slide.document_id == doc_id).count() == 0
            assert verify.query(Question).filter(Question.document_id == doc_id).count() == 0
            held = verify.query(HeldDeck).filter(HeldDeck.document_id == doc_id).one()
            assert held.status == "held"
            assert held.reason_code == "SECRET_IN_DECK"
            assert "SyntheticPassword99" not in held.reason_text
            assert "demo-user@example.invalid" not in held.reason_text
        finally:
            verify.close()
