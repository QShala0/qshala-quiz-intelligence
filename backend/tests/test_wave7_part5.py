"""Tests for Wave 7 Part 5: media hygiene, parser fixes, unclaimed fallback, PDF OCR/preflight, collateral gates, and remediation."""
from __future__ import annotations

import asyncio
import io
import os
import zipfile
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

os.environ.setdefault("REQUIRE_POSTGRES", "0")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from backend.app.database import Base, SessionLocal, engine
from backend.app.main import app
from backend.app.models.document import Document, Slide
from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag
from backend.app.models.question import Question
from backend.app.services.ingestion.format_extractors import _text_shapes
from backend.app.services.ingestion.pdf_parser import PDFParser, is_garbled_or_krutidev, is_non_quiz_pdf
from backend.app.services.ingestion.pptx_parser import PPTXParser, _POSTER_MD5S
from backend.app.services.ingestion.pptx_structure import _resolve_media_ref
from backend.app.services.ingestion.question_extractor import QuestionExtractor
from backend.app.services.ingestion.slide_roles import analyze_deck
from backend.app.services.sharepoint.importer import is_collateral_filename
from backend.scripts.remediate_wave7_part5 import run_remediation


from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

client = TestClient(app)


@pytest.fixture()
def db_session(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'p5_test.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    Local = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    db = Local()
    try:
        yield db
    finally:
        db.close()
        eng.dispose()


def test_text_shapes_includes_table_and_excludes_timer():
    slide = {
        "shapes": [
            {"id": 1, "type": "TEXT_BOX", "name": "Title 1", "text": "Question prompt?"},
            {"id": 2, "type": "TABLE", "name": "Table 1", "text": "Row1 | Val1\nRow2 | Val2"},
            {"id": 3, "type": "TEXT_BOX", "name": "Timer", "text": "00:30"},
            {"id": 4, "type": "PICTURE", "name": "Pic", "text": ""},
        ]
    }
    res = _text_shapes(slide)
    assert [s["type"] for s in res] == ["TEXT_BOX", "TABLE"]


def test_two_to_four_slide_written_round_splits_cleanly():
    slides = [
        {"slide_number": 1, "extracted_text": "1. Which planet is closest to the Sun?", "shapes": []},
        {"slide_number": 2, "extracted_text": "2. Who painted the Mona Lisa?", "shapes": []},
        {"slide_number": 3, "extracted_text": "3. Capital of Australia?", "shapes": []},
        {"slide_number": 4, "extracted_text": "ANSWERS", "shapes": []},
        {"slide_number": 5, "extracted_text": "1. Mercury\n2. Leonardo da Vinci\n3. Canberra", "shapes": []},
    ]
    analysis = analyze_deck(slides)
    assert len(analysis.units) == 3
    assert [u.summary_answer for u in analysis.units] == ["Mercury", "Leonardo da Vinci", "Canberra"]
    assert all(not u.needs_review for u in analysis.units)


def test_unclaimed_slide_fallback_recovers_non_marker_questions_for_review():
    slides = [
        # Round 1 uses ANSWER marker (claimed)
        {"slide_number": 1, "slide_type": "QUESTION", "title": "Q1", "extracted_text": "What is the capital of France?", "speaker_notes": "", "image_paths": [], "shapes": []},
        {"slide_number": 2, "slide_type": "ANSWER_TRANSITION", "title": "", "extracted_text": "ANSWER", "speaker_notes": "", "image_paths": [], "shapes": []},
        {"slide_number": 3, "slide_type": "ANSWER", "title": "", "extracted_text": "Paris", "speaker_notes": "", "image_paths": [], "shapes": []},
        # Round 2 omits ANSWER marker (would previously be dropped!)
        {"slide_number": 4, "slide_type": "QUESTION", "title": "Q2", "extracted_text": "Which ocean is the deepest on Earth?", "speaker_notes": "Answer: Pacific Ocean", "image_paths": [], "shapes": []},
        {"slide_number": 5, "slide_type": "ANSWER", "title": "", "extracted_text": "Pacific Ocean (Mariana Trench)", "speaker_notes": "", "image_paths": [], "shapes": []},
    ]
    qe = QuestionExtractor()
    qs = qe.extract_from_slides(slides, "Mixed Deck", 2026, use_structured=True)
    assert len(qs) >= 2
    recovered = [q for q in qs if "UNCLAIMED_SLIDE_FALLBACK" in (q.get("anomalies_json") or [])]
    assert len(recovered) == 1
    assert recovered[0]["format_needs_review"] is True
    assert "Pacific" in recovered[0]["answer"]


def test_pptx_parser_filters_blank_rgba_poster_md5_and_sanitizes_media(tmp_path):
    # Create a real minimal PPTX containing a picture, a blank transparent PNG, and a tracking-suffixed filename
    pptx_path = tmp_path / "sample.pptx"
    prs = Presentation()
    blank_slide = prs.slides.add_slide(prs.slide_layouts[6])
    img_buf = io.BytesIO()
    Image.new("RGBA", (120, 120), (0, 0, 0, 0)).save(img_buf, format="PNG")
    img_buf.seek(0)
    blank_slide.shapes.add_picture(img_buf, Inches(1), Inches(1), Inches(2), Inches(2))
    prs.save(str(pptx_path))

    parser = PPTXParser(str(pptx_path), "doc-media-test", write_to_disk=False)
    assert parser._sanitize_media_filename("photo.jpg&utm_campaign=index&utm_content=original") == "photo.jpg"
    assert parser._sanitize_media_filename("pic.png?fbclid=IwAR123") == "pic.png"

    # Blank solid RGBA inside zip should be detected
    with zipfile.ZipFile(str(pptx_path), "r") as z:
        media_entries = [n for n in z.namelist() if n.startswith("ppt/media/")]
        assert len(media_entries) == 1
        assert parser._is_blank_solid_image(media_entries[0]) is True

    # Converting TIFF bytes inside zip to PNG in _store_media
    tiff_buf = io.BytesIO()
    Image.new("RGB", (100, 100), (20, 120, 200)).save(tiff_buf, format="TIFF")
    with zipfile.ZipFile(str(pptx_path), "a") as z:
        z.writestr("ppt/media/test_scan.tiff", tiff_buf.getvalue())
    parser2 = PPTXParser(str(pptx_path), "doc-media-test2", write_to_disk=False)
    try:
        fname, url, _ = parser2._store_media("ppt/media/test_scan.tiff", "test_scan.tiff")
        assert fname.endswith(".png")
        assert url.endswith(".png")
    finally:
        parser2._finish_uploads()


def test_pptx_structure_media_ref_handles_embed_p14_and_external():
    class FakeNode:
        def __init__(self, tag, attrs):
            self.tag = tag
            self.attrs = attrs

        def get(self, k):
            return self.attrs.get(k)

    class FakeEl:
        def __init__(self, nodes, blip_rId=None):
            self._nodes = nodes
            self.blip_rId = blip_rId

        def iter(self, tag):
            return [n for n in self._nodes if n.tag == tag]

    rels = {
        "rId1": SimpleNamespace(is_external=True, target_ref="https://youtu.be/dQw4w9WgXcQ"),
        "rId2": SimpleNamespace(is_external=False, target_part=SimpleNamespace(partname="/ppt/media/embed_clip.mp4")),
    }
    slide = SimpleNamespace(
        part=SimpleNamespace(
            rels=rels,
            related_part=lambda rid: rels[rid].target_part,
        )
    )

    s_ext = SimpleNamespace(
        name="vid1",
        _element=FakeEl([FakeNode("{http://schemas.openxmlformats.org/drawingml/2006/main}videoFile", {"{http://schemas.openxmlformats.org/officeDocument/2006/relationships}link": "rId1"})]),
    )
    assert _resolve_media_ref(slide, s_ext) == (None, "video", "https://youtu.be/dQw4w9WgXcQ")

    s_p14 = SimpleNamespace(
        name="vid2",
        _element=FakeEl([FakeNode("{http://schemas.microsoft.com/office/powerpoint/2010/main}media", {"{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed": "rId2"})]),
    )
    assert _resolve_media_ref(slide, s_p14) == ("ppt/media/embed_clip.mp4", "video", None)


def test_pdf_krutidev_short_loop_safe_ocr_and_preflight(tmp_path):
    # Short >=8-char KrutiDev string now triggers detection (previously missed <20)
    assert is_garbled_or_krutidev("izk~Ir vki~^{}") is True
    assert is_garbled_or_krutidev("Short Q?") is False

    # Running async coro inside an already active event loop
    async def _sample():
        return "OCR ok"

    async def _inside_loop():
        return PDFParser._run_coro_sync(_sample())

    assert asyncio.run(_inside_loop()) == "OCR ok"

    # Non-quiz prose/collateral PDF preflight
    assert is_non_quiz_pdf(
        [{"extracted_text": "Course outline and learning objectives. " * 30} for _ in range(4)],
        filename="Qoding P2 Reference Material (1).pdf",
    ) is not None
    assert is_non_quiz_pdf(
        [{"extracted_text": "1. Which Indian scientist won the 1930 Nobel Prize?\nAnswer: C. V. Raman"}],
        filename="ZVQ Finals Quiz.pdf",
    ) is None


def test_upload_and_collateral_gates():
    assert is_collateral_filename("Copy of ZVQ Prelims.pptx") is not None
    assert is_collateral_filename("Qoding P3 (1).pdf") is not None
    assert is_collateral_filename("Qoding P2 Reference Material (1).pdf") is not None
    assert is_collateral_filename("Bethany High Road Safety Workshop 2024.pptx") is None

    res = client.post(
        "/api/v1/documents/upload",
        files={"file": ("Copy of Quiz.pptx", b"dummy-content", "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    )
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "collateral_deck"

    res_chunk = client.post(
        "/api/v1/documents/upload-chunk",
        files={"chunk": ("part0", b"dummy")},
        data={"upload_id": "up_test_123456", "chunk_index": "0", "total_chunks": "2", "filename": "Qoding P3 (1).pdf"},
    )
    assert res_chunk.status_code == 409
    assert res_chunk.json()["detail"]["code"] == "collateral_deck"


def test_remediate_wave7_part5_dry_run_apply_and_idempotency(db_session):
    # Setup: 1 doc with a 5x repeated logo + 1 .tiff row, 1 collateral/(1) PDF, and 1 zero-Q ZVQ doc prefix
    doc_main = Document(
        id="doc-p5-main", filename="Main.pptx", title="Main Deck", file_type="pptx",
        storage_path="/tmp/main.pptx", processing_status="COMPLETED", question_count=5,
    )
    doc_copy = Document(
        id="4b59f826-copy", filename="Qoding P3 (1).pdf", title="Qoding P3", file_type="pdf",
        storage_path="/tmp/copy.pdf", processing_status="COMPLETED", question_count=1,
    )
    doc_zvq = Document(
        id="d7383b62-test", filename="Prelim W ANSWERS - ZVQ.pptx", title="ZVQ Test", file_type="pptx",
        storage_path="/tmp/zvq.pptx", processing_status="COMPLETED", question_count=0,
    )
    db_session.add_all([doc_main, doc_copy, doc_zvq])

    logo_url = "https://cdn.example.com/logo.png"
    for idx in range(5):
        imgs = [logo_url] + ([f"https://cdn.example.com/clue_{idx}.tiff"] if idx == 0 else [f"https://cdn.example.com/clue_{idx}.png"])
        db_session.add(Question(
            id=f"q-main-{idx}", document_id="doc-p5-main", content_hash=f"h-{idx}",
            question_text=f"Question number {idx}?", answer=f"Answer {idx}",
            topic="General Knowledge",
            question_format="VISUAL_CLUE", question_type="VISUAL_CLUE",
            question_images=imgs, image_refs=imgs, answer_images=[],
            format_needs_review=False, duplicate_status="UNIQUE",
        ))
        db_session.add(QshalaQuestionMetadata(question_id=f"q-main-{idx}", media_type="IMAGE"))

    db_session.add(Question(
        id="q-copy-0", document_id="4b59f826-copy", content_hash="h-copy",
        question_text="Copy question?", answer="Copy answer",
        topic="General Knowledge",
        question_format="STANDARD_QA", question_type="STANDARD_QA", duplicate_status="UNIQUE",
    ))

    db_session.add_all([
        Slide(id="sl-z1", document_id="d7383b62-test", slide_number=1, slide_type="QUESTION", title="Q1", extracted_text="What is the capital of India?", image_paths=[]),
        Slide(id="sl-z2", document_id="d7383b62-test", slide_number=2, slide_type="ANSWER_TRANSITION", title="", extracted_text="ANSWER", image_paths=[]),
        Slide(id="sl-z3", document_id="d7383b62-test", slide_number=3, slide_type="ANSWER", title="", extracted_text="New Delhi", image_paths=[]),
    ])
    db_session.commit()

    dry_stats = run_remediation(db_session, apply=False)
    assert dry_stats["logo_stripped_questions"] == 5
    assert dry_stats["unsupported_media_flagged"] == 1
    assert dry_stats["collateral_docs_quarantined"] == 1
    assert dry_stats["recovered_questions"] == 1

    apply_stats = run_remediation(db_session, apply=True)
    assert apply_stats["recovered_questions"] == 1

    # Collateral doc moved to Trash and removed from live docs
    assert db_session.query(Document).filter(Document.id == "4b59f826-copy").first() is None
    # Recovered ZVQ question exists cleanly inside format_needs_review=True
    rec_qs = db_session.query(Question).filter(Question.document_id == "d7383b62-test").all()
    assert len(rec_qs) == 1
    assert rec_qs[0].format_needs_review is True
    assert "UNMAPPED_DOC_RECOVERED" in (rec_qs[0].anomalies_json or [])
    # .tiff row flagged
    tiff_q = db_session.query(Question).filter(Question.id == "q-main-0").first()
    assert tiff_q.format_needs_review is True
    assert logo_url not in (tiff_q.question_images or [])

    # Second dry-run must be clean/idempotent
    rerun = run_remediation(db_session, apply=False)
    assert rerun.get("logo_stripped_questions", 0) == 0
    assert rerun.get("unsupported_media_flagged", 0) == 0
    assert rerun.get("collateral_docs_quarantined", 0) == 0
    assert rerun.get("recovered_questions", 0) == 0
