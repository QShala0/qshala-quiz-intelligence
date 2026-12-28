"""Which questions are trusted, and which wait in Possible Duplicates or Needs Review.

One definition shared by the bank screens and the prompt quiz builder, so a question a person has to look at never shows
up in the normal bank list and is never put in a generated quiz.
"""
from typing import Optional
from sqlalchemy import and_, case, func, not_, or_, select

from backend.app.models.question import Question

# AI-assigned subtopics/themes matching these (case-insensitive, smart quotes normalized) are never trusted without human confirmation.
_UNTRUSTED_SUBTOPICS = (
    "uncategorized", "none", "unknown", "potpourri", "buzzer", "rapid fire",
    "kahoot", "kahoot/rapid fire", "kahoot / rapid fire",
    "list it", "list-it", "list 'em down", "list em down",
    "connect", "connects", "connect 4", "image reveal", "stepped clue", "stepped-clue",
    "three clue", "3 clue", "arrange order", "arrange the order", "ticker tangle",
    "portfolio builder", "audience questions", "tie breakers", "buffer questions",
    "prelims", "finals", "reserve", "visual clue", "audio", "audio clue", "video clue",
    "mcq", "multiple choice", "standard qa", "direct qa",
    "hotspot", "hotspot round", "hot spot",
)


def _clean_tag_expr(col):
    lowered = func.lower(func.trim(func.coalesce(col, "")))
    return func.replace(func.replace(lowered, "\u2018", "'"), "\u2019", "'")


def well_tagged_ids():
    """Sub-query of question ids whose latest active topic tag is trustworthy: a person confirmed it, or the AI gave a real
    subject topic (never a round/format label like 'Potpourri') and was sure (fit good, confidence >= 0.65).
    Superseded tags are excluded so historical tags never override a current weak or untrusted tag."""
    from backend.app.models.qshala_tag import QshalaTag

    rank = func.row_number().over(
        partition_by=QshalaTag.question_id,
        order_by=(
            case((QshalaTag.status == "confirmed", 1), else_=0).desc(),
            QshalaTag.created_at.desc(),
            QshalaTag.id.desc(),
        ),
    ).label("rn")
    latest_sub = (
        select(QshalaTag.id.label("tid"), rank)
        .filter(QshalaTag.status.in_(("confirmed", "draft")))
        .subquery()
    )

    notes = func.coalesce(QshalaTag.verification_notes, "")
    sub_low = _clean_tag_expr(QshalaTag.subtopic_l2)
    top_low = _clean_tag_expr(QshalaTag.topic_l1)
    return (
        select(QshalaTag.question_id)
        .join(latest_sub, QshalaTag.id == latest_sub.c.tid)
        .filter(latest_sub.c.rn == 1)
        .filter(
            or_(
                and_(
                    QshalaTag.status == "confirmed",
                    or_(QshalaTag.source == "HUMAN", QshalaTag.verified_by.isnot(None)),
                ),
                and_(
                    sub_low != "",
                    not_(sub_low.in_(_UNTRUSTED_SUBTOPICS)),
                    not_(top_low.in_(_UNTRUSTED_SUBTOPICS)),
                    or_(
                        QshalaTag.status == "confirmed",
                        and_(
                            QshalaTag.fit == "good",
                            QshalaTag.confidence >= 0.65,
                            ~notes.like("%mismatch%"),
                            ~notes.like("%failed%"),
                        ),
                    ),
                ),
            )
        )
        .scalar_subquery()
    )


def not_possible_duplicate_clause():
    return or_(
        Question.duplicate_status.is_(None),
        ~Question.duplicate_status.in_(("POSSIBLE_DUPLICATE", "CONFIRMED_DUPLICATE")),
    )


def format_or_content_review_clause():
    """True when a question has broken/unverified content or format (held by ingest/remediation guard or blank text/answer)."""
    return or_(
        Question.format_needs_review.is_(True),
        func.length(func.trim(func.coalesce(Question.answer, ""))) == 0,
        func.length(func.trim(func.coalesce(Question.question_text, ""))) == 0,
    )


def tag_review_clause():
    """True when a question lacks a trustworthy topic tag (without counting format holds)."""
    return ~Question.id.in_(well_tagged_ids())


def needs_review_clause(kind: Optional[str] = None):
    """Queue filter for Needs Review: 'format' (content/format problems), 'tag' (tag-only issues), or all.
    Excludes POSSIBLE_DUPLICATE / CONFIRMED_DUPLICATE so duplicate and review buckets stay mutually exclusive."""
    norm = (kind or "").strip().lower()
    if norm == "format":
        return and_(not_possible_duplicate_clause(), format_or_content_review_clause())
    if norm == "tag":
        return and_(not_possible_duplicate_clause(), tag_review_clause(), not_(format_or_content_review_clause()))
    return and_(not_possible_duplicate_clause(), or_(tag_review_clause(), format_or_content_review_clause()))


def trusted_question_clause():
    """True only for a question that is in neither review list: not held for format/content, not a possible
    duplicate, and tagged with a real, trustworthy subject topic. Slot filtering (LIVE vs RESERVE/EXAMPLE) is
    applied by the caller so opt-in views such as include_example can inspect trusted EXAMPLE questions."""
    return and_(
        not_(format_or_content_review_clause()),
        not_possible_duplicate_clause(),
        Question.id.in_(well_tagged_ids()),
    )
