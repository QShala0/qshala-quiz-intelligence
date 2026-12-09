"""Which questions are trusted, and which wait in Possible Duplicates or Needs Review.

One definition shared by the bank screens and the prompt quiz builder, so a question a person has to look at never shows
up in the normal bank list and is never put in a generated quiz.
"""
from sqlalchemy import and_, func, not_, or_, select

from backend.app.models.question import Question


def well_tagged_ids():
    """Sub-query of question ids whose topic tag is trustworthy: a person confirmed it, or the AI gave a real topic
    and was sure (fit good, confidence 0.65 or more, no 'mismatch' or 'failed' note)."""
    from backend.app.models.qshala_tag import QshalaTag

    notes = func.coalesce(QshalaTag.verification_notes, "")
    return select(QshalaTag.question_id).filter(
        or_(
            and_(
                QshalaTag.status == "confirmed",
                or_(QshalaTag.source == "HUMAN", QshalaTag.verified_by.isnot(None)),
            ),
            and_(
                QshalaTag.subtopic_l2.isnot(None),
                QshalaTag.subtopic_l2 != "",
                not_(QshalaTag.subtopic_l2.in_(["Uncategorized", "None", "Unknown"])),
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
    ).scalar_subquery()


def not_possible_duplicate_clause():
    return or_(Question.duplicate_status.is_(None), Question.duplicate_status != "POSSIBLE_DUPLICATE")


def trusted_question_clause():
    """True only for a question that is in neither review list: not held by the format check, not a possible
    duplicate, and tagged with a topic that can be trusted."""
    return and_(
        Question.format_needs_review.isnot(True),
        not_possible_duplicate_clause(),
        Question.id.in_(well_tagged_ids()),
    )
