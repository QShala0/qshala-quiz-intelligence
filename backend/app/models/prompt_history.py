import uuid
from datetime import datetime, timezone
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text
from backend.app.database import Base


def generate_uuid() -> str:
    return str(uuid.uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class PromptHistory(Base):
    """Per-user prompt history entry for the /generate workspace."""

    __tablename__ = "prompt_history"
    __table_args__ = (
        Index("ix_prompt_history_user_id", "user_id"),
        Index("ix_prompt_history_user_created", "user_id", "created_at"),
        {"extend_existing": True},
    )

    id = Column(String(36), primary_key=True, default=generate_uuid)
    user_id = Column(
        String(36),
        ForeignKey("auth_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    prompt = Column(Text, nullable=False)
    is_refinement = Column(Boolean, default=False, nullable=False)
    question_count = Column(Integer, default=0, nullable=False)
    engine_used = Column(String(20), nullable=True)  # 'gemini' | 'local'
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
