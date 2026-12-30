"""A format write must leave questions.question_format, questions.question_type and
qshala_question_metadata.question_format in step (Wave 12: 33 Phase C MCQs kept showing as STANDARD_QA because the
script wrote only the first; hybrid retrieval filters on the metadata copy)."""
import re
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.qshala_tag import QshalaQuestionMetadata
from backend.app.models.question import Question
from backend.app.services.format_columns import format_columns_out_of_step, sync_format_columns

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _seed(db, fmt="STANDARD_QA", meta=True):
    doc_id, q_id = str(uuid.uuid4()), str(uuid.uuid4())
    db.add(Document(id=doc_id, filename="c.pptx", title="c", year=2022, file_type="pptx",
                    storage_path="x", file_size_bytes=1, processing_status="COMPLETED"))
    db.add(Question(id=q_id, document_id=doc_id, question_text="Which colour? Red Blue Green Yellow", answer="Blue",
                    topic="Science", question_format=fmt, question_type=fmt))
    if meta:
        db.add(QshalaQuestionMetadata(question_id=q_id, question_format=fmt))
    db.commit()
    return doc_id, q_id


def _cleanup(db, doc_id, q_id):
    db.rollback()
    db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == q_id).delete(synchronize_session=False)
    db.query(Question).filter(Question.id == q_id).delete(synchronize_session=False)
    db.query(Document).filter(Document.id == doc_id).delete(synchronize_session=False)
    db.commit()


def _three(db, q_id):
    q = db.get(Question, q_id)
    m = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == q_id).first()
    return q.question_format, q.question_type, (m.question_format if m else None)


def test_writing_only_question_format_is_detected_and_sync_fixes_it():
    db = SessionLocal()
    doc_id, q_id = _seed(db)
    try:
        db.get(Question, q_id).question_format = "MCQ"          # the Phase C bug: one column of three
        db.flush()
        assert format_columns_out_of_step(db, [q_id]) == [q_id]
        changed = sync_format_columns(db, db.get(Question, q_id), log=False)
        assert changed == {"question_type": "STANDARD_QA", "meta.question_format": "STANDARD_QA"}
        db.flush()
        assert _three(db, q_id) == ("MCQ", "MCQ", "MCQ")
        assert format_columns_out_of_step(db, [q_id]) == []
        assert sync_format_columns(db, db.get(Question, q_id), log=False) == {}
    finally:
        _cleanup(db, doc_id, q_id)
        db.close()


def test_no_metadata_row_is_not_created_and_counts_as_in_step():
    db = SessionLocal()
    doc_id, q_id = _seed(db, meta=False)
    try:
        q = db.get(Question, q_id)
        q.question_format = "MCQ"
        sync_format_columns(db, q, log=False)
        db.flush()
        assert _three(db, q_id) == ("MCQ", "MCQ", None)
        assert format_columns_out_of_step(db, [q_id]) == []
    finally:
        _cleanup(db, doc_id, q_id)
        db.close()


def test_replace_script_write_keeps_the_three_columns_in_step():
    """The Gate 8 replace path (remediate_wave12_live.write_row) on a Phase C style MCQ conversion."""
    from backend.scripts.remediate_wave12_live import mcq_payload, write_row

    db = SessionLocal()
    doc_id, q_id = _seed(db)
    try:
        q = db.get(Question, q_id)
        options = ["Red", "Blue", "Green", "Yellow"]
        new = {"question_text": "Which colour?", "answer": "Blue", "question_format": "MCQ",
               "options": [f"{chr(65 + i)}) {o}" for i, o in enumerate(options)],
               "format_payload": mcq_payload(q.format_payload, "Which colour?", options, "B", False)}
        write_row(db, q, new, apply=False, has_embedding=False)
        db.flush()
        fmt, qtype, mfmt = _three(db, q_id)
        assert fmt == "MCQ"
        assert (fmt, qtype, mfmt) == (fmt, fmt, fmt)
        assert format_columns_out_of_step(db, [q_id]) == []
    finally:
        _cleanup(db, doc_id, q_id)
        db.close()


_FORMAT_WRITE = re.compile(r"\.question_format\s*=(?!=)|[\"']question_format[\"']\s*:\s*[\"'A-Za-z_]")


def test_new_remediation_scripts_that_write_a_format_sync_the_copies():
    """Any Wave 12+ remediation script that writes question_format must call sync_format_columns."""
    newer = [p for p in SCRIPTS.glob("remediate_wave*.py")
             if (m := re.match(r"remediate_wave(\d+)", p.stem)) and int(m.group(1)) >= 12]
    assert newer, "expected the wave 12 scripts"
    offenders = [p.name for p in newer
                 if _FORMAT_WRITE.search(p.read_text(encoding="utf-8")) and "sync_format_columns" not in p.read_text(encoding="utf-8")]
    assert offenders == []
