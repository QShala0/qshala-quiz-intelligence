"""Wave 12 Gate 5: make the three format columns agree, with questions.question_format as the source of truth.

Wave 9 (and Wave 12 Phase C) changed questions.question_format without updating qshala_question_metadata.question_format
or questions.question_type. The API then showed the stale metadata format (questions router _enrich overrode the
canonical column with it) and hybrid retrieval filters on the metadata format, so a row converted to MCQ still
behaved as STANDARD_QA.

For every row whose metadata format differs from questions.question_format:
  * qshala_question_metadata.question_format := questions.question_format
  * questions.question_type := questions.question_format (only on these rows; elsewhere question_type is a legacy
    fallback with its own vocabulary, e.g. VIDEO_CLUE as a media hint, and is left alone)
Logged in question_edit_history. No Gemini; embeddings and trust are unaffected.

Dry-run by default (READ ONLY, nothing written). --apply: trash.snapshot_questions() first, writes, checks inside the
transaction that no targeted row still drifts and the trusted count is unchanged, then commits. Rollback JSON goes
outside the repo; --undo FILE --apply restores.

Usage (repo root):
  PYTHONPATH=. python backend/scripts/remediate_wave12_format_drift.py [--json-out FILE]
  PYTHONPATH=. python backend/scripts/remediate_wave12_format_drift.py --apply
  PYTHONPATH=. python backend/scripts/remediate_wave12_format_drift.py --undo FILE --apply
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.scripts.remediate_wave9 import _ensure_env  # noqa: E402

ACTOR = "script:remediate_wave12_format_drift"


def _trusted_count(db) -> int:
    from backend.app.models.question import Question
    from backend.app.services.review_queue import trusted_question_clause
    return db.query(Question.id).filter(trusted_question_clause()).count()


def run(db, apply: bool, out_dir: Path, approved: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    import backend.app.services.ingestion.anomaly_rules  # noqa: F401  (import order: avoids a circular import)
    from sqlalchemy import text

    from backend.app.models.question import Question
    from backend.app.services.format_columns import format_columns_out_of_step, sync_format_columns
    from backend.app.services.review_queue import trusted_question_clause

    if not apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    rows = db.execute(text(
        "SELECT q.id, q.question_format, q.question_type, m.question_format, q.format_needs_review "
        "FROM questions q JOIN qshala_question_metadata m ON m.question_id = q.id "
        "WHERE m.question_format IS NOT NULL AND q.question_format IS NOT NULL "
        "AND m.question_format <> q.question_format")).fetchall()
    skipped = []
    if approved is not None:
        # Only the rows approved from an earlier dry run, and only if their three values are still what was approved.
        keep = []
        for r in rows:
            a = approved.get(r[0])
            if a is None:
                skipped.append({"id": r[0], "why": "not in the approved set"})
            elif (a["canonical"], a["meta_before"], a["question_type_before"]) != (r[1], r[3], r[2]):
                skipped.append({"id": r[0], "why": "changed since the approved dry run"})
            else:
                keep.append(r)
        rows = keep
    ids = [r[0] for r in rows]
    trusted = {r[0] for r in db.query(Question.id).filter(trusted_question_clause(), Question.id.in_(ids))} if ids else set()
    edits = db.execute(text("SELECT DISTINCT question_id FROM question_edit_history WHERE actor = 'script:remediate_wave12_live' "
                            "AND field = 'question_format'")).fetchall()
    phase_c = {r[0] for r in edits}
    report: Dict[str, Any] = {"mode": "apply" if apply else "dry-run", "rows": [],
                              "by_pair": {}, "live": 0, "held": 0, "from_phase_c": 0,
                              "skipped_not_approved": sum(x["why"] == "not in the approved set" for x in skipped),
                              "skipped_changed": [x["id"] for x in skipped if x["why"] != "not in the approved set"]}
    pairs: Counter = Counter()
    for qid, fmt, qtype, mfmt, held in rows:
        pairs[f"{mfmt} (shown) -> {fmt} (canonical)"] += 1
        report["rows"].append({"id": qid, "canonical": fmt, "meta_before": mfmt, "question_type_before": qtype,
                               "question_type_after": fmt, "live": qid in trusted, "held": bool(held),
                               "phase_c": qid in phase_c})
    report["by_pair"] = dict(pairs.most_common())
    report["live"] = sum(r["live"] for r in report["rows"])
    report["held"] = sum(r["held"] for r in report["rows"])
    report["from_phase_c"] = sum(r["phase_c"] for r in report["rows"])
    report["targets"] = len(rows)
    if not apply or not rows:
        db.rollback()
        report["result"] = "dry run: nothing written" if not apply else "nothing to apply"
        return report

    from backend.app.services.trash import snapshot_questions
    before_trusted = _trusted_count(db)
    report["snapshot_id"] = snapshot_questions(db, "wave12 format drift sync (before)", ids)
    rb = {"meta": {}, "question_type": {}}
    for qid, fmt, qtype, mfmt, _held in rows:
        rb["meta"][qid] = mfmt
        rb["question_type"][qid] = qtype
        sync_format_columns(db, db.get(Question, qid), actor=ACTOR, log=True)
    db.flush()
    left = len(format_columns_out_of_step(db, ids))
    after_trusted = _trusted_count(db)
    report.update(still_drifting=left, trusted_before=before_trusted, trusted_after=after_trusted)
    if left or after_trusted != before_trusted:
        db.rollback()
        report["result"] = "ROLLED BACK: verification failed, nothing committed"
        return report
    stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    p = out_dir / f"wave12_format_drift_rollback_{stamp}.json"
    p.write_text(json.dumps(rb, indent=1), encoding="utf-8")       # before the commit
    report["rollback_file"] = str(p)
    db.commit()
    report["result"] = "COMMITTED"
    from backend.app.services.prompt_quiz import engine
    engine.invalidate_bank_cache()           # this process only; the Cloud Run instance refreshes on its own TTL
    return report


def undo(db, path: Path, apply: bool) -> Dict[str, int]:
    from sqlalchemy import text

    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    from backend.app.models.question import Question
    if not apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    rb = json.loads(path.read_text(encoding="utf-8"))
    for qid, v in rb["meta"].items():
        m = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == qid).first()
        if m is not None:
            m.question_format = v
    for qid, v in rb["question_type"].items():
        q = db.get(Question, qid)
        if q is not None:
            q.question_type = v
    db.commit() if apply else db.rollback()
    return {"meta": len(rb["meta"]), "question_type": len(rb["question_type"])}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default=None)
    ap.add_argument("--out-dir", default=str(Path.home() / "qshala_wave9"))
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--approved", default=None,
                    help="dry-run JSON whose rows are the only ones to touch (each must still have the approved values)")
    args = ap.parse_args()
    out_dir = Path(args.out_dir).expanduser()
    if REPO_ROOT in out_dir.resolve().parents or out_dir.resolve() == REPO_ROOT:
        raise SystemExit("--out-dir must be outside the repo")
    out_dir.mkdir(parents=True, exist_ok=True)
    _ensure_env()
    from backend.app.database import SessionLocal
    db = SessionLocal()
    try:
        if db.get_bind().dialect.name != "postgresql":
            raise SystemExit("refusing to run: not connected to Postgres")
        approved = None
        if args.approved:
            approved = {r["id"]: r for r in json.loads(Path(args.approved).read_text(encoding="utf-8"))["rows"]}
        res = undo(db, Path(args.undo), args.apply) if args.undo else run(db, args.apply, out_dir, approved)
    finally:
        db.close()
    out = json.dumps(res, indent=1, default=str, ensure_ascii=False)
    if args.json_out:
        Path(args.json_out).write_text(out, encoding="utf-8")
        print(json.dumps({k: v for k, v in res.items() if k != "rows"}, indent=1, default=str))
    else:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
