"""The Needs Review tab honours the bank's format filter (list and count), with the same aliases as search."""
import sys
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend.app.main import app
from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.question import Question
from backend.app.models.qshala_tag import QshalaTag

client = TestClient(app)
API = "/api/v1"


def _seed(fmt):
    db = SessionLocal()
    doc_id, q_id = str(uuid.uuid4()), str(uuid.uuid4())
    db.add(Document(id=doc_id, filename="f.pptx", title="f", year=2022, file_type="pptx",
                    storage_path="x", file_size_bytes=1, processing_status="COMPLETED"))
    db.add(Question(id=q_id, document_id=doc_id, question_text="Which one?", answer="A", topic="Sports",
                    question_format=fmt, question_type=fmt))
    db.add(QshalaTag(question_id=q_id, taxonomy_version="v6", source="LLM", status="draft",
                     topic_l1="Sports", subtopic_l2="Cricket", fit="weak", confidence=0.5))
    db.commit()
    db.close()
    return doc_id, q_id


def _cleanup(*pairs):
    db = SessionLocal()
    try:
        for doc_id, q_id in pairs:
            db.query(QshalaTag).filter(QshalaTag.question_id == q_id).delete(synchronize_session=False)
            db.query(Question).filter(Question.id == q_id).delete(synchronize_session=False)
            db.query(Document).filter(Document.id == doc_id).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _ids(qs=""):
    return {r["id"] for r in client.get(f"{API}/questions/needs-review?limit=200{qs}").json()}


def test_needs_review_list_and_count_follow_the_format_filter():
    connect = _seed("CONNECT")
    mcq = _seed("MCQ")
    try:
        unfiltered = _ids()
        assert connect[1] in unfiltered and mcq[1] in unfiltered

        only_connect = _ids("&question_format=CONNECT")
        assert connect[1] in only_connect and mcq[1] not in only_connect
        # The legacy alias reads the same way it does in bank search.
        assert connect[1] in _ids("&question_format=CONNECT_4")

        all_n = client.get(f"{API}/questions/needs-review/count").json()["count"]
        mcq_n = client.get(f"{API}/questions/needs-review/count?question_format=MCQ").json()
        assert 1 <= mcq_n["count"] < all_n
        assert mcq_n["tag_count"] >= 1
    finally:
        _cleanup(connect, mcq)
