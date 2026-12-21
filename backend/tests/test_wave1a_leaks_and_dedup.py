"""Regression tests for Wave 1A: LIST_IT answer leaks and post-normalization / media-aware duplicate hashing."""
import uuid
from types import SimpleNamespace

from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.question import Question
from backend.app.routers.questions import QuestionUpdate, update_question
from backend.app.services.deduplication.deduplicator import Deduplicator
from backend.app.services.ingestion.format_extractors import Ctx, extract_list_it, extract_arrange
from backend.app.services.ingestion.question_extractor import QuestionExtractor
from backend.app.services.ingestion.question_normalizer import normalize_question_dict
from backend.app.services.ingestion.slide_roles import DeckAnalysis, RoundInfo, Rules, Unit


def _listit_unit_ctx():
    slide = {
        "id": "s1",
        "slide_number": 1,
        "extracted_text": "Companies started by ex-Flipkart employees",
        "shapes": [
            {"id": 1, "type": "TEXT_BOX", "text": "Companies started by ex-Flipkart employees", "x": 0, "y": 0, "w": 500, "h": 50},
            {"id": 2, "type": "TEXT_BOX", "text": "PhonePe", "x": 0, "y": 100, "w": 100, "h": 40},
            {"id": 3, "type": "TEXT_BOX", "text": "Swiggy", "x": 120, "y": 100, "w": 100, "h": 40},
            {"id": 4, "type": "PICTURE", "overlay_class": "tick", "x": 0, "y": 100, "w": 30, "h": 30},
            {"id": 5, "type": "PICTURE", "overlay_class": "cross", "x": 120, "y": 100, "w": 30, "h": 30},
        ],
        "interactive_animations": [
            {"cls": "entr", "trigger_id": 2, "target_id": 4},
            {"cls": "entr", "trigger_id": 3, "target_id": 5},
        ],
    }
    u = Unit(
        index=0, content_slides=[1], marker_slide=None, answer_slide=None,
        extra_answer_slides=[], self_contained=True, round_key=None,
        round_number=None, round_name="LIST IT", section="MAIN",
        slot="LIVE", play_mode="DIRECTED", team=None, hidden=False,
    )
    analysis = DeckAnalysis(roles={}, units=[u], rounds=[], noise=set())
    return Ctx(u, {1: slide}, analysis, QuestionExtractor())


def test_list_it_does_not_leak_answers_into_question_text():
    res = extract_list_it(_listit_unit_ctx())
    assert res["question_format"] == "LIST_IT"
    assert res["answer"] == "PhonePe"
    assert "PhonePe" not in res["question_text"]
    assert res["question_text"] == "Companies started by ex-Flipkart employees"


def test_arrange_order_payload_includes_answer():
    q_slide = {
        "id": "sq",
        "slide_number": 1,
        "extracted_text": "Sort lowest to highest",
        "shapes": [
            {"id": 1, "type": "TEXT_BOX", "text": "Sort lowest to highest", "x": 0, "y": 0, "w": 500, "h": 50, "path_ids": []},
            {"id": 2, "type": "TEXT_BOX", "text": "1. Alpha", "x": 0, "y": 100, "w": 200, "h": 40, "path_ids": []},
            {"id": 3, "type": "TEXT_BOX", "text": "2. Beta", "x": 0, "y": 150, "w": 200, "h": 40, "path_ids": []},
            {"id": 4, "type": "TEXT_BOX", "text": "3. Gamma", "x": 0, "y": 200, "w": 200, "h": 40, "path_ids": []},
            {"id": 5, "type": "TEXT_BOX", "text": "4. Delta", "x": 0, "y": 250, "w": 200, "h": 40, "path_ids": []},
        ],
    }
    a_slide = {
        "id": "sa",
        "slide_number": 2,
        "extracted_text": "",
        "shapes": [
            {"id": 11, "type": "TEXT_BOX", "text": "1. Alpha\n10", "x": 0, "y": 100, "w": 200, "h": 40, "path_ids": []},
            {"id": 12, "type": "TEXT_BOX", "text": "2. Beta\n5", "x": 0, "y": 150, "w": 200, "h": 40, "path_ids": []},
            {"id": 13, "type": "TEXT_BOX", "text": "3. Gamma\n20", "x": 0, "y": 200, "w": 200, "h": 40, "path_ids": []},
            {"id": 14, "type": "TEXT_BOX", "text": "4. Delta\n1", "x": 0, "y": 250, "w": 200, "h": 40, "path_ids": []},
        ],
    }
    u = Unit(
        index=0, content_slides=[1], marker_slide=None, answer_slide=2,
        extra_answer_slides=[], self_contained=False, round_key=None,
        round_number=None, round_name="Ticker Tangle", section="MAIN",
        slot="LIVE", play_mode="ALL_ON_SCREEN", team=None, hidden=False,
    )
    analysis = DeckAnalysis(roles={}, units=[u], rounds=[], noise=set())
    res = extract_arrange(Ctx(u, {1: q_slide, 2: a_slide}, analysis, QuestionExtractor()))
    assert res["format_payload"]["answer"] == res["answer"]


def test_compute_hash_separates_generic_visual_prompts_by_media():
    h1 = Deduplicator.compute_hash(
        "What connects these?",
        "Tata Group",
        media_refs=["https://cdn.example/a1.png", "https://cdn.example/a2.png"],
        question_format="CONNECT",
    )
    h2 = Deduplicator.compute_hash(
        "What connects these?",
        "Tata Group",
        media_refs=["https://cdn.example/b1.png", "https://cdn.example/b2.png"],
        question_format="CONNECT",
    )
    assert h1 != h2

    # Same text without generic prompt/media stays deterministic
    assert Deduplicator.compute_hash("Who founded Tata Group in 1868?", "Jamsetji Tata") == (
        Deduplicator.compute_hash("Who founded Tata Group in 1868?", "Jamsetji Tata")
    )


def test_post_normalization_hash_matches_dedup_and_patch_recomputes():
    db = SessionLocal()
    doc_id = str(uuid.uuid4())
    qid = str(uuid.uuid4())
    try:
        db.add(Document(
            id=doc_id, filename="wave1a_test.pptx", title="Wave 1A Test",
            file_type="pptx", storage_path="x", processing_status="COMPLETED",
        ))
        db.flush()

        # Simulate candidate normalized before deduplication
        cand = {
            "question_text": "Round 2:\nWhich company makes the Cybertruck?",
            "answer": "A. Tesla",
            "options": ["A) Tesla", "B) Ford"],
            "question_format": "MCQ",
            "question_images": [],
            "image_refs": [],
        }
        normalize_question_dict(cand)
        dedup = Deduplicator()
        unique, _, _ = dedup.deduplicate_batch(db, [cand], [[]], doc_id)
        assert len(unique) == 1
        assert unique[0]["content_hash"] == Deduplicator.compute_hash(
            unique[0]["question_text"], unique[0]["answer"]
        )

        # Persist and PATCH via router -> content_hash must update
        q = Question(
            id=qid, document_id=doc_id,
            content_hash=unique[0]["content_hash"],
            question_text=unique[0]["question_text"],
            answer=unique[0]["answer"],
            topic="Technology",
            question_format="MCQ",
        )
        db.add(q)
        db.commit()

        old_hash = q.content_hash
        update_question(qid, QuestionUpdate(question_text="Which automaker builds the Model S?"), db=db)
        db.refresh(q)
        assert q.content_hash != old_hash
        assert q.content_hash == Deduplicator.compute_hash("Which automaker builds the Model S?", q.answer)
    finally:
        db.query(Question).filter(Question.id == qid).delete()
        db.query(Document).filter(Document.id == doc_id).delete()
        db.commit()
        db.close()


def test_tier2_semantic_dedup_ignores_topic_mismatch():
    db = SessionLocal()
    doc_id = str(uuid.uuid4())
    qid = str(uuid.uuid4())
    try:
        db.add(Document(
            id=doc_id, filename="wave1a_t2.pptx", title="Wave 1A Tier 2",
            file_type="pptx", storage_path="x", processing_status="COMPLETED",
        ))
        db.flush()
        vec = [1.0] + [0.0] * 767
        db.add(Question(
            id=qid, document_id=doc_id,
            content_hash=Deduplicator.compute_hash("Who founded Microsoft in 1975?", "Bill Gates and Paul Allen"),
            question_text="Who founded Microsoft in 1975?",
            answer="Bill Gates and Paul Allen",
            topic="General Knowledge",
            embedding=vec,
        ))
        db.commit()

        dedup = Deduplicator()
        cand = {
            "question_text": "Which two entrepreneurs co-founded Microsoft back in 1975?",
            "answer": "Bill Gates",
            "primary_topic": "Technology",
            "topic": "Technology",
            "question_format": "STANDARD_QA",
        }
        kept, _, _ = dedup.deduplicate_batch(db, [cand], [vec], str(uuid.uuid4()), threshold=0.90)
        assert len(kept) == 1
        assert kept[0]["duplicate_status"] == "POSSIBLE_DUPLICATE"
        assert kept[0]["duplicate_of_id"] == qid
    finally:
        db.query(Question).filter(Question.id == qid).delete()
        db.query(Document).filter(Document.id == doc_id).delete()
        db.commit()
        db.close()
