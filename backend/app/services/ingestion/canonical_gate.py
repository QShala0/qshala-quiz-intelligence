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
from backend.app.services.ingestion.anomaly_rules import (
    HIGH,
    SCRIPT_HOLD_CODES,
    apply_ingest_guard,
    detect_anomalies,
    should_flag_for_review,
)
from backend.app.services.ingestion.question_normalizer import (
    FORMAT_ALIASES,
    normalize_question_dict,
)
from backend.app.services.ingestion.round_types import normalize_round_type, split_round_from_format
from backend.app.services.question_meta_service import infer_media_type

logger = logging.getLogger(__name__)

GUARD_VERSION = "2026-12.2"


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


def _scrub_payload_answer_media(
    payload: Any,
    answer_imgs: List[str],
    answer_vids: List[str],
    question_imgs: Optional[List[str]] = None,
) -> Any:
    """Strip answer_images / answer_videos URLs from clue-side format_payload slots so answer reveals never leak."""
    if not isinstance(payload, dict):
        return payload
    bad_imgs = {u.strip() for u in answer_imgs if isinstance(u, str) and u.strip()}
    bad_vids = {u.strip() for u in answer_vids if isinstance(u, str) and u.strip()}
    q_img_set = {u.strip() for u in (question_imgs or []) if isinstance(u, str) and u.strip()}
    if not bad_imgs and not bad_vids and not ("image_url" in payload and not q_img_set):
        return payload

    updated = dict(payload)
    # Remove single-url keys that leak answer media or refer to stripped posters when question_images is empty
    img_url = updated.get("image_url")
    if isinstance(img_url, str) and img_url.strip():
        if img_url.strip() in bad_imgs or not q_img_set:
            updated.pop("image_url", None)
    vid_url = updated.get("video_url")
    if isinstance(vid_url, str) and vid_url.strip() and vid_url.strip() in bad_vids:
        updated.pop("video_url", None)

    full_img = updated.get("full_image")
    if isinstance(full_img, str) and full_img.strip() and full_img.strip() in bad_imgs:
        updated["full_image"] = None

    items = updated.get("items")
    if isinstance(items, list) and bad_imgs:
        new_items = []
        for it in items:
            if isinstance(it, dict):
                img = it.get("image")
                if isinstance(img, str) and img.strip() in bad_imgs:
                    # For CONNECT drop answer-image items cleanly; for ARRANGE_ORDER keep text item without leaked image
                    if updated.get("type") in ("CONNECT", "CONNECT_4"):
                        continue
                    it = {**it, "image": None}
            new_items.append(it)
        updated["items"] = new_items

    clues = updated.get("clues")
    if isinstance(clues, list) and bad_imgs:
        new_clues = []
        for cl in clues:
            if isinstance(cl, dict) and isinstance(cl.get("images"), list):
                cl = {**cl, "images": [u for u in cl["images"] if not (isinstance(u, str) and u.strip() in bad_imgs)]}
            new_clues.append(cl)
        updated["clues"] = new_clues

    return updated


def _reconcile_format_and_payload(
    fmt: str,
    payload: Any,
    q_imgs: List[str],
    q_vids: List[str],
    q_auds: List[str],
    question_text: str = "",
) -> tuple[str, Any]:
    """Keep question_format and format_payload.type aligned deterministically without dropping payloads."""
    if not isinstance(payload, dict):
        return fmt, payload

    raw_pt = payload.get("type")
    pt = FORMAT_ALIASES.get(raw_pt, raw_pt) if isinstance(raw_pt, str) and raw_pt.strip() else ""

    if fmt == "STANDARD_QA" and pt and pt != "STANDARD_QA":
        if pt == "VISUAL_CLUE":
            if q_imgs:
                fmt = "VISUAL_CLUE"
            elif q_vids:
                fmt = "VIDEO_CLUE"
            else:
                pt = "STANDARD_QA"
        elif pt == "VIDEO_CLUE":
            if q_vids:
                fmt = "VIDEO_CLUE"
            elif q_imgs:
                fmt = "VISUAL_CLUE"
                pt = "VISUAL_CLUE"
            else:
                pt = "STANDARD_QA"
        elif pt == "AUDIO":
            if q_auds:
                fmt = "AUDIO"
            else:
                pt = "STANDARD_QA"
        elif pt == "LVC" and isinstance(payload.get("sets"), list) and any((st or {}).get("clues") for st in payload.get("sets") or []):
            fmt = "LVC"
        elif pt == "THREE_CLUE" and isinstance(payload.get("clues"), list) and len(payload.get("clues") or []) > 0:
            fmt = "THREE_CLUE"
        elif pt == "LIST_IT" and isinstance(payload.get("options"), list) and len(payload.get("options") or []) > 0:
            fmt = "LIST_IT"
        elif pt == "IMAGE_REVEAL" and isinstance(payload.get("reveal_steps"), list) and len(payload.get("reveal_steps") or []) > 0:
            fmt = "IMAGE_REVEAL"
        elif pt == "ARRANGE_ORDER" and isinstance(payload.get("items"), list) and len(payload.get("items") or []) >= 2:
            fmt = "ARRANGE_ORDER"
        elif pt == "CONNECT" and isinstance(payload.get("items"), list) and len(payload.get("items") or []) >= 1:
            fmt = "CONNECT"

    elif fmt == "VISUAL_CLUE" and not q_imgs and not q_vids and isinstance(payload, dict) and payload.get("type") == "VISUAL_CLUE":
        # Answer-image-only question where no question image exists and stem isn't visually deictic -> STANDARD_QA
        from backend.app.services.ingestion.anomaly_rules import _VISUAL_CUE_MISSING_REF
        if not _VISUAL_CUE_MISSING_REF.search(question_text or ""):
            fmt = "STANDARD_QA"
            payload = {k: v for k, v in payload.items() if k != "image_url"}
            payload["type"] = "STANDARD_QA"

    updated = dict(payload)
    updated["type"] = fmt
    if fmt == "VIDEO_CLUE" and q_vids and not updated.get("video_url"):
        updated["video_url"] = q_vids[0]
    elif fmt == "AUDIO" and q_auds and not updated.get("audio_url"):
        updated["audio_url"] = q_auds[0]
    elif fmt == "VISUAL_CLUE" and q_imgs and not updated.get("image_url"):
        updated["image_url"] = q_imgs[0]
    return fmt, updated


def canonicalize_format_payload(payload: Any, canonical_fmt: str) -> Any:
    """Ensure format_payload.type matches canonical format names (e.g. CONNECT_4 -> CONNECT)."""
    if not isinstance(payload, dict):
        return payload
    canonical_fmt = FORMAT_ALIASES.get(canonical_fmt, canonical_fmt)
    p_type = payload.get("type")
    if p_type != canonical_fmt:
        updated = dict(payload)
        updated["type"] = canonical_fmt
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
    split_round_from_format(q)      # "Buzzer" / "Potpourri" are rounds: move them to round_type, keep the real format
    normalize_question_dict(q)
    fmt = q["question_format"]

    # 2. Role-separate media (never let answer_images overlap question_images or leak via image_refs)
    q_imgs = _clean_str_list(q.get("question_images"))
    a_imgs = [u for u in _clean_str_list(q.get("answer_images")) if u not in q_imgs]
    q_vids = _clean_str_list(q.get("question_videos"))
    q_auds = _clean_str_list(q.get("question_audio"))
    q["question_images"] = q_imgs
    q["answer_images"] = a_imgs
    q["image_refs"] = list(dict.fromkeys(q_imgs + a_imgs)) if q_imgs else []

    # 3. Strip answer media from clue-side payload slots & reconcile question_format <-> format_payload.type
    if q.get("format_payload") is not None:
        a_vids = _clean_str_list(q.get("answer_videos"))
        cleaned_payload = _scrub_payload_answer_media(q.get("format_payload"), a_imgs, a_vids, q_imgs)
        fmt, reconciled_payload = _reconcile_format_and_payload(
            fmt, cleaned_payload, q_imgs, q_vids, q_auds, q.get("question_text") or "",
        )
        q["question_format"] = fmt
        q["format_payload"] = canonicalize_format_payload(reconciled_payload, fmt)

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
    preserve_human_release: bool = False,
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
        "round_type": getattr(q, "round_type", None),
        "topic": q.topic,
        "subtopic": q.subtopic,
        "question_images": q.question_images,
        "answer_images": q.answer_images,
        "image_refs": q.image_refs,
        "visual_clues": getattr(q, "visual_clues", None),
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
    q.round_type = row_d["round_type"]
    if normalize_round_type(q.question_type):
        q.question_type = q.question_format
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
    # Hold codes set by repair scripts are not detectable from the row, so keep them while the row stays held.
    if getattr(q, "format_needs_review", False):
        codes += [c for c in (q.anomalies_json or []) if c in SCRIPT_HOLD_CODES and c not in codes]
    q.anomalies_json = codes
    q.guard_version = GUARD_VERSION
    if not preserve_human_release and should_flag_for_review(anoms):
        set_format_review(q, True, reason=",".join(a.code for a in anoms if a.severity == HIGH))
    return codes


def set_format_review(q: Any, value: bool, *, reason: str = "", actor: str = "system:canonical_gate",
                      db: Optional[Session] = None) -> bool:
    """Set Question.format_needs_review and record the change in question_edit_history. Returns True if it changed.

    The history row is written through the question's own session (or ``db``); a row that is not attached to a session
    is still updated, only without a history row.
    """
    old = bool(getattr(q, "format_needs_review", False))
    if old == bool(value):
        return False
    q.format_needs_review = bool(value)
    try:
        from sqlalchemy.orm import object_session

        from backend.app.services.question_meta_service import log_edit

        sess = db or object_session(q)
        if sess is not None and getattr(q, "id", None):
            new_val = f"{bool(value)} ({reason})" if reason else bool(value)
            log_edit(sess, q.id, "format_needs_review", old, new_val, kind="SYSTEM", actor=actor)
    except Exception:  # history must never block the write
        logger.warning("could not log format_needs_review change", exc_info=True)
    return True


def stale_hold_reason(q: Any, codes: Optional[List[str]] = None, *, has_embedding: Optional[bool] = None) -> Optional[str]:
    """Why a held row is still held, or None when the hold is stale (no current HIGH anomaly and no script hold code).

    Pure: never changes the row. ``codes`` defaults to a fresh detect_anomalies() pass over the ORM row.
    """
    if not getattr(q, "format_needs_review", False):
        return "not_held"
    if codes is None:
        codes = [a.code for a in detect_anomalies(q, has_embedding=has_embedding) if a.severity == HIGH]
    script = [c for c in (getattr(q, "anomalies_json", None) or []) if c in SCRIPT_HOLD_CODES]
    if codes:
        return "high:" + ",".join(codes)
    if script:
        return "script:" + ",".join(script)
    if getattr(q, "duplicate_status", None) in ("POSSIBLE_DUPLICATE", "CONFIRMED_DUPLICATE"):
        return "duplicate:" + q.duplicate_status
    if not (getattr(q, "question_text", "") or "").strip() or not (getattr(q, "answer", "") or "").strip():
        return "empty_text_or_answer"
    return None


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
