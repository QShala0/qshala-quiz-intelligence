"""questions.question_format is canonical: the metadata copy must not override it in API responses (Wave 12 Gate 5)."""
import uuid

from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.qshala_tag import QshalaQuestionMetadata
from backend.app.models.question import Question
from backend.app.routers import questions


def test_stale_metadata_format_does_not_override_the_canonical_format():
    db = SessionLocal()
    doc_id, qid = str(uuid.uuid4()), str(uuid.uuid4())
    try:
        db.add(Document(id=doc_id, filename="drift.pptx", title="Drift", file_type="pptx", storage_path="x",
                        processing_status="COMPLETED", question_count=1))
        db.flush()
        q = Question(id=qid, document_id=doc_id, content_hash=f"h-{qid}", question_text="Which option is right?",
                     answer="Two", topic="General", question_format="MCQ", question_type="STANDARD_QA",
                     options=["A) One", "B) Two"], question_images=[], answer_images=[], image_refs=[])
        db.add(q)
        db.add(QshalaQuestionMetadata(question_id=qid, question_format="STANDARD_QA"))      # stale copy
        db.commit()
        resp = questions._enrich(db, [questions.to_question_response(q, None, None)])[0]
        assert resp.question_format == "MCQ"
    finally:
        db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == qid).delete()
        db.query(Question).filter(Question.id == qid).delete()
        db.query(Document).filter(Document.id == doc_id).delete()
        db.commit()
        db.close()
