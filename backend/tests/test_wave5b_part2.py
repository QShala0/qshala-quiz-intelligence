"""Regression tests for Wave 5B Part 2: trust-gate accuracy, write-path canonicalization, and trash/repeat integrity."""
import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models.document import Document
from backend.app.models.qshala_tag import QshalaTag
from backend.app.models.question import Question
from backend.app.models.question_meta import DeckMetadata, QuestionRepeat
from backend.app.models.quiz import GeneratedQuestion, Quiz, RetrievalSource
from backend.app.services.question_meta_service import remove_repeats_for_document, update_question_metadata
from backend.app.services.review_queue import needs_review_clause, trusted_question_clause


def test_well_tagged_ignores_superseded_checks_smart_quotes_and_excludes_examples():
    db = SessionLocal()
    doc_id = str(uuid.uuid4())
    q_sup, q_smart, q_ex, q_dup_rev = [str(uuid.uuid4()) for _ in range(4)]
    try:
        db.add(Document(id=doc_id, filename="t.pptx", title="T", file_type="pptx", storage_path="x", processing_status="COMPLETED"))
        db.flush()
        for qid, slot, dup, fnr in [
            (q_sup, "LIVE", "UNIQUE", False),
            (q_smart, "LIVE", "UNIQUE", False),
            (q_ex, "EXAMPLE", "UNIQUE", False),
            (q_dup_rev, "LIVE", "POSSIBLE_DUPLICATE", True),
        ]:
            db.add(Question(id=qid, document_id=doc_id, question_text=f"Q {qid}", answer="Ans", topic="Science", slot=slot, duplicate_status=dup, format_needs_review=fnr))
        db.flush()
        now = datetime.now(timezone.utc)
        # Superseded good tag + current weak draft must NOT pass trust gate
        db.add(QshalaTag(question_id=q_sup, status="superseded", source="LLM", topic_l1="Science & Tech", subtopic_l2="Physics", fit="good", confidence=0.95, created_at=now - timedelta(minutes=10)))
        db.add(QshalaTag(question_id=q_sup, status="draft", source="LLM", topic_l1="Science & Tech", subtopic_l2="Uncategorized", fit="weak", confidence=0.40, created_at=now))
        # Smart-apostrophe format subtopic must NOT pass trust gate
        db.add(QshalaTag(question_id=q_smart, status="draft", source="LLM", topic_l1="Arts", subtopic_l2="List \u2018em Down", fit="good", confidence=0.90, created_at=now))
        # Valid tag on EXAMPLE slide or POSSIBLE_DUPLICATE must behave properly
        db.add(QshalaTag(question_id=q_ex, status="confirmed", source="HUMAN", topic_l1="Science & Tech", subtopic_l2="Physics", fit="good", confidence=0.99, verified_by="quizmaster", created_at=now))
        db.commit()

        trusted = {r[0] for r in db.query(Question.id).filter(Question.document_id == doc_id, trusted_question_clause()).all()}
        assert q_sup not in trusted
        assert q_smart not in trusted

        # Default Knowledge Base & prompt-quiz save never surface EXAMPLE slides even when well-tagged
        client = TestClient(app)
        kb_ids = {x["id"] for x in client.get("/api/v1/questions", params={"document_id": doc_id, "held": "exclude"}).json()}
        assert q_ex not in kb_ids
        assert client.post("/api/v1/prompt-quiz/save", json={"prompt": "ex", "question_ids": [q_ex]}).status_code == 400

        nr_ids = {r[0] for r in db.query(Question.id).filter(Question.document_id == doc_id, needs_review_clause()).all()}
        assert q_dup_rev not in nr_ids
    finally:
        db.query(QshalaTag).filter(QshalaTag.question_id.in_([q_sup, q_smart, q_ex, q_dup_rev])).delete(synchronize_session=False)
        db.query(Question).filter(Question.document_id == doc_id).delete(synchronize_session=False)
        db.query(Document).filter(Document.id == doc_id).delete(synchronize_session=False)
        db.commit()
        db.close()


def test_meta_and_topic_paths_canonicalize_and_satisfy_trust_gate():
    client = TestClient(app)
    db = SessionLocal()
    doc_id, q_id = str(uuid.uuid4()), str(uuid.uuid4())
    try:
        db.add(Document(id=doc_id, filename="m.pptx", title="M", file_type="pptx", storage_path="x", processing_status="COMPLETED"))
        db.flush()
        db.add(Question(
            id=q_id, document_id=doc_id, question_text="Connect these two clues", answer="Solar System",
            topic="Space", question_format="STANDARD_QA",
            question_images=["https://cdn.example/clue1.png", "https://cdn.example/clue2.png"],
            format_payload={
                "type": "CONNECT",
                "extraction": {"confidence": 0.95, "needs_review": False, "route": "accept", "reasons": []},
                "items": [{"order": 1, "image": "https://cdn.example/clue1.png"}, {"order": 2, "image": "https://cdn.example/clue2.png"}],
            },
        ))
        db.commit()

        meta = update_question_metadata(db, q_id, {"question_format": "CONNECT_4"}, actor="tester")
        db.commit()
        q = db.query(Question).filter(Question.id == q_id).first()
        assert q.question_format == "CONNECT"
        assert meta.question_format == "CONNECT"

        r_tp = client.put(f"/api/v1/questions/{q_id}/topic-paths", json={
            "paths": [{"l1": "Science & Tech", "l2": "Space", "keywords": ["planets"]}],
            "actor": "tester",
        })
        assert r_tp.status_code == 200, r_tp.text
        trusted = {r[0] for r in db.query(Question.id).filter(Question.id == q_id, trusted_question_clause()).all()}
        assert q_id in trusted
    finally:
        from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTagChange
        from backend.app.models.question_meta import QuestionEditHistory, QuestionTopicPath
        for m in (QshalaTagChange, QshalaTag, QuestionTopicPath, QuestionEditHistory, QshalaQuestionMetadata):
            db.query(m).filter(m.question_id == q_id).delete(synchronize_session=False)
        db.query(Question).filter(Question.id == q_id).delete(synchronize_session=False)
        db.query(DeckMetadata).filter(DeckMetadata.document_id == doc_id).delete(synchronize_session=False)
        db.query(Document).filter(Document.id == doc_id).delete(synchronize_session=False)
        db.commit()
        db.close()


def test_review_action_change_and_provenance_str_removal_and_duplicate_chain_repoint():
    client = TestClient(app)
    db = SessionLocal()
    doc_a, doc_b = str(uuid.uuid4()), str(uuid.uuid4())
    q_orig, q_cand, q_chain = [str(uuid.uuid4()) for _ in range(3)]
    tag_id = str(uuid.uuid4())
    try:
        db.add(Document(id=doc_a, filename="a.pptx", title="Deck A", file_type="pptx", storage_path="x", processing_status="COMPLETED"))
        db.add(Document(id=doc_b, filename="b.pptx", title="Deck B", file_type="pptx", storage_path="y", processing_status="COMPLETED"))
        db.flush()
        db.add(Question(
            id=q_orig, document_id=doc_a, question_text="Old text", answer="Old ans", topic="History",
            question_images=["https://cdn.example/old.png"], image_refs=["https://cdn.example/old.png"],
            provenance_decks=[doc_a, {"document_id": doc_b, "slide_id": None}], occurrence_count=2,
        ))
        db.add(QuestionRepeat(question_id=q_orig, document_id=doc_b, match_type="EXACT"))
        db.add(Question(
            id=q_cand, document_id=doc_b, question_text="Cleaner candidate question", answer="Clean ans", topic="History",
            duplicate_status="POSSIBLE_DUPLICATE", duplicate_of_id=q_orig,
            question_images=[], answer_images=[], image_refs=[],
        ))
        db.add(Question(
            id=q_chain, document_id=doc_b, question_text="Chained question", answer="Clean ans", topic="History",
            duplicate_status="POSSIBLE_DUPLICATE", duplicate_of_id=q_cand,
        ))
        db.add(QshalaTag(id=tag_id, question_id=q_cand, status="draft", source="LLM", topic_l1="History & Heritage", subtopic_l2="Ancient History", fit="good", confidence=0.8))
        quiz = Quiz(id=str(uuid.uuid4()), title="Q", topic="History", question_count=1)
        db.add(quiz)
        db.flush()
        gq = GeneratedQuestion(id=str(uuid.uuid4()), quiz_id=quiz.id, question_text="x", answer="y", order_index=1)
        db.add(gq)
        db.flush()
        rs = RetrievalSource(id=str(uuid.uuid4()), generated_question_id=gq.id, historical_question_id=q_cand, document_id=doc_b, relevance_score=0.9)
        db.add(rs)
        db.commit()

        # 1. review/{tag_id}/action change must not crash
        r_chg = client.post(f"/api/v1/qshala/review/{tag_id}/action", json={"action": "change", "new_subtopic_l2": "Modern History", "actor": "tester"})
        assert r_chg.status_code == 200, r_chg.text

        # 2. remove_repeats_for_document handles bare str entries in provenance_decks
        removed = remove_repeats_for_document(db, doc_b)
        db.commit()
        assert removed == 1

        # 3. resolve-duplicate keeps candidate (clearing old images []), migrates tag, repoints chain & RetrievalSource
        r_res = client.post(f"/api/v1/questions/{q_cand}/resolve-duplicate", json={"action": "MERGE", "keep": "CANDIDATE"})
        assert r_res.status_code == 200, r_res.text
        db.expire_all()
        orig_after = db.query(Question).filter(Question.id == q_orig).first()
        chain_after = db.query(Question).filter(Question.id == q_chain).first()
        rs_after = db.query(RetrievalSource).filter(RetrievalSource.id == rs.id).first()
        assert orig_after.question_images == []
        assert orig_after.question_text == "Cleaner candidate question"
        assert chain_after.duplicate_of_id == q_orig
        assert rs_after.historical_question_id == q_orig

        # 4. Single-question DELETE creates a recoverable Trash snapshot
        r_del = client.delete(f"/api/v1/questions/{q_chain}")
        assert r_del.status_code == 200 and r_del.json()["trash_id"]
        r_rest = client.post(f"/api/v1/trash/{r_del.json()['trash_id']}/restore")
        assert r_rest.status_code == 200 and r_rest.json()["restored"]["questions"] == 1
    finally:
        from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTagChange
        from backend.app.models.question_meta import QuestionEditHistory, QuestionTopicPath
        db.query(RetrievalSource).filter(RetrievalSource.generated_question_id == gq.id).delete(synchronize_session=False)
        db.query(GeneratedQuestion).filter(GeneratedQuestion.quiz_id == quiz.id).delete(synchronize_session=False)
        db.query(Quiz).filter(Quiz.id == quiz.id).delete(synchronize_session=False)
        for m in (QshalaTagChange, QshalaTag, QuestionTopicPath, QuestionEditHistory, QshalaQuestionMetadata, QuestionRepeat):
            db.query(m).filter(m.question_id.in_([q_orig, q_cand, q_chain])).delete(synchronize_session=False)
        db.query(Question).filter(Question.id.in_([q_orig, q_cand, q_chain])).delete(synchronize_session=False)
        db.query(Document).filter(Document.id.in_([doc_a, doc_b])).delete(synchronize_session=False)
        db.commit()
        db.close()
