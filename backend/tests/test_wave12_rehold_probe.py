"""Wave 12 Block 1c probe: a row a person released is put back on hold by a later edit or retag.

accept-review releases a held row (extraction.reviewed=True, format_needs_review=False) and calls
canonicalize_question_orm(..., preserve_human_release=True). Later write paths call canonicalize_question_orm(q)
without that flag, and the gate does not read extraction.reviewed, so any HIGH anomaly the person accepted re-holds
the row. These tests document the CURRENT behaviour (they assert the re-hold happens); they flip when the fix lands.
"""
import uuid

import pytest
from fastapi.testclient import TestClient

from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models.document import Document
from backend.app.models.question import Question

# A cue the gate reads as HIGH MEDIA_CUE_NO_MEDIA: the question asks about a video that is not attached.
_TEXT = "Which brand is being advertised in this video featuring a famous cricketer?"


@pytest.fixture
def released_row():
    db = SessionLocal()
    doc_id, q_id = str(uuid.uuid4()), str(uuid.uuid4())
    db.add(Document(id=doc_id, filename="probe.pptx", title="W12 probe", file_type="pptx", storage_path="x",
                    processing_status="COMPLETED"))
    db.flush()
    db.add(Question(id=q_id, document_id=doc_id, question_text=_TEXT, answer="Dream11", topic="Business",
                    question_format="STANDARD_QA", format_needs_review=True,
                    format_payload={"type": "STANDARD_QA", "extraction": {"needs_review": True, "reviewed": False,
                                                                         "confidence": 0.6}}))
    db.commit()
    client = TestClient(app)
    r = client.post(f"/api/v1/questions/{q_id}/accept-review")
    assert r.status_code == 200, r.text
    db.expire_all()
    q = db.get(Question, q_id)
    assert q.format_needs_review is False and q.format_payload["extraction"]["reviewed"] is True
    yield client, db, q_id
    from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag, QshalaTagChange
    from backend.app.models.question_meta import QuestionEditHistory, QuestionTopicPath
    db.rollback()
    for m in (QshalaTagChange, QshalaTag, QuestionTopicPath, QuestionEditHistory, QshalaQuestionMetadata):
        db.query(m).filter(m.question_id == q_id).delete(synchronize_session=False)
    db.query(Question).filter(Question.id == q_id).delete(synchronize_session=False)
    db.query(Document).filter(Document.id == doc_id).delete(synchronize_session=False)
    db.commit()
    db.close()


def _held(db, q_id):
    db.expire_all()
    return db.get(Question, q_id).format_needs_review


def test_topic_path_edit_reholds_a_released_row(released_row):
    client, db, q_id = released_row
    r = client.put(f"/api/v1/questions/{q_id}/topic-paths", json={"paths": [{"l1": "Business", "l2": "Advertising"}]})
    assert r.status_code == 200, r.text
    assert _held(db, q_id) is True          # question_meta.py:173 -> canonicalize_question_orm(q)


def test_retag_reholds_a_released_row(released_row, monkeypatch):
    client, db, q_id = released_row
    from backend.app.models.qshala_tag import QshalaTag
    from backend.app.services.tagging import qshala_tagger

    async def fake_tag(self, db, question_id, **_kw):      # no Gemini: the probe is about the canonicalize call
        t = QshalaTag(question_id=question_id, status="draft", source="LLM", topic_l1="Business",
                      subtopic_l2="Advertising", fit="good", confidence=0.9)
        db.add(t)
        db.flush()
        return t

    monkeypatch.setattr(qshala_tagger.QshalaTagger, "tag", fake_tag)
    r = client.post(f"/api/v1/questions/{q_id}/retag")
    assert r.status_code == 200, r.text
    assert _held(db, q_id) is True          # question_meta.py:271 -> canonicalize_question_orm(q)


def test_metadata_edit_reholds_a_released_row(released_row):
    client, db, q_id = released_row
    r = client.put(f"/api/v1/questions/{q_id}/meta", json={"changes": {"difficulty": "Hard"}})
    assert r.status_code == 200, r.text
    assert _held(db, q_id) is True          # question_meta_service.py:459 -> canonicalize_question_orm(q)
