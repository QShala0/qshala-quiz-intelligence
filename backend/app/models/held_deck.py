"""Held decks & candidates quarantine store.

Keeps held presentation decks and their extracted candidates isolated from `questions`
and `documents` until an administrator resolves, reruns, salvages, or soft-deletes them.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import relationship

from backend.app.database import Base

HELD_DECK_STATUSES = (
    "held",
    "shadow",
    "resolved_rerun",
    "resolved_fixed",
    "resolved_salvaged",
    "resolved_deleted",
    "archived",
    "deferred",
    "resolved_admitted",
)
# Still waiting for a person: in the review queue, or parked until the parser can read the deck.
OPEN_HELD_DECK_STATUSES = ("held", "deferred")
# database.py widens the same constraint on a Postgres table that was created with the older list.
HELD_DECK_STATUS_CHECK = "status IN (" + ", ".join(f"'{s}'" for s in HELD_DECK_STATUSES) + ")"


def _uuid() -> str:
    return str(uuid.uuid4())


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


_JSONB_VARIANT = JSON().with_variant(JSONB(astext_type=Text()), "postgresql")
_TEXT_ARRAY_VARIANT = JSON().with_variant(ARRAY(Text()), "postgresql")


class HeldDeck(Base):
    __tablename__ = "held_decks"
    __table_args__ = (
        CheckConstraint(HELD_DECK_STATUS_CHECK, name="ck_held_decks_status"),
        Index("ix_held_decks_status_held_at", "status", "held_at"),
    )

    id = Column(String(36), primary_key=True, default=_uuid)
    filename = Column(String(255), nullable=False)
    source_sha256 = Column(String(64), nullable=False, index=True)
    quarantine_r2_key = Column(Text, nullable=True)
    parser_version = Column(String(64), nullable=False)
    gate_version = Column(String(64), nullable=False)
    reason_code = Column(String(64), nullable=False)
    reason_text = Column(Text, nullable=False)
    slide_count = Column(Integer, nullable=False, default=0)
    candidate_count = Column(Integer, nullable=False, default=0)
    status = Column(String(32), nullable=False, default="held", index=True)
    document_id = Column(String(36), nullable=True, index=True)
    held_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    resolved_by = Column(String(255), nullable=True)
    # Who decided and why. For a deferred deck: who parked it, when, and what it is waiting for.
    resolution = Column(Text, nullable=True)
    last_rerun = Column(_JSONB_VARIANT, nullable=True)

    candidates = relationship(
        "HeldDeckCandidate",
        back_populates="held_deck",
        cascade="all, delete-orphan",
        order_by="HeldDeckCandidate.position.asc(), HeldDeckCandidate.id.asc()",
    )

    @property
    def reasons(self):
        """Every rule that held the deck, with the numbers behind it (the API sends this to the review card)."""
        from backend.app.services.ingestion.deck_gate import hold_reasons
        return hold_reasons(self.reason_code, self.reason_text)


class HeldDeckCandidate(Base):
    __tablename__ = "held_deck_candidates"

    id = Column(String(36), primary_key=True, default=_uuid)
    held_deck_id = Column(
        String(36),
        ForeignKey("held_decks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    position = Column(Integer, nullable=False, default=0)
    slide_range = Column(String(64), nullable=True)
    question_text = Column(Text, nullable=False, default="")
    answer_text = Column(Text, nullable=False, default="")
    payload = Column(_JSONB_VARIANT, nullable=True)
    fault_codes = Column(_TEXT_ARRAY_VARIANT, nullable=False, default=list)
    salvageable = Column(Boolean, nullable=False, default=True, server_default=true())
    salvaged_question_id = Column(
        String(36),
        ForeignKey("questions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    held_deck = relationship("HeldDeck", back_populates="candidates")
