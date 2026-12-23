"""Regression tests for Phase A: canonical write gate, hash parity, CONNECT<2, and document count sync."""
import uuid

from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.qshala_tag import QshalaQuestionMetadata
from backend.app.models.question import Question
from backend.app.routers.questions import (
    QuestionUpdate,
    delete_question_endpoint,
    update_question,
)
from backend.app.services.deduplication.deduplicator import Deduplicator
from backend.app.services.ingestion.anomaly_rules import detect_anomalies
from backend.app.services.ingestion.canonical_gate import (
    GUARD_VERSION,
    canonicalize_question_record,
    sync_document_question_count,
)
from backend.app.services.ingestion.question_formats import detect_and_structure_format
from backend.app.services.tagging.qshala_batch import _write_item
from backend.app.services.tagging.qshala_rules import extract as extract_rules


def test_canonical_gate_ignores_image_refs_and_sets_question_only_media_type():
    q = {
        "question_text": "What connects these?",
        "answer": "Tata Group",
        "question_format": "CONNECT_4",
        "question_images": [],
        "answer_images": ["/static/slides/d1/ans.png"],
        "image_refs": ["/static/slides/d1/ans.png"],
        "format_payload": {"type": "CONNECT_4", "items": [{"order": 1, "image": "/static/slides/d1/a.png"}]},
    }
    canonicalize_question_record(q, topic="Business", subtopic="Conglomerates", has_embedding=True)
    assert q["question_format"] == "CONNECT"
    assert q["format_payload"]["type"] == "CONNECT"
    assert q["image_refs"] == []
    assert q["media_type"] == "NONE"
    assert q["content_hash"] == Deduplicator.compute_hash(
        "What connects these?", "Tata Group", media_refs=[], question_format="CONNECT"
    )
    assert q["_ingest"]["guard_version"] == GUARD_VERSION
    assert "SLIDES_MERGED" in q["_ingest"]["anomalies"]


def test_tiny_connect_under_2_items_flagged_even_on_short_span():
    row = {
        "question_format": "CONNECT",
        "question_text": "What connects these?",
        "answer": "Tata",
        "question_images": ["/static/slides/d1/1.png"],
        "source_slide_range": "1-2",
        "format_payload": {"type": "CONNECT", "items": [{"order": 1, "image": "/static/slides/d1/1.png"}], "extraction": {"ok": True}},
    }
    assert "SLIDES_MERGED" in {a.code for a in detect_anomalies(row)}


def test_question_formats_fallback_emits_canonical_payloads():
    fmt_c, p_c = detect_and_structure_format("Connect these", "Apple", "", deck_round_format="CONNECT_4", image_refs=["a.png", "b.png"])
    assert fmt_c == "CONNECT"
    assert p_c["type"] == "CONNECT"
    assert "items" in p_c and "extraction" in p_c

    fmt_a, p_a = detect_and_structure_format("Arrange oldest to newest", "A -> B", ["A", "B", "C", "D"], deck_round_format="ARRANGE_ORDER")
    assert fmt_a == "ARRANGE_ORDER"
    assert p_a["order_source"] == "none"
    assert p_a["correct_order"] == []
    assert isinstance(p_a["extraction"], dict)


def test_qshala_batch_does_not_mutate_question_format_or_format_data():
    db = SessionLocal()
    doc_id = str(uuid.uuid4())
    qid = str(uuid.uuid4())
    try:
        db.add(Document(id=doc_id, filename="pa_batch.pptx", title="PA Batch", file_type="pptx", storage_path="x", processing_status="COMPLETED"))
        db.flush()
        q = Question(
            id=qid,
            document_id=doc_id,
            content_hash="h_pa_batch",
            question_text="Arrange these companies by founding year",
            answer="A -> B",
            topic="Business",
            question_format="ARRANGE_ORDER",
            format_payload={"type": "ARRANGE_ORDER", "items": [], "extraction": {"route": "accept"}},
            format_data=None,
        )
        db.add(q)
        db.commit()

        q_dict = {
            "question_id": qid,
            "question_obj": q,
            "question_text": q.question_text,
            "answer": q.answer,
            "rules": extract_rules(q.question_text, q.answer, taxonomy_version="v6"),
            "answer_led": False,
        }
        llm_out = {
            "fit": "good",
            "india_international": "India",
            "topics": [{"l1": "Business", "l2": "Companies", "keywords": ["Tata"]}],
        }
        _write_item(db, q_dict, llm_out, model="gemini-test", latency_ms=10, actor="test")
        db.commit()
        db.refresh(q)
        assert q.question_format == "ARRANGE_ORDER"
        assert q.format_data is None
    finally:
        from backend.app.models.qshala_tag import QshalaTag, QshalaTagChange
        from backend.app.models.question_meta import QuestionTopicPath
        db.query(QshalaTagChange).filter(QshalaTagChange.question_id == qid).delete()
        db.query(QshalaTag).filter(QshalaTag.question_id == qid).delete()
        db.query(QuestionTopicPath).filter(QuestionTopicPath.question_id == qid).delete()
        db.query(Question).filter(Question.id == qid).delete()
        db.query(Document).filter(Document.id == doc_id).delete()
        db.commit()
        db.close()


def test_patch_and_delete_sync_hash_media_type_and_doc_count():
    db = SessionLocal()
    doc_id = str(uuid.uuid4())
    qid = str(uuid.uuid4())
    try:
        db.add(Document(
            id=doc_id, filename="pa_sync.pptx", title="PA Sync", file_type="pptx",
            storage_path="x", processing_status="COMPLETED", question_count=1,
        ))
        db.flush()
        q = Question(
            id=qid, document_id=doc_id, content_hash="old_hash",
            question_text="Who founded Infosys?", answer="Narayana Murthy",
            topic="Business", question_format="STANDARD_QA",
            question_images=[], answer_images=["/static/slides/d1/ans.png"],
            image_refs=["/static/slides/d1/ans.png"],
        )
        db.add(q)
        db.add(QshalaQuestionMetadata(question_id=qid, media_type="IMAGE"))
        db.commit()

        update_question(qid, QuestionUpdate(question_text="Who co-founded Infosys in 1981?"), db=db)
        db.refresh(q)
        meta = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == qid).first()
        assert q.content_hash == Deduplicator.compute_hash(
            "Who co-founded Infosys in 1981?", "Narayana Murthy", media_refs=[], question_format="STANDARD_QA"
        )
        assert meta.media_type == "NONE"

        delete_question_endpoint(qid, db=db)
        doc = db.query(Document).filter(Document.id == doc_id).first()
        assert doc.question_count == 0
        assert sync_document_question_count(db, doc_id) == 0
    finally:
        db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == qid).delete()
        db.query(Question).filter(Question.id == qid).delete()
        db.query(Document).filter(Document.id == doc_id).delete()
        db.commit()
        db.close()
