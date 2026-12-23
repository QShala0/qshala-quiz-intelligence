"""Single canonical write gate for Question records and Document.question_count sync.

Every write path (ingestion pipeline, PATCH /questions/{id}, duplicate merge, re-extraction,
and bank remediation scripts) should pass through this module so normalization, media role
separation, payload canonicalization, content_hash, media_type, and anomaly guarding never drift.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.services.deduplication.deduplicator import Deduplicator
from backend.app.services.ingestion.anomaly_rules import apply_ingest_guard, detect_anomalies, should_flag_for_review
from backend.app.services.ingestion.question_normalizer import (
    FORMAT_ALIASES,
    normalize_question_dict,
)
from backend.app.services.question_meta_service import infer_media_type

logger = logging.getLogger(__name__)

GUARD_VERSION = "2026-12.1"


def _clean_str_list(vals: Any) -> List[str]:
    if not isinstance(vals, list):
        return []
    out: List[str] = []
    seen = set()
    for v in vals:
        if isinstance(v, str):
            s = v.strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    return out


def canonicalize_format_payload(payload: Any, canonical_fmt: str) -> Any:
    """Ensure format_payload.type matches canonical format names (e.g. CONNECT_4 -> CONNECT)."""
    if not isinstance(payload, dict):
        return payload
    p_type = payload.get("type")
    if isinstance(p_type, str) and p_type in FORMAT_ALIASES:
        updated = dict(payload)
        updated["type"] = FORMAT_ALIASES[p_type]
        return updated
    if p_type == "CONNECT_4" or (canonical_fmt == "CONNECT" and p_type == "CONNECT_4"):
        updated = dict(payload)
        updated["type"] = "CONNECT"
        return updated
    return payload


def canonicalize_question_record(
    q: Dict[str, Any],
    *,
    topic: Optional[str] = None,
    subtopic: Optional[str] = None,
    has_embedding: Optional[bool] = None,
) -> Dict[str, Any]:
    """Enforce all Question invariants in strict deterministic order (in-place)."""
    # 1. Canonicalize question_format and normalize text/answer/options
    raw_fmt = (q.get("_meta") or {}).get("question_format") or q.get("question_format") or q.get("question_type") or "QA"
    q["question_format"] = raw_fmt
    normalize_question_dict(q)
    fmt = q["question_format"]

    # 2. Role-separate media (never let answer_images overlap question_images or leak via image_refs)
    q_imgs = _clean_str_list(q.get("question_images"))
    a_imgs = [u for u in _clean_str_list(q.get("answer_images")) if u not in q_imgs]
    q["question_images"] = q_imgs
    q["answer_images"] = a_imgs
    q["image_refs"] = list(dict.fromkeys(q_imgs + a_imgs)) if q_imgs else []

    # 3. Canonicalize format_payload.type
    if q.get("format_payload") is not None:
        q["format_payload"] = canonicalize_format_payload(q.get("format_payload"), fmt)

    # 4. Question-only media_type
    q["media_type"] = infer_media_type(q)

    # 5. Canonical content_hash (never fall back to image_refs)
    q["content_hash"] = Deduplicator.compute_hash(
        q.get("question_text") or "",
        q.get("answer") or "",
        media_refs=q_imgs,
        question_format=fmt,
    )

    # 6. Anomaly guard & version stamp
    apply_ingest_guard(q, topic=topic, subtopic=subtopic, has_embedding=has_embedding)
    q.setdefault("_ingest", {})["guard_version"] = GUARD_VERSION
    return q


def canonicalize_question_orm(
    q: Any,
    *,
    has_embedding: Optional[bool] = None,
) -> List[str]:
    """Apply canonicalize_question_record invariants onto a Question ORM instance in-place.
    Returns detected anomaly codes. Does not commit."""
    row_d: Dict[str, Any] = {
        "id": q.id,
        "question_text": q.question_text,
        "answer": q.answer,
        "options": q.options,
        "explanation": q.explanation,
        "question_format": q.question_format,
        "format_payload": q.format_payload,
        "topic": q.topic,
        "subtopic": q.subtopic,
        "question_images": q.question_images,
        "answer_images": q.answer_images,
        "image_refs": q.image_refs,
        "question_audio": q.question_audio,
        "audio_refs": q.audio_refs,
        "answer_audio": q.answer_audio,
        "question_videos": q.question_videos,
        "video_refs": q.video_refs,
        "answer_videos": q.answer_videos,
        "source_slide_range": q.source_slide_range,
    }
    if has_embedding is None:
        has_embedding = getattr(q, "embedding", None) is not None

    canonicalize_question_record(
        row_d,
        topic=q.topic,
        subtopic=q.subtopic,
        has_embedding=has_embedding,
    )
    q.question_format = row_d["question_format"]
    q.question_text = row_d["question_text"]
    q.answer = row_d["answer"]
    q.options = row_d["options"]
    q.question_images = row_d["question_images"]
    q.answer_images = row_d["answer_images"]
    q.image_refs = row_d["image_refs"]
    q.format_payload = row_d["format_payload"]
    q.content_hash = row_d["content_hash"]

    anoms = detect_anomalies(row_d, has_embedding=has_embedding)
    codes = [a.code for a in anoms]
    q.anomalies_json = codes
    q.guard_version = GUARD_VERSION
    if should_flag_for_review(anoms):
        q.format_needs_review = True
    return codes


def sync_document_question_count(db: Session, document_id: Optional[str]) -> Optional[int]:
    """Recompute and persist Document.question_count from live Question rows."""
    if not document_id:
        return None
    from backend.app.models.document import Document
    from backend.app.models.question import Question

    doc = db.query(Document).filter(Document.id == document_id).first()
    if doc is None:
        return None
    actual = int(db.query(func.count(Question.id)).filter(Question.document_id == document_id).scalar() or 0)
    if (doc.question_count or 0) != actual:
        doc.question_count = actual
    return actual
