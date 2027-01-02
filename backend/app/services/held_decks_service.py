"""Business logic for quarantined held decks: R2 pinning, pipeline re-run diffs,
selective candidate salvage, and soft delete."""
from __future__ import annotations

import asyncio
import copy
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from backend.app.models.document import Document
from backend.app.models.held_deck import OPEN_HELD_DECK_STATUSES, HeldDeck, HeldDeckCandidate
from backend.app.models.question import Question, generate_uuid
from backend.app.models.question_meta import QuestionEditHistory
from backend.app.services.deduplication.deduplicator import Deduplicator
from backend.app.services.ingestion.canonical_gate import (
    GUARD_VERSION,
    canonicalize_question_record,
    sync_document_question_count,
)
from backend.app.services.storage.r2_storage import CloudflareR2Service, get_r2_service

logger = logging.getLogger(__name__)

SUPPORTED_DECK_EXTS = {".pptx", ".ppt", ".pdf"}
# Admit answers a click, so its AI steps are bounded; questions they miss go to Needs Review and can be re-tagged there.
ADMIT_EMBED_TIMEOUT_S = 30.0
ADMIT_TAG_TIMEOUT_S = 75.0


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


def _read_deck(file_path: Path, deck_id: str, filename: str) -> Tuple[List[Dict[str, Any]], Any, int]:
    """Parser -> pre-parser -> classifier -> extractor -> gate, as at upload but without writing to the database.
    Returns (questions, gate evaluation, slide count)."""
    from backend.app.services.ingestion.anomaly_rules import apply_deck_guard
    from backend.app.services.ingestion.deck_gate import evaluate_deck_gate, redact_secret_slides
    from backend.app.services.ingestion.deck_metadata import annotate_questions, parse_deck_filename
    from backend.app.services.ingestion.pdf_parser import PDFParser
    from backend.app.services.ingestion.pptx_parser import PPTXParser
    from backend.app.services.ingestion.pre_parser import run_pre_parser
    from backend.app.services.ingestion.question_extractor import QuestionExtractor
    from backend.app.services.ingestion.slide_classifier import SlideClassifier

    ext = os.path.splitext(filename)[1].lower()
    if ext not in SUPPORTED_DECK_EXTS:
        raise HTTPException(status_code=422, detail=f"Unsupported quarantined deck extension: {ext or '(none)'}")
    try:
        if ext == ".pdf":
            raw_slides = PDFParser(str(file_path), deck_id).parse()
        else:
            raw_slides = PPTXParser(str(file_path), deck_id, write_to_disk=False).parse()
    except Exception as exc:
        logger.warning("re-run could not open held deck %s: %s", deck_id, type(exc).__name__)
        raise HTTPException(status_code=422, detail="This file still can't be opened, so there is nothing to re-run.") from None

    pre = run_pre_parser(file_path=str(file_path), file_ext=ext, filename=filename, pdf_slides=raw_slides)
    redact_secret_slides(raw_slides, pre.secret_slides)      # a re-run sends its rows to the browser

    deck_types = SlideClassifier().classify_deck(raw_slides)
    for slide, stype in zip(raw_slides, deck_types):
        slide["slide_type"] = stype

    title = os.path.splitext(os.path.basename(filename))[0] or filename
    extractor = QuestionExtractor()
    extracted = extractor.extract_from_slides(raw_slides, doc_title=title, doc_year=None)
    deck_check = getattr(extractor, "deck_check", None)
    annotate_questions(extracted, raw_slides, parse_deck_filename(filename, title))
    evaluation = pre.to_gate_evaluation() if not pre.passed else evaluate_deck_gate(
        filename=filename, slides=raw_slides, extracted_questions=extracted, deck_check=deck_check)

    for q in extracted:
        canonicalize_question_record(
            q,
            topic=q.get("primary_topic") or "General Knowledge",
            subtopic="Physics" if q.get("subtopic") is None else q.get("subtopic"),
            has_embedding=True,
        )
    apply_deck_guard(extracted)
    return extracted, evaluation, len(raw_slides)


def _extract_candidates_from_file(file_path: Path, deck_id: str, filename: str) -> List[Dict[str, Any]]:
    return _read_deck(file_path, deck_id, filename)[0]


def _assert_not_shadow(held_deck: HeldDeck, action: str) -> None:
    if (held_deck.status or "").strip() == "shadow":
        raise HTTPException(
            status_code=409,
            detail=f"Cannot {action} a shadow held-deck observation (status='shadow').",
        )


def _assert_open(held_deck: HeldDeck, action: str) -> None:
    _assert_not_shadow(held_deck, action)
    if held_deck.status not in OPEN_HELD_DECK_STATUSES:
        raise HTTPException(status_code=409, detail=f"Cannot {action} this deck: it was already resolved ({held_deck.status}).")


def _required_reason(reason: str, what: str) -> str:
    clean = (reason or "").strip()
    if not clean:
        raise HTTPException(status_code=422, detail=f"A reason is required to {what} a deck")
    return clean


def _notify_stats_changed() -> None:
    try:
        from backend.app.routers.stats import invalidate_stats_cache
        invalidate_stats_cache()
    except Exception:
        pass


def _save_rerun(db: Session, held_deck: HeldDeck, fresh_rows: List[Dict[str, Any]], evaluation: Any,
                slide_count: int, counts: Dict[str, int]) -> None:
    """Keep what the re-run read, so Salvage and Admit import today's reading and not the one that got the deck held.
    Rows that match keep their id. The status never changes here: a person still decides."""
    from backend.app.services.ingestion.deck_gate import candidate_values

    has_secret = any(code == "SECRET_IN_DECK" for code, _ in evaluation.reasons)
    # Nothing found now but something before is a worse reading: keep the old rows. A deck with a secret never stores any.
    if has_secret or fresh_rows or not held_deck.candidates:
        by_id = {c.id: c for c in held_deck.candidates}
        keep: set = set()
        for position, row in enumerate([] if has_secret else fresh_rows):
            values = candidate_values(row, position)
            existing = by_id.get(row.get("_candidate_id"))
            if existing is None:
                held_deck.candidates.append(HeldDeckCandidate(**values))
                continue
            keep.add(existing.id)
            for column, value in values.items():
                setattr(existing, column, value)
        for cid, cand in by_id.items():
            if cid not in keep:
                held_deck.candidates.remove(cand)
        held_deck.candidate_count = len(held_deck.candidates)
    if evaluation.triggered:
        held_deck.reason_code = evaluation.reason_code[:64]
        held_deck.reason_text = evaluation.reason_text
    held_deck.slide_count = slide_count
    held_deck.parser_version = GUARD_VERSION
    held_deck.last_rerun = {"at": _utcnow().isoformat(), "parser_version": GUARD_VERSION,
                            "passes_gate": not evaluation.triggered, **counts}
    db.commit()


def rerun_held_deck(
    db: Session,
    held_deck: HeldDeck,
    *,
    r2: Optional[CloudflareR2Service] = None,
) -> Dict[str, Any]:
    """Read the pinned source again with today's code, compare it with the held candidates, and save the new reading.
    On a deck that is already resolved it only compares."""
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

        fresh_rows, evaluation, slide_count = _read_deck(dest, held_deck.id, held_deck.filename)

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
    newly_found = 0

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

        match["_candidate_id"] = cand.id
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
        else:
            newly_found += 1
            items.append({
                "bucket": "newly_found",
                "candidate_id": None,
                "slide_range": fq.get("source_slide_range"),
                "question_text": fq.get("question_text") or "",
                "answer_text": ans,
                "old_fault_codes": [],
                "new_fault_codes": [],
                "salvageable": True,
            })

    counts = {"now_clean": now_clean, "still_failing": still_failing, "newly_held": newly_held,
              "newly_found": newly_found, "changed_unmatched": changed_unmatched}
    if held_deck.status in OPEN_HELD_DECK_STATUSES:
        _save_rerun(db, held_deck, fresh_rows, evaluation, slide_count, counts)

    return {
        "held_deck_id": held_deck.id,
        "status": held_deck.status,
        "parser_version": GUARD_VERSION,
        **counts,
        "passes_gate": not evaluation.triggered,
        "reason_code": held_deck.reason_code,
        "reason_text": held_deck.reason_text,
        "candidate_count": held_deck.candidate_count,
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


def _question_from_candidate(cand: HeldDeckCandidate, doc: Document, *, needs_review: bool = True) -> Question:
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

    return Question(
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
        format_needs_review=needs_review,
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
    if held_deck.status == "resolved_admitted":
        raise HTTPException(status_code=409, detail="This deck was already admitted; its questions are in the bank.")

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
        q_obj = _question_from_candidate(cand, doc)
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

    _notify_stats_changed()

    return {
        "held_deck_id": held_deck.id,
        "document_id": doc.id,
        "status": held_deck.status,
        "salvaged_count": len(created_ids),
        "question_ids": created_ids,
        "document_question_count": doc_count,
        "held_candidate_count": held_deck.candidate_count,
    }


def _embed(rows: List[Dict[str, Any]]) -> Tuple[List[Any], Optional[str]]:
    """Search vectors for the admitted questions, made like at upload. Without them the questions are still saved."""
    none = [None] * len(rows)
    try:
        from backend.app.services.ai.factory import get_embedding_provider
        from backend.app.services.ingestion.pipeline import embedding_model_label, embedding_text
        provider = get_embedding_provider()
        if not rows or type(provider).__name__ == "LocalEmbeddingProvider":
            return none, None                 # local vectors live in another space: never mix them into the bank
        vectors = asyncio.run(asyncio.wait_for(
            provider.get_embeddings([embedding_text(r) for r in rows]), ADMIT_EMBED_TIMEOUT_S))
        return (list(vectors), embedding_model_label(provider)) if len(vectors) == len(rows) else (none, None)
    except Exception as exc:
        logger.warning("admit: questions saved without a search vector: %s", type(exc).__name__)
        return none, None


def _tag_admitted(db: Session, doc_id: str, questions: List[Question]) -> None:
    """AI topics for the admitted questions, as at upload. A question without a reliable topic stays in Needs Review."""
    from backend.app.services.question_meta_service import apply_latest_tags_to_meta
    from backend.app.services.tagging.qshala_batch import park_untagged_for_review, tag_questions_batched
    from backend.app.services.tagging.qshala_tagger import QshalaTagger

    model = "unknown"
    try:
        tagger = QshalaTagger()
        model = tagger.model
        stats = asyncio.run(asyncio.wait_for(
            tag_questions_batched(db, questions, provider=tagger.provider, model=model, actor="deck_admit"),
            ADMIT_TAG_TIMEOUT_S))
        if stats.get("calls"):
            from backend.app.services.ai.usage_cost import save_usage
            save_usage(db, doc_id, "tagging", model, {
                "calls": stats["calls"], "in": stats["tokens_in"], "out": stats["tokens_out"],
                "think": stats.get("tokens_think", 0), "cached": stats.get("tokens_cached", 0)})
        apply_latest_tags_to_meta(db, [q.id for q in questions])
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning("admit: tagging failed, questions wait in Needs Review: %s", type(exc).__name__)
        try:
            park_untagged_for_review(db, questions, model=model, reason="tagging failed when the deck was admitted")
            db.commit()
        except Exception:
            db.rollback()


def _approved_payload(payload: Any) -> Any:
    """A person checked the question, so the format reader's own "look at this" mark no longer applies."""
    if isinstance(payload, dict) and isinstance(payload.get("extraction"), dict):
        return {**payload, "extraction": {**payload["extraction"], "needs_review": False}}
    return payload


def admit_held_deck(db: Session, held_deck: HeldDeck, reason: str, actor_user: Any) -> Dict[str, Any]:
    """Import every candidate as a normal upload would, without `format_needs_review`: a person checked the deck.

    Questions are saved and the hold resolved in one transaction; AI topics come after, so a failed AI call cannot lose
    the import. Exact repeats of bank questions are linked to them instead of being added twice.
    """
    from backend.app.models.sharepoint import SharePointFile
    from backend.app.services.ingestion.pipeline import exact_duplicate_indices
    from backend.app.services.question_meta_service import add_new_question_metadata, upsert_deck_metadata
    from backend.app.services.review_queue import needs_review_clause
    from backend.app.services.tagging.qshala_rules import classify_taxonomy

    _assert_open(held_deck, "admit")
    clean_reason = _required_reason(reason, "admit")
    cands = [c for c in held_deck.candidates if not c.salvaged_question_id and (c.question_text or "").strip()]
    if not cands:
        raise HTTPException(status_code=422, detail="There are no questions stored for this deck, so there is nothing to admit.")

    deck_id, actor_label = held_deck.id, _actor_name(actor_user)
    rows = [{**copy.deepcopy(c.payload or {}), "question_text": c.question_text, "answer": c.answer_text or "",
             "primary_topic": None, "topics": []} for c in cands]
    repeats = exact_duplicate_indices(db, rows)      # also applies the normal upload's text clean-up to `rows`
    hashes = [Deduplicator.compute_hash(r["question_text"], r["answer"], media_refs=r.get("question_images") or [],
                                        question_format=r.get("question_format")) for r in rows]
    db.commit()                                # no open transaction while the AI runs (Neon closes idle ones)
    fresh = [i for i in range(len(cands)) if i not in repeats]
    vectors, vector_model = _embed([rows[i] for i in fresh])

    # Claim the deck first: of two clicks at the same moment only one gets past this line.
    claimed = (
        db.query(HeldDeck)
        .filter(HeldDeck.id == deck_id, HeldDeck.status.in_(OPEN_HELD_DECK_STATUSES))
        .update({"status": "resolved_admitted", "resolved_at": _utcnow(), "resolved_by": actor_label,
                 "resolution": clean_reason}, synchronize_session=False)
    )
    if not claimed:
        db.rollback()
        raise HTTPException(status_code=409, detail="Cannot admit this deck: someone else has just resolved it.")
    db.refresh(held_deck)

    doc = _resolve_or_create_salvage_document(db, held_deck, actor_user)
    questions: List[Question] = []
    for i, vector in zip(fresh, vectors):
        cand, row = cands[i], rows[i]
        q_obj = _question_from_candidate(cand, doc, needs_review=False)
        q_obj.question_text, q_obj.answer, q_obj.content_hash = row["question_text"], row["answer"], hashes[i]
        q_obj.question_format, q_obj.options = row["question_format"], row.get("options")
        q_obj.format_payload = _approved_payload(row.get("format_payload"))
        l1, l2, keywords = classify_taxonomy(q_obj.question_text, q_obj.answer, q_obj.subtopic or "", q_obj.question_format)
        q_obj.topic, q_obj.subtopic, q_obj.topics = l1, q_obj.subtopic or l2, [l1]
        q_obj.tags = list(dict.fromkeys((q_obj.tags or []) + keywords))
        if vector:
            q_obj.embedding, q_obj.embedding_model = vector, vector_model
        db.add(q_obj)
        db.flush()
        cand.salvaged_question_id = q_obj.id
        db.add(QuestionEditHistory(question_id=q_obj.id, field="admit", old_value=None, new_value=clean_reason,
                                   kind="ADMIT", actor=actor_label))
        questions.append(q_obj)
    add_new_question_metadata(db, [(q, None) for q in questions], upsert_deck_metadata(db, doc), doc)
    sync_document_question_count(db, doc.id)
    if doc.sharepoint_file_id:
        db.query(SharePointFile).filter(SharePointFile.id == doc.sharepoint_file_id).update(
            {"sync_status": "COMPLETED"}, synchronize_session=False)
    doc_id, ids = doc.id, [q.id for q in questions]
    by_hash = {q.content_hash: q for q in db.query(Question).filter(
        Question.content_hash.in_([hashes[i] for i in repeats])).all()} if repeats else {}
    linked = [(by_hash[hashes[i]], rows[i]) for i in sorted(repeats) if hashes[i] in by_hash]
    for i in repeats:
        if hashes[i] in by_hash:
            cands[i].salvaged_question_id = by_hash[hashes[i]].id
    db.commit()

    # Repeats of another deck's question are noted on that question, as at upload (a copy inside this deck is not).
    linked = [(q, None, row) for q, row in linked if q.document_id != doc_id]
    if linked:
        Deduplicator()._batch_commit_provenance(db, linked, doc_id)
    if questions:
        _tag_admitted(db, doc_id, questions)
    _notify_stats_changed()
    waiting = db.query(Question.id).filter(Question.document_id == doc_id, Question.id.in_(ids), needs_review_clause()).count()
    return {"held_deck_id": deck_id, "document_id": doc_id, "status": "resolved_admitted", "admitted_count": len(ids),
            "already_in_bank": len(repeats), "needs_review_count": waiting, "question_ids": ids}


def defer_held_deck(db: Session, held_deck: HeldDeck, reason: str, actor_user: Any) -> HeldDeck:
    """Park a deck until the parser can read it. Its document stays HELD, so nothing reaches the bank."""
    _assert_open(held_deck, "defer")
    held_deck.resolution = _required_reason(reason, "defer")
    held_deck.status = "deferred"
    held_deck.resolved_at = _utcnow()
    held_deck.resolved_by = _actor_name(actor_user)
    db.commit()
    db.refresh(held_deck)
    return held_deck


def soft_delete_held_deck(
    db: Session,
    held_deck: HeldDeck,
    reason: Optional[str],
    actor_user: Any,
) -> HeldDeck:
    """Soft-delete a held deck: preserve the DB row and pinned R2 source object."""
    _assert_not_shadow(held_deck, "delete")
    if held_deck.status in ("resolved_admitted", "resolved_salvaged"):
        raise HTTPException(status_code=409, detail="This deck's questions are already in the bank, so it can't be discarded.")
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
