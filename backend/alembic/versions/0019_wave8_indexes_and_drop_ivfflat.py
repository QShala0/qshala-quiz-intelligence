"""Wave 8 index hygiene: drop redundant IVFFlat vector index (keep HNSW) and add missing B-tree FK/filter indexes.

Revision ID: 0019_wave8_indexes_and_drop_ivfflat
Revises: 0018_prompt_history
Create Date: 2026-12-24
"""
from typing import Sequence, Union
from alembic import op
from sqlalchemy import inspect

revision: str = "0019_wave8_indexes_and_drop_ivfflat"
down_revision: Union[str, None] = "0018_prompt_history"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW_INDEXES = [
    ("ix_questions_document_id", "questions", "document_id"),
    ("ix_questions_slide_id", "questions", "slide_id"),
    ("ix_questions_duplicate_of_id", "questions", "duplicate_of_id"),
    ("ix_questions_format_needs_review", "questions", "format_needs_review"),
    ("ix_questions_created_at", "questions", "created_at"),
    ("ix_slides_document_id", "slides", "document_id"),
    ("ix_documents_file_sha256", "documents", "file_sha256"),
    ("ix_documents_sharepoint_file_id", "documents", "sharepoint_file_id"),
    ("ix_retrieval_sources_generated_question_id", "retrieval_sources", "generated_question_id"),
    ("ix_retrieval_sources_historical_question_id", "retrieval_sources", "historical_question_id"),
    ("ix_retrieval_sources_document_id", "retrieval_sources", "document_id"),
    ("ix_retrieval_sources_slide_id", "retrieval_sources", "slide_id"),
]


def upgrade() -> None:
    insp = inspect(op.get_bind())
    tables = set(insp.get_table_names())
    if "questions" in tables:
        q_idx = {ix["name"] for ix in insp.get_indexes("questions")}
        if "ix_questions_embedding_ivfflat" in q_idx:
            op.drop_index("ix_questions_embedding_ivfflat", table_name="questions")

    for name, table, column in NEW_INDEXES:
        if table in tables:
            existing = {ix["name"] for ix in insp.get_indexes(table)}
            if name not in existing:
                op.create_index(name, table, [column])


def downgrade() -> None:
    insp = inspect(op.get_bind())
    tables = set(insp.get_table_names())
    for name, table, _column in NEW_INDEXES:
        if table in tables:
            existing = {ix["name"] for ix in insp.get_indexes(table)}
            if name in existing:
                op.drop_index(name, table_name=table)
