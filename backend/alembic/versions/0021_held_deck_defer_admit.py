"""Held decks: 'deferred' and 'resolved_admitted' statuses, and the last re-run result.

The app applies the same change on boot (database.py); this revision is the history.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0021_held_deck_defer_admit"
down_revision = "0020_held_decks_store"
branch_labels = None
depends_on = None

OLD = ("held", "shadow", "resolved_rerun", "resolved_fixed", "resolved_salvaged", "resolved_deleted", "archived")
NEW = OLD + ("deferred", "resolved_admitted")


def _check(statuses) -> str:
    return "status IN (" + ", ".join(f"'{s}'" for s in statuses) + ")"


def _has_last_rerun() -> bool:
    return "last_rerun" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("held_decks")}


def upgrade() -> None:
    has_column = _has_last_rerun()
    with op.batch_alter_table("held_decks") as batch:
        batch.drop_constraint("ck_held_decks_status", type_="check")
        batch.create_check_constraint("ck_held_decks_status", _check(NEW))
        if not has_column:
            batch.add_column(sa.Column(
                "last_rerun", sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"), nullable=True))


def downgrade() -> None:
    op.execute("UPDATE held_decks SET status = 'held' WHERE status = 'deferred'")
    op.execute("UPDATE held_decks SET status = 'resolved_salvaged' WHERE status = 'resolved_admitted'")
    with op.batch_alter_table("held_decks") as batch:
        batch.drop_constraint("ck_held_decks_status", type_="check")
        batch.create_check_constraint("ck_held_decks_status", _check(OLD))
        batch.drop_column("last_rerun")
