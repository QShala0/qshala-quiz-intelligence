"""Business logic for quarantined held decks: R2 pinning, pipeline re-run diffs,
selective candidate salvage, and soft delete."""
from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from backend.app.models.document import Document
from backend.app.models.held_deck import HeldDeck, HeldDeckCandidate
from backend.app.models.question import Question, generate_uuid
from backend.app.models.question_meta import QuestionEditHistory
from backend.app.services.deduplication.deduplicator import Deduplicator
from backend.app.services.ingestion.canonical_gate import (
    GUARD_VERSION,
    canonicalize_question_record,
    sync_document_question_count,
)
from backend.app.services.storage.r2_storage import CloudflareR2Service, get_r2_service

SUPPORTED_DECK_EXTS = {".pptx", ".ppt", ".pdf"}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _actor_name(user: Any) -> str:
    return (
        getattr(user, "username", None)
        or getattr(user, "display_name", None)
        or getattr(user, "id", None)
        or "admin"
    )


def _norm_pair(question_text: Optional[str], answer_text: Optional[str]) -> Tuple[str, str]:
    qt = " ".join((question_text or "").lower().split())
    ans = " ".join((answer_text or "").lower().split())
    return qt, ans


def pin_deck_to_quarantine(
    source_sha256: str,
    filename: str,
    *,
    file_path: Optional[str] = None,
    data: Optional[bytes] = None,
    source_r2_key: Optional[str] = None,
    r2: Optional[CloudflareR2Service] = None,
) -> str:
    """Copy a deck file to R2 under `quarantine/<source_sha256>/...`."""
    svc = r2 or get_r2_service()
    if not svc or not svc.is_configured:
        raise RuntimeError("R2 storage must be configured to pin quarantine sources")
    return svc.pin_quarantine_source(
        source_sha256,
        filename,
        file_path=file_path,
        data=data,
        source_r2_key=source_r2_key,
    )


def _extract_candidates_from_file(file_path: Path, deck_id: str, filename: str) -> List[Dict[str, Any]]:
    """Run parser -> classifier -> extractor -> canonical_gate in memory (zero DB writes)."""
    from backend.app.services.ingestion.pdf_parser import PDFParser
    from backend.app.services.ingestion.pptx_parser import PPTXParser
    from backend.app.services.ingestion.question_extractor import QuestionExtractor
    from backend.app.services.ingestion.slide_classifier import SlideClassifier

    ext = os.path.splitext(filename)[1].lower()
    if ext in (".pptx", ".ppt"):
        raw_slides = PPTXParser(str(file_path), deck_id, write_to_disk=False).parse()
    elif ext == ".pdf":
        raw_slides = PDFParser(str(file_path), deck_id).parse()
    else:
        raise HTTPException(status_code=422, detail=f"Unsupported quarantined deck extension: {ext or '(none)'}")

    from backend.app.services.ingestion.deck_gate import redact_secret_slides
    redact_secret_slides(raw_slides)      # a re-run sends its rows to the browser

    deck_types = SlideClassifier().classify_deck(raw_slides)
    for slide, stype in zip(raw_slides, deck_types):
        slide["slide_type"] = stype

    title = os.path.splitext(os.path.basename(filename))[0] or filename
    extracted = QuestionExtractor().extract_from_slides(raw_slides, doc_title=title, doc_year=None)
    from backend.app.services.ingestion.anomaly_rules import apply_deck_guard

    for q in extracted:
        canonicalize_question_record(
            q,
            topic=q.get("primary_topic") or "General Knowledge",
            subtopic="Physics" if q.get("subtopic") is None else q.get("subtopic"),
            has_embedding=True,
        )
    apply_deck_guard(extracted)
    return extracted


def _assert_not_shadow(held_deck: HeldDeck, action: str) -> None:
    if (held_deck.status or "").strip() == "shadow":
        raise HTTPException(
            status_code=409,
            detail=f"Cannot {action} a shadow held-deck observation (status='shadow').",
        )


def rerun_held_deck(
    db: Session,
    held_deck: HeldDeck,
    *,
    r2: Optional[CloudflareR2Service] = None,
) -> Dict[str, Any]:
    """Download pinned source from `quarantine/` and compare fresh extraction against held candidates."""
    _assert_not_shadow(held_deck, "rerun")
    if not held_deck.quarantine_r2_key:
        raise HTTPException(status_code=422, detail="Held deck has no pinned source in quarantine/")

    svc = r2 or get_r2_service()
    if not svc or not svc.is_configured:
        raise HTTPException(status_code=503, detail="R2 object storage is not configured")

    ext = os.path.splitext(held_deck.filename or "")[1].lower() or ".pptx"
    with tempfile.TemporaryDirectory(prefix="qshala_rerun_") as tmpdir:
        dest = Path(tmpdir) / f"source{ext}"
        try:
            svc.download_to_file(held_deck.quarantine_r2_key, dest)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Pinned quarantine source not found in R2")
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to download quarantined source: {exc}")

        fresh_rows = _extract_candidates_from_file(dest, held_deck.id, held_deck.filename)

    by_pair: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    by_range: Dict[str, List[Dict[str, Any]]] = {}
    for idx, fq in enumerate(fresh_rows):
        fq["_matched"] = False
        fq["_idx"] = idx
        pair = _norm_pair(fq.get("question_text"), fq.get("answer"))
        if pair[0]:
            by_pair.setdefault(pair, []).append(fq)
        srange = (fq.get("source_slide_range") or "").strip()
        if srange:
            by_range.setdefault(srange, []).append(fq)

    items: List[Dict[str, Any]] = []
    now_clean = 0
    still_failing = 0
    newly_held = 0
    changed_unmatched = 0

    for cand in held_deck.candidates:
        old_codes = list(cand.fault_codes or [])
        pair = _norm_pair(cand.question_text, cand.answer_text)
        match = None
        for bucket_list in (by_pair.get(pair, []), by_range.get((cand.slide_range or "").strip(), [])):
            for candidate_new in bucket_list:
                if not candidate_new.get("_matched"):
                    match = candidate_new
                    candidate_new["_matched"] = True
                    break
            if match is not None:
                break

        if match is None:
            changed_unmatched += 1
            items.append({
                "bucket": "changed_unmatched",
                "candidate_id": cand.id,
                "slide_range": cand.slide_range,
                "question_text": cand.question_text,
                "answer_text": cand.answer_text,
                "old_fault_codes": old_codes,
                "new_fault_codes": [],
                "salvageable": bool(cand.salvageable),
            })
            continue

        ingest = match.get("_ingest") or {}
        new_codes = [str(c) for c in (ingest.get("review_reasons") or [])]
        ans = (match.get("answer") or "").strip()
        is_clean = not bool(ingest.get("needs_review")) and len(new_codes) == 0 and bool(ans)
        if is_clean:
            now_clean += 1
            bucket = "now_clean"
        else:
            still_failing += 1
            bucket = "still_failing"

        items.append({
            "bucket": bucket,
            "candidate_id": cand.id,
            "slide_range": match.get("source_slide_range") or cand.slide_range,
            "question_text": match.get("question_text") or cand.question_text,
            "answer_text": ans or cand.answer_text,
            "old_fault_codes": old_codes,
            "new_fault_codes": new_codes,
            "salvageable": bool(ans),
        })

    for fq in fresh_rows:
        if fq.get("_matched"):
            continue
        ingest = fq.get("_ingest") or {}
        new_codes = [str(c) for c in (ingest.get("review_reasons") or [])]
        ans = (fq.get("answer") or "").strip()
        if bool(ingest.get("needs_review")) or new_codes or not ans:
            newly_held += 1
            items.append({
                "bucket": "newly_held",
                "candidate_id": None,
                "slide_range": fq.get("source_slide_range"),
                "question_text": fq.get("question_text") or "",
                "answer_text": ans,
                "old_fault_codes": [],
                "new_fault_codes": new_codes or ["MISSING_ANSWER"],
                "salvageable": bool(ans),
            })

    return {
        "held_deck_id": held_deck.id,
        "status": held_deck.status,
        "parser_version": GUARD_VERSION,
        "now_clean": now_clean,
        "still_failing": still_failing,
        "newly_held": newly_held,
        "changed_unmatched": changed_unmatched,
        "items": items,
    }


def _resolve_or_create_salvage_document(
    db: Session,
    held_deck: HeldDeck,
    actor_user: Any,
) -> Document:
    """Use the held upload's own Document, else a non-null `file_sha256` match, else create one at salvage time."""
    sha = (held_deck.source_sha256 or "").strip()
    doc: Optional[Document] = None
    if held_deck.document_id:
        doc = (
            db.query(Document)
            .filter(Document.id == held_deck.document_id, Document.processing_status == "HELD")
            .first()
        )
    if doc is None and sha:
        doc = (
            db.query(Document)
            .filter(Document.file_sha256.isnot(None), Document.file_sha256 == sha)
            .first()
        )

    if doc is None:
        ext = os.path.splitext(held_deck.filename or "")[1].lstrip(".").lower() or "pptx"
        title = os.path.splitext(os.path.basename(held_deck.filename or "Held Deck"))[0] or "Held Deck"
        doc = Document(
            id=generate_uuid(),
            filename=held_deck.filename,
            title=title[:255],
            file_type=ext[:50],
            storage_path=held_deck.quarantine_r2_key or f"quarantine/{sha or 'unhashed'}/{held_deck.filename}",
            source="QUARANTINE_SALVAGE",
            file_sha256=sha or None,
            slide_count=held_deck.slide_count or 0,
            question_count=0,
            processing_status="COMPLETED",
            uploaded_by_user_id=getattr(actor_user, "id", None),
            uploaded_by_name=getattr(actor_user, "display_name", None) or getattr(actor_user, "username", None),
        )
        db.add(doc)
        db.flush()

    if doc.processing_status == "HELD":
        # Its questions are in the bank from now on. Left as HELD, search, the quiz builder and the deck list skip them.
        doc.processing_status = "COMPLETED"
        doc.processing_error = None

    held_deck.document_id = doc.id
    return doc


def salvage_held_candidates(
    db: Session,
    held_deck: HeldDeck,
    candidate_ids: List[str],
    reason: str,
    actor_user: Any,
) -> Dict[str, Any]:
    """Promote selected salvageable candidates into `questions` (`format_needs_review=True`)."""
    _assert_not_shadow(held_deck, "salvage")
    if held_deck.status == "resolved_deleted":
        raise HTTPException(status_code=422, detail="Cannot salvage candidates from a deleted held deck")

    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise HTTPException(status_code=422, detail="A non-empty salvage reason is required")

    dedup_ids = list(dict.fromkeys(candidate_ids))
    if not dedup_ids:
        raise HTTPException(status_code=422, detail="Select at least one candidate to salvage")

    candidates = (
        db.query(HeldDeckCandidate)
        .filter(
            HeldDeckCandidate.held_deck_id == held_deck.id,
            HeldDeckCandidate.id.in_(dedup_ids),
        )
        .all()
    )
    found_by_id = {c.id: c for c in candidates}
    missing = [cid for cid in dedup_ids if cid not in found_by_id]
    if missing:
        raise HTTPException(
            status_code=404,
            detail=f"Candidate(s) not found on held deck {held_deck.id}: {', '.join(missing)}",
        )

    unsalvageable = [cid for cid in dedup_ids if not bool(found_by_id[cid].salvageable)]
    if unsalvageable:
        raise HTTPException(
            status_code=422,
            detail=(
                "Cannot salvage candidate(s) marked salvageable=false: "
                + ", ".join(unsalvageable)
            ),
        )

    already_salvaged = [cid for cid in dedup_ids if found_by_id[cid].salvaged_question_id]
    if already_salvaged:
        raise HTTPException(
            status_code=422,
            detail=f"Candidate(s) already salvaged: {', '.join(already_salvaged)}",
        )

    doc = _resolve_or_create_salvage_document(db, held_deck, actor_user)
    actor_label = _actor_name(actor_user)
    created_ids: List[str] = []

    for cid in dedup_ids:
        cand = found_by_id[cid]
        payload = dict(cand.payload) if isinstance(cand.payload, dict) else {}
        q_text = (cand.question_text or payload.get("question_text") or "").strip()
        ans_text = (cand.answer_text or payload.get("answer") or payload.get("answer_text") or "").strip()
        q_fmt = payload.get("question_format") or payload.get("question_type") or "STANDARD_QA"
        q_imgs = list(payload.get("question_images") or [])
        a_imgs = list(payload.get("answer_images") or [])
        all_imgs = list(dict.fromkeys(q_imgs + a_imgs)) if q_imgs else []

        c_hash = Deduplicator.compute_hash(
            q_text,
            ans_text,
            media_refs=q_imgs,
            question_format=q_fmt,
        )

        q_obj = Question(
            id=generate_uuid(),
            content_hash=c_hash,
            document_id=doc.id,
            question_text=q_text,
            answer=ans_text,
            options=payload.get("options"),
            explanation=payload.get("explanation"),
            topic=(payload.get("topic") or payload.get("primary_topic") or "General Knowledge")[:100],
            subtopic=payload.get("subtopic"),
            topics=list(payload.get("topics") or [payload.get("topic") or "General Knowledge"]),
            tags=list(payload.get("tags") or []),
            question_format=q_fmt,
            question_type=payload.get("question_type") or "SLIDE_QA",
            format_payload=payload.get("format_payload"),
            play_mode=payload.get("play_mode"),
            round_type=payload.get("round_type"),
            slot=payload.get("slot") or "LIVE",
            topic_label=payload.get("topic_label"),
            # Provenance stays in its normal deck-reference format; salvage audit lives on
            # QuestionEditHistory (kind='SALVAGE') + HeldDeckCandidate.salvaged_question_id.
            provenance_decks=[{"document_id": doc.id, "slide_id": None}],
            occurrence_count=1,
            format_needs_review=True,
            anomalies_json=list(payload.get("anomalies") or []),
            guard_version=GUARD_VERSION,
            image_refs=all_imgs,
            question_images=q_imgs,
            answer_images=a_imgs,
            audio_refs=list(payload.get("audio_refs") or []),
            question_audio=list(payload.get("question_audio") or []),
            answer_audio=list(payload.get("answer_audio") or []),
            video_refs=list(payload.get("video_refs") or []),
            question_videos=list(payload.get("question_videos") or []),
            answer_videos=list(payload.get("answer_videos") or []),
            visual_clues=payload.get("visual_clues"),
            audio_transcript=payload.get("audio_transcript"),
            video_transcript=payload.get("video_transcript"),
            raw_media_refs=list(payload.get("raw_media_refs") or []),
            source_slide_range=cand.slide_range,
            duplicate_status="UNIQUE",
        )
        db.add(q_obj)
        db.flush()

        cand.salvaged_question_id = q_obj.id
        db.add(
            QuestionEditHistory(
                question_id=q_obj.id,
                field="salvage",
                old_value=None,
                new_value=clean_reason,
                kind="SALVAGE",
                actor=actor_label,
            )
        )
        created_ids.append(q_obj.id)

    doc_count = sync_document_question_count(db, doc.id)
    held_deck.status = "resolved_salvaged"
    held_deck.resolved_at = _utcnow()
    held_deck.resolved_by = actor_label
    held_deck.resolution = clean_reason
    db.commit()

    try:
        from backend.app.routers.stats import invalidate_stats_cache
        invalidate_stats_cache()
    except Exception:
        pass

    return {
        "held_deck_id": held_deck.id,
        "document_id": doc.id,
        "status": held_deck.status,
        "salvaged_count": len(created_ids),
        "question_ids": created_ids,
        "document_question_count": doc_count,
        "held_candidate_count": held_deck.candidate_count,
    }


def soft_delete_held_deck(
    db: Session,
    held_deck: HeldDeck,
    reason: Optional[str],
    actor_user: Any,
) -> HeldDeck:
    """Soft-delete a held deck: preserve the DB row and pinned R2 source object."""
    _assert_not_shadow(held_deck, "delete")
    held_deck.status = "resolved_deleted"
    held_deck.resolved_at = _utcnow()
    held_deck.resolved_by = _actor_name(actor_user)
    held_deck.resolution = (reason or "").strip() or "Deleted from held decks queue"

    # Remove the un-ingested HELD upload stub if zero questions belong to it so Recent Uploads stays tidy.
    if held_deck.document_id:
        stub_doc = db.query(Document).filter(Document.id == held_deck.document_id).first()
        if stub_doc and stub_doc.processing_status == "HELD":
            has_q = db.query(Question.id).filter(Question.document_id == stub_doc.id).first()
            if has_q is None:
                db.delete(stub_doc)

    db.commit()
    db.refresh(held_deck)
    return held_deck
