"""API endpoints for quarantined held decks and combined Needs Review counts."""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from backend.app.database import get_db
from backend.app.models.auth import AuthUser
from backend.app.models.held_deck import HELD_DECK_STATUSES, OPEN_HELD_DECK_STATUSES, HeldDeck
from backend.app.models.question import Question
from backend.app.schemas.held_deck import (
    HeldDeckAdmitResponse,
    HeldDeckDeleteResponse,
    HeldDeckDetailResponse,
    HeldDeckListItem,
    HeldDeckReasonRequest,
    HeldDeckRerunResponse,
    HeldDeckSalvageRequest,
    HeldDeckSalvageResponse,
    NeedsReviewCountsResponse,
)
from backend.app.services.auth.dependencies import get_current_user, require_admin
from backend.app.services.held_decks_service import (
    admit_held_deck,
    defer_held_deck,
    rerun_held_deck,
    salvage_held_candidates,
    soft_delete_held_deck,
)
from backend.app.services.review_queue import needs_review_clause
from backend.app.services.storage.r2_storage import get_r2_service

router = APIRouter(prefix="/held-decks", tags=["Held Decks"])


def _get_deck_or_404(db: Session, deck_id: str, *, with_candidates: bool = False) -> HeldDeck:
    q = db.query(HeldDeck)
    if with_candidates:
        q = q.options(joinedload(HeldDeck.candidates))
    deck = q.filter(HeldDeck.id == deck_id).first()
    if not deck:
        raise HTTPException(status_code=404, detail="Held deck not found")
    return deck


@router.get("/counts", response_model=NeedsReviewCountsResponse)
def get_review_counts(
    _user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Single-round-trip count summary for Needs Review Questions & Held Decks."""
    questions_count = (
        db.query(func.count(func.distinct(Question.id)))
        .filter(needs_review_clause("all"))
        .scalar()
        or 0
    )
    by_status = dict(
        db.query(HeldDeck.status, func.count(HeldDeck.id))
        .filter(HeldDeck.status.in_(OPEN_HELD_DECK_STATUSES))
        .group_by(HeldDeck.status)
        .all()
    )
    return NeedsReviewCountsResponse(
        questions_count=int(questions_count),
        held_decks_count=int(by_status.get("held", 0)),
        deferred_decks_count=int(by_status.get("deferred", 0)),
    )


@router.get("", response_model=List[HeldDeckListItem])
def list_held_decks(
    status: str = Query("held", description="Status filter (defaults to 'held'; pass 'shadow' explicitly for shadow runs)"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List held decks newest first, filtered by status (defaulting to `'held'`)."""
    clean_status = (status or "held").strip()
    if clean_status not in HELD_DECK_STATUSES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid held deck status '{clean_status}'",
        )
    return (
        db.query(HeldDeck)
        .filter(HeldDeck.status == clean_status)
        .order_by(HeldDeck.held_at.desc(), HeldDeck.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )


@router.get("/{deck_id}", response_model=HeldDeckDetailResponse)
def get_held_deck_detail(
    deck_id: str,
    _user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return held deck metadata and ordered candidate questions."""
    return _get_deck_or_404(db, deck_id, with_candidates=True)


@router.get("/{deck_id}/source")
def download_held_deck_source(
    deck_id: str,
    _user: AuthUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Stream the pinned original source deck from R2 `quarantine/`."""
    deck = _get_deck_or_404(db, deck_id)
    if not deck.quarantine_r2_key:
        raise HTTPException(status_code=404, detail="No quarantined source file pinned for this deck")
    r2 = get_r2_service()
    if not r2.is_configured:
        raise HTTPException(status_code=503, detail="R2 object storage is not configured")
    try:
        raw_bytes = r2.download(deck.quarantine_r2_key)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"Quarantined source unavailable: {exc}")
    safe_filename = deck.filename.replace('"', "")
    return Response(
        content=raw_bytes,
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={"Content-Disposition": f'attachment; filename="{safe_filename}"'},
    )


@router.post("/{deck_id}/rerun", response_model=HeldDeckRerunResponse)
def rerun_held_deck_endpoint(
    deck_id: str,
    _admin: AuthUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Read the pinned source again with today's code, save what it finds on the hold, and return a diff. Never releases."""
    deck = _get_deck_or_404(db, deck_id, with_candidates=True)
    return rerun_held_deck(db, deck)


@router.post("/{deck_id}/salvage", response_model=HeldDeckSalvageResponse)
def salvage_held_deck_endpoint(
    deck_id: str,
    body: HeldDeckSalvageRequest,
    admin: AuthUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Salvage selected candidates into `questions` (`format_needs_review=True`)."""
    deck = _get_deck_or_404(db, deck_id, with_candidates=True)
    return salvage_held_candidates(db, deck, body.candidate_ids, body.reason, admin)


@router.post("/{deck_id}/admit", response_model=HeldDeckAdmitResponse)
def admit_held_deck_endpoint(
    deck_id: str,
    body: HeldDeckReasonRequest,
    admin: AuthUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """A person checked the deck and the gate was wrong: import every candidate without `format_needs_review`."""
    return admit_held_deck(db, _get_deck_or_404(db, deck_id, with_candidates=True), body.reason, admin)


@router.post("/{deck_id}/defer", response_model=HeldDeckListItem)
def defer_held_deck_endpoint(
    deck_id: str,
    body: HeldDeckReasonRequest,
    admin: AuthUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Park a deck the parser cannot read yet: out of the review queue, kept for a later re-run."""
    return defer_held_deck(db, _get_deck_or_404(db, deck_id), body.reason, admin)


@router.delete("/{deck_id}", response_model=HeldDeckDeleteResponse)
def delete_held_deck_endpoint(
    deck_id: str,
    reason: Optional[str] = Query(None, max_length=1000),
    admin: AuthUser = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Soft-delete a held deck: sets `status='resolved_deleted'` while keeping rows and pinned R2 file."""
    deck = _get_deck_or_404(db, deck_id)
    updated = soft_delete_held_deck(db, deck, reason, admin)
    return HeldDeckDeleteResponse(
        id=updated.id,
        status=updated.status,
        quarantine_r2_key=updated.quarantine_r2_key,
        resolved_at=updated.resolved_at,
        resolved_by=updated.resolved_by,
        resolution=updated.resolution,
    )
