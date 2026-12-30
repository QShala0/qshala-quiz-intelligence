"""One question's format lives in three columns; a script that changes it must change all three.

* ``questions.question_format``: the canonical format (the source of truth).
* ``questions.question_type``: a legacy copy that older readers fall back to.
* ``qshala_question_metadata.question_format``: a copy that hybrid retrieval filters on (smart search, quiz builder).

Wave 9 and Wave 12 Phase C wrote only the first, so 33 converted MCQs kept showing as STANDARD_QA in search.
``sync_format_columns`` copies the canonical format into the other two; call it after the last write to
``question_format`` (and after ``canonicalize_question_orm``, which may change it again).
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional


def sync_format_columns(db, q, *, actor: Optional[str] = None, log: bool = True) -> Dict[str, Any]:
    """Make ``question_type`` and the metadata copy equal ``q.question_format``. Returns the old values of what changed
    (``{"question_type": old, "meta.question_format": old}``), empty when already in step. A question without a
    metadata row gets none created. Logged in question_edit_history when ``log``."""
    from backend.app.models.qshala_tag import QshalaQuestionMetadata

    fmt = q.question_format
    changed: Dict[str, Any] = {}
    if not fmt:
        return changed
    if q.question_type != fmt:
        changed["question_type"] = q.question_type
        if log:
            from backend.app.services.question_meta_service import log_edit
            log_edit(db, q.id, "question_type", q.question_type, fmt, kind="EDIT", actor=actor)
        q.question_type = fmt
    with db.no_autoflush:
        m = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == q.id).first()
    if m is not None and m.question_format != fmt:
        changed["meta.question_format"] = m.question_format
        if log:
            from backend.app.services.question_meta_service import log_edit
            log_edit(db, q.id, "meta.question_format", m.question_format, fmt, kind="EDIT", actor=actor)
        m.question_format = fmt
    return changed


def format_columns_out_of_step(db, ids: Iterable[str]) -> List[str]:
    """Ids among ``ids`` whose three format columns disagree. A question with no metadata row counts as in step; one
    whose metadata row has an empty format does not (``sync_format_columns`` fills it)."""
    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    from backend.app.models.question import Question

    ids = list(ids)
    if not ids:
        return []
    rows = (db.query(Question.id, Question.question_format, Question.question_type,
                     QshalaQuestionMetadata.question_id, QshalaQuestionMetadata.question_format)
            .outerjoin(QshalaQuestionMetadata, QshalaQuestionMetadata.question_id == Question.id)
            .filter(Question.id.in_(ids)).all())
    return [qid for qid, fmt, qtype, has_meta, mfmt in rows
            if fmt and (qtype != fmt or (has_meta is not None and mfmt != fmt))]
