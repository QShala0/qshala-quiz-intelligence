"""Tests for Wave 4: park_untagged_for_review, Gemini thinking/token config, and chunk bisection."""
import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.qshala_tag import QshalaTag
from backend.app.models.question import Question
from backend.app.services.ai.gemini_provider import _thinking_config
from backend.app.services.tagging.qshala_batch import park_untagged_for_review, tag_questions_batched


def test_thinking_config_minimal_vs_low():
    assert _thinking_config("gemini-2.5-flash", "minimal") == {"thinking_budget": 0}
    assert _thinking_config("gemini-2.5-flash", "low") == {"thinking_budget": 128}
    assert _thinking_config("gemini-3.5-flash-lite", "minimal") == {"thinking_level": "MINIMAL"}


def test_park_untagged_for_review_creates_draft_rows():
    db = SessionLocal()
    doc_id = str(uuid.uuid4())
    qid = str(uuid.uuid4())
    try:
        db.add(Document(id=doc_id, filename="w4_park.pptx", title="W4 Park", file_type="pptx", storage_path="x", processing_status="COMPLETED"))
        db.flush()
        q = Question(id=qid, document_id=doc_id, content_hash="h_w4_park", question_text="Who wrote Gitanjali?", answer="Tagore", topic="Literature")
        db.add(q)
        db.commit()

        parked = park_untagged_for_review(db, [q], model="gemini-3.5-flash-lite", reason="simulated failure")
        db.commit()
        assert parked == 1
        tag = db.query(QshalaTag).filter(QshalaTag.question_id == qid).first()
        assert tag is not None
        assert tag.status == "draft"
        assert "simulated failure" in (tag.verification_notes or "")
    finally:
        db.query(QshalaTag).filter(QshalaTag.question_id == qid).delete()
        db.query(Question).filter(Question.id == qid).delete()
        db.query(Document).filter(Document.id == doc_id).delete()
        db.commit()
        db.close()


def test_chunk_bisection_isolates_single_bad_item():
    db = SessionLocal()
    doc_id = str(uuid.uuid4())
    qids = [str(uuid.uuid4()) for _ in range(4)]
    try:
        db.add(Document(id=doc_id, filename="w4_bisect.pptx", title="W4 Bisect", file_type="pptx", storage_path="x", processing_status="COMPLETED"))
        db.flush()
        qs = []
        for idx, qid in enumerate(qids):
            q = Question(
                id=qid, document_id=doc_id, content_hash=f"h_bisect_{idx}",
                question_text=f"Sample question number {idx} about science and physics?",
                answer=f"Answer {idx}", topic="Science",
            )
            db.add(q)
            qs.append(q)
        db.commit()

        async def _mock_gen(prompt, **kwargs):
            # Fail whenever item n=2 is present in the prompt (simulates 1 poisonous question)
            if "[n=2]" in prompt:
                raise ValueError("truncated JSON on item 2")
            results = []
            for n in range(4):
                if f"[n={n}]" in prompt:
                    results.append({
                        "n": n,
                        "fit": "good",
                        "india_international": "International",
                        "topics": [{"theme": "Science", "subtopic_l2": "Physics", "keywords": ["Physics"]}],
                    })
            return {"results": results}, {"in": 100, "out": 40, "think": 0, "cached": 0}

        provider = SimpleNamespace(generate_json_schema=AsyncMock(side_effect=_mock_gen))
        stats = asyncio.run(tag_questions_batched(db, qs, provider=provider, model="gemini-3.5-flash-lite"))
        db.commit()

        assert stats["draft"] == 4
        tags_by_q = {t.question_id: t for t in db.query(QshalaTag).filter(QshalaTag.question_id.in_(qids)).all()}
        for idx in (0, 1, 3):
            assert tags_by_q[qids[idx]].fit == "good"
        assert tags_by_q[qids[2]].fit == "none"
        assert "failed" in (tags_by_q[qids[2]].verification_notes or "").lower()
    finally:
        from backend.app.models.qshala_tag import QshalaTagChange
        from backend.app.models.question_meta import QuestionTopicPath
        db.query(QshalaTagChange).filter(QshalaTagChange.question_id.in_(qids)).delete(synchronize_session=False)
        db.query(QshalaTag).filter(QshalaTag.question_id.in_(qids)).delete(synchronize_session=False)
        db.query(QuestionTopicPath).filter(QuestionTopicPath.question_id.in_(qids)).delete(synchronize_session=False)
        db.query(Question).filter(Question.id.in_(qids)).delete(synchronize_session=False)
        db.query(Document).filter(Document.id == doc_id).delete()
        db.commit()
        db.close()
