"""Tests for Wave 1B: answer-image leaks, mega-CONNECT detection, and trust gate hardening."""
import asyncio
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.qshala_tag import QshalaTag
from backend.app.models.question import Question
from backend.app.services.export import exporter
from backend.app.services.ingestion import format_vision
from backend.app.services.ingestion.anomaly_rules import detect_anomalies
from backend.app.services.review_queue import trusted_question_clause


def test_imageless_visual_question_with_answer_image_only_is_flagged():
    row = {
        "question_format": "IMAGE_REVEAL",
        "question_text": "Identify this logo.",
        "answer": "Nike",
        "question_images": [],
        "answer_images": ["/static/slides/doc1/slide_02_img_0.png"],
        "image_refs": ["/static/slides/doc1/slide_02_img_0.png"],
        "format_payload": {"extraction": {"ok": True}},
    }
    codes = {a.code for a in detect_anomalies(row)}
    assert "IMAGE_FORMAT_NO_IMAGES" in codes


def test_mega_connect_over_10_or_under_2_items_not_exempt_from_slides_merged():
    mega_row = {
        "question_format": "CONNECT",
        "question_text": "Connect these clues.",
        "answer": "Solar System",
        "question_images": ["/static/slides/doc1/slide_01_img_0.png"],
        "source_slide_range": "1-12",
        "format_payload": {
            "extraction": {"ok": True},
            "items": [{"text": f"Clue {i}"} for i in range(15)],
        },
    }
    assert "SLIDES_MERGED" in {a.code for a in detect_anomalies(mega_row)}

    under_2_row = {
        "question_format": "CONNECT",
        "question_text": "Connect these clues.",
        "answer": "Solar System",
        "question_images": ["/static/slides/doc1/slide_01_img_0.png"],
        "source_slide_range": "1-10",
        "format_payload": {
            "extraction": {"ok": True},
            "items": [{"text": "Only 1 clue"}],
        },
    }
    assert "SLIDES_MERGED" in {a.code for a in detect_anomalies(under_2_row)}


def test_format_vision_does_not_fall_back_to_image_refs():
    q = {
        "question_text": "Identify this person.",
        "answer": "Ada Lovelace",
        "question_images": [],
        "answer_images": ["/static/slides/doc1/ans.png"],
        "image_refs": ["/static/slides/doc1/ans.png"],
        "_ingest": {"question_format": "IMAGE_REVEAL", "route": "vision", "confidence": 0.70},
    }
    mock_provider = AsyncMock()
    stats = asyncio.run(format_vision.verify_band([q], mock_provider, fetch=AsyncMock(return_value=(b"img", "image/png"))))
    assert stats["skipped"] == 1
    assert stats["checked"] == 0
    mock_provider.generate_multimodal_ex.assert_not_called()


def test_trusted_question_clause_excludes_confirmed_duplicate_and_connect4():
    db = SessionLocal()
    doc_id = str(uuid.uuid4())
    q_conf_id = str(uuid.uuid4())
    q_c4_id = str(uuid.uuid4())
    q_ok_id = str(uuid.uuid4())
    try:
        db.add(Document(
            id=doc_id, filename="wave1b_trust.pptx", title="Wave 1B Trust",
            file_type="pptx", storage_path="x", processing_status="COMPLETED",
        ))
        db.flush()
        for qid, dup_status, fmt, held in (
            (q_conf_id, "CONFIRMED_DUPLICATE", "STANDARD_QA", False),
            (q_c4_id, "UNIQUE", "CONNECT_4", True),
            (q_ok_id, "UNIQUE", "STANDARD_QA", False),
        ):
            db.add(Question(
                id=qid, document_id=doc_id,
                content_hash=f"hash_{qid}",
                question_text=f"Sample question {qid}?",
                answer="Sample Answer",
                topic="Science",
                question_format=fmt,
                duplicate_status=dup_status,
                format_needs_review=held,
            ))
            db.add(QshalaTag(
                id=str(uuid.uuid4()),
                question_id=qid,
                topic_l1="Science",
                subtopic_l2="Physics",
                status="confirmed",
                source="HUMAN",
                fit="good",
                confidence=0.95,
            ))
        db.commit()

        trusted_ids = {
            r[0]
            for r in db.query(Question.id)
            .filter(Question.document_id == doc_id, trusted_question_clause())
            .all()
        }
        assert q_ok_id in trusted_ids
        assert q_conf_id not in trusted_ids
        assert q_c4_id not in trusted_ids
    finally:
        db.query(QshalaTag).filter(QshalaTag.question_id.in_([q_conf_id, q_c4_id, q_ok_id])).delete(synchronize_session=False)
        db.query(Question).filter(Question.id.in_([q_conf_id, q_c4_id, q_ok_id])).delete(synchronize_session=False)
        db.query(Document).filter(Document.id == doc_id).delete()
        db.commit()
        db.close()


def test_exporter_strips_answer_images_for_all_templates(tmp_path, monkeypatch):
    import io
    from PIL import Image
    from pptx import Presentation

    q_img = tmp_path / "q_clue.png"
    a_img = tmp_path / "ans_reveal.png"
    Image.new("RGB", (40, 40), color=(255, 0, 0)).save(q_img)
    Image.new("RGB", (60, 60), color=(0, 255, 0)).save(a_img)
    a_bytes = a_img.read_bytes()

    def _fake_resolve(ref: str, download_dir=None):
        if "ans_reveal" in str(ref):
            return a_img
        if "q_clue" in str(ref):
            return q_img
        return None

    monkeypatch.setattr(exporter, "_resolve_media_path", _fake_resolve)

    quiz_obj = {
        "title": "Wave 1B Export Test",
        "topic": "Marketing",
        "questions": [
            {
                "question_text": "Identify the brand from the question clue.",
                "answer": "Fevicol",
                "question_images": [str(a_img), str(q_img)],
                "answer_images": [str(a_img)],
                "image_refs": [str(a_img), str(q_img)],
                "is_approved": True,
            }
        ],
    }
    pptx_bytes = exporter.QuizExporter.to_pptx(quiz_obj, quiz_type="corporate")
    prs = Presentation(io.BytesIO(pptx_bytes))
    # Find the question slide (contains question text, not answer text) and ensure answer image was stripped
    q_slides = [
        s for s in prs.slides
        if any("Identify the brand from the question clue." in (sh.text or "") for sh in s.shapes if sh.has_text_frame)
    ]
    assert len(q_slides) >= 1
    for sh in q_slides[0].shapes:
        if sh.shape_type == 13:  # MSO_SHAPE_TYPE.PICTURE
            assert sh.image.blob != a_bytes
