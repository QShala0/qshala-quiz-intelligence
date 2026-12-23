"""Tests for full deck source title preservation and compiled quiz source hydration."""
import uuid
from fastapi.testclient import TestClient

from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models.document import Document
from backend.app.models.quiz import GeneratedQuestion, Quiz, RetrievalSource
from backend.app.services.ingestion import deck_metadata as dm

client = TestClient(app)


def test_academic_year_ranges_and_prefixed_school_names_not_truncated():
    d1 = dm.parse_deck_filename("Kumarans Grade 4&5 Finals 2023-24.pptx")
    assert d1.deck_year == 2023
    assert d1.round_stage == "Finals"
    assert "24" not in (d1.quiz_name or "").split()
    assert "Kumarans" in (d1.quiz_name or "")
    assert dm.clean_deck_display_title("Kumarans Grade 4&5 Finals 2023-24.pptx") == "Kumarans Grade 4&5 Finals 2023-24"

    d2 = dm.parse_deck_filename("IHS grades 8-10 Finals 2023-24 Final.pptx")
    assert "IHS" in (d2.quiz_name or "")

    d3 = dm.parse_deck_filename("SJ Demo 2026-27.pptx")
    assert d3.deck_year == 2026
    assert "-27" not in (d3.quiz_name or "")
    assert d3.quiz_name == "SJ Demo"

    d4 = dm.parse_deck_filename("Columbia Business School Pub Quiz_India Innov_20oct23 FINAL_USED.pptx")
    assert "Columbia" in (d4.quiz_name or "")


def test_get_quiz_hydrates_truncated_retrieval_source_title():
    db = SessionLocal()
    doc_id = str(uuid.uuid4())
    quiz_id = str(uuid.uuid4())
    gq_id = str(uuid.uuid4())
    src_id = str(uuid.uuid4())
    try:
        db.add(Document(
            id=doc_id,
            filename="Kumarans Grade 4&5 Finals 2023-24.pptx",
            title="24",
            file_type="pptx",
            storage_path="x",
            processing_status="COMPLETED",
        ))
        db.add(Quiz(id=quiz_id, title="QQQ Experience Zone", topic="Trivia", question_count=1))
        db.add(GeneratedQuestion(
            id=gq_id,
            quiz_id=quiz_id,
            order_index=1,
            question_text="Who is the Missile Man of India?",
            answer="APJ Abdul Kalam",
            topic="Defence and Military",
        ))
        db.add(RetrievalSource(
            id=src_id,
            generated_question_id=gq_id,
            document_id=doc_id,
            document_title="24",
            slide_number=4,
            relevance_score=1.0,
        ))
        db.commit()

        r = client.get(f"/api/v1/quizzes/{quiz_id}")
        assert r.status_code == 200, r.text
        q = r.json()["questions"][0]
        assert q["document_title"] == "Kumarans Grade 4&5 Finals 2023-24"
        assert q["retrieval_sources"][0]["document_title"] == "Kumarans Grade 4&5 Finals 2023-24"
    finally:
        db.query(RetrievalSource).filter(RetrievalSource.id == src_id).delete()
        db.query(GeneratedQuestion).filter(GeneratedQuestion.id == gq_id).delete()
        db.query(Quiz).filter(Quiz.id == quiz_id).delete()
        db.query(Document).filter(Document.id == doc_id).delete()
        db.commit()
        db.close()
