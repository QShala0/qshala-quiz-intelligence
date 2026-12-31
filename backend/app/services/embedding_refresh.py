"""Keep meaning-based search in step with an edited question.

Called right after a question's words were saved. It runs inside the request on purpose: Cloud Run gives this service no CPU
once the response is sent, so a background task would stall. One short text costs a fraction of a paisa. Never raises: when
the call fails the old vector stays, and scripts/backfill_embeddings.py --ids can refresh it later.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
TIMEOUT_S = 6.0


def embedding_fields(q: Any) -> tuple:
    """The parts of a question its vector is made from."""
    return tuple((getattr(q, c, None) or "") for c in ("question_text", "answer", "explanation", "visual_clues"))


def refresh_after_edit(db: Session, q: Any, before: tuple, provider: Any = None) -> bool:
    """Give the question a new vector when the edit changed its words. True when one was saved."""
    if embedding_fields(q) == before or not (q.question_text or "").strip():
        return False
    try:
        from backend.app.services.ingestion import pipeline
        if provider is None:
            from backend.app.services.ai.factory import get_embedding_provider
            provider = get_embedding_provider()
        if type(provider).__name__ == "LocalEmbeddingProvider":
            return False                      # local vectors live in another space: never mix them into the bank
        legacy = not pipeline.USE_QSHALA_TAGGER
        text = pipeline.embedding_text({
            "primary_topic": q.topic if legacy else None, "topics": (q.topics or []) if legacy else [],
            "question_text": q.question_text or "", "answer": q.answer or "", "visual_clues": q.visual_clues,
            "explanation": q.explanation})
        vectors = asyncio.run(asyncio.wait_for(provider.get_embeddings([text]), TIMEOUT_S))
        if not vectors or not vectors[0]:
            return False
        q.embedding = vectors[0]
        q.embedding_model = pipeline.embedding_model_label(provider)
        db.commit()
        return True
    except Exception as e:                    # search freshness must never fail a save
        logger.warning("search refresh after an edit failed for %s: %s", getattr(q, "id", "?"), type(e).__name__)
        db.rollback()
        return False
