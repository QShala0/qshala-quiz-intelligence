"""Create held_decks and held_deck_candidates tables.

Revision ID: 0020_held_decks_store
Revises: 0019_wave8_indexes_and_drop_ivfflat
Create Date: 2026-12-31
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql

revision: str = "0020_held_decks_store"
down_revision: Union[str, None] = "0019_wave8_indexes_and_drop_ivfflat"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    tables = set(insp.get_table_names())

    payload_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
    fault_codes_type = sa.JSON().with_variant(postgresql.ARRAY(sa.Text()), "postgresql")

    if "held_decks" not in tables:
        op.create_table(
            "held_decks",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("filename", sa.String(255), nullable=False),
            sa.Column("source_sha256", sa.String(64), nullable=False),
            sa.Column("quarantine_r2_key", sa.Text(), nullable=True),
            sa.Column("parser_version", sa.String(64), nullable=False),
            sa.Column("gate_version", sa.String(64), nullable=False),
            sa.Column("reason_code", sa.String(64), nullable=False),
            sa.Column("reason_text", sa.Text(), nullable=False),
            sa.Column("slide_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("candidate_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(32), nullable=False, server_default="held"),
            sa.Column("document_id", sa.String(36), nullable=True),
            sa.Column("held_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("resolved_by", sa.String(255), nullable=True),
            sa.Column("resolution", sa.Text(), nullable=True),
            sa.CheckConstraint(
                "status IN ('held', 'shadow', 'resolved_rerun', 'resolved_fixed', "
                "'resolved_salvaged', 'resolved_deleted', 'archived')",
                name="ck_held_decks_status",
            ),
        )

    hd_indexes = {ix["name"] for ix in insp.get_indexes("held_decks")} if "held_decks" in set(inspect(bind).get_table_names()) else set()
    for ix_name, cols in (
        ("ix_held_decks_source_sha256", ["source_sha256"]),
        ("ix_held_decks_status", ["status"]),
        ("ix_held_decks_document_id", ["document_id"]),
        ("ix_held_decks_status_held_at", ["status", "held_at"]),
    ):
        if ix_name not in hd_indexes:
            op.create_index(ix_name, "held_decks", cols)

    if "held_deck_candidates" not in tables:
        op.create_table(
            "held_deck_candidates",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column(
                "held_deck_id",
                sa.String(36),
                sa.ForeignKey("held_decks.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("slide_range", sa.String(64), nullable=True),
            sa.Column("question_text", sa.Text(), nullable=False, server_default=""),
            sa.Column("answer_text", sa.Text(), nullable=False, server_default=""),
            sa.Column("payload", payload_type, nullable=True),
            sa.Column("fault_codes", fault_codes_type, nullable=False),
            sa.Column("salvageable", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column(
                "salvaged_question_id",
                sa.String(36),
                sa.ForeignKey("questions.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )

    hdc_indexes = (
        {ix["name"] for ix in insp.get_indexes("held_deck_candidates")}
        if "held_deck_candidates" in set(inspect(bind).get_table_names())
        else set()
    )
    for ix_name, cols in (
        ("ix_held_deck_candidates_held_deck_id", ["held_deck_id"]),
        ("ix_held_deck_candidates_salvaged_question_id", ["salvaged_question_id"]),
    ):
        if ix_name not in hdc_indexes:
            op.create_index(ix_name, "held_deck_candidates", cols)


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())

    if "held_deck_candidates" in tables:
        hdc_indexes = {ix["name"] for ix in inspect(bind).get_indexes("held_deck_candidates")}
        for ix_name in (
            "ix_held_deck_candidates_salvaged_question_id",
            "ix_held_deck_candidates_held_deck_id",
        ):
            if ix_name in hdc_indexes:
                op.drop_index(ix_name, table_name="held_deck_candidates")
        op.drop_table("held_deck_candidates")

    if "held_decks" in tables:
        hd_indexes = {ix["name"] for ix in inspect(bind).get_indexes("held_decks")}
        for ix_name in (
            "ix_held_decks_status_held_at",
            "ix_held_decks_document_id",
            "ix_held_decks_status",
            "ix_held_decks_source_sha256",
        ):
            if ix_name in hd_indexes:
                op.drop_index(ix_name, table_name="held_decks")
        op.drop_table("held_decks")
