"""Add prompt_history table for per-user prompt history.

Revision ID: 0018_prompt_history
Revises: 0017_quiz_last_modified
Create Date: 2026-12-03
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision: str = "0018_prompt_history"
down_revision: Union[str, None] = "0017_quiz_last_modified"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    insp = inspect(op.get_bind())
    if "prompt_history" not in insp.get_table_names():
        op.create_table(
            "prompt_history",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column(
                "user_id",
                sa.String(36),
                sa.ForeignKey("auth_users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("prompt", sa.Text(), nullable=False),
            sa.Column("is_refinement", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("question_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("engine_used", sa.String(20), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )

    indexes = {ix["name"] for ix in insp.get_indexes("prompt_history")} if "prompt_history" in insp.get_table_names() else set()
    if "ix_prompt_history_user_id" not in indexes:
        op.create_index("ix_prompt_history_user_id", "prompt_history", ["user_id"])
    if "ix_prompt_history_user_created" not in indexes:
        op.create_index("ix_prompt_history_user_created", "prompt_history", ["user_id", "created_at"])


def downgrade() -> None:
    insp = inspect(op.get_bind())
    if "prompt_history" not in insp.get_table_names():
        return
    indexes = {ix["name"] for ix in insp.get_indexes("prompt_history")}
    if "ix_prompt_history_user_created" in indexes:
        op.drop_index("ix_prompt_history_user_created", table_name="prompt_history")
    if "ix_prompt_history_user_id" in indexes:
        op.drop_index("ix_prompt_history_user_id", table_name="prompt_history")
    op.drop_table("prompt_history")
