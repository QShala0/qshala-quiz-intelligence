"""Wave 11b: clear the strict-audit blockers left by Keep Candidate merges, and restore 5 verified P1-8 tags.

  counts   recount every deck whose stored question_count differs from its live rows (sync_document_question_count)
  release  release the hold on rows the owner approved, only when no HIGH anomaly, no script hold code and no
           duplicate status remain (set_format_review, logged in question_edit_history)
  tags     for the approved P1-8 rows, supersede the round-name tag and re-confirm the older real tag the owner
           checked (topic_l1 / subtopic_l2 must match exactly), then sync metadata + topic paths and canonicalize

Dry-run by default (read-only, rolled back). --apply writes after saving a rollback file outside the repo;
--undo FILE --apply puts the saved values back.

Usage (repo root):
  PYTHONPATH=. python backend/scripts/remediate_wave11b.py
  PYTHONPATH=. python backend/scripts/remediate_wave11b.py --apply
  PYTHONPATH=. python backend/scripts/remediate_wave11b.py --undo FILE --apply
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.scripts.remediate_wave9 import _ensure_env  # noqa: E402

ACTOR = "script:remediate_wave11b"
RELEASE = {"2b9f8410": "Back Market",                       # id prefix -> text the question must contain
           "9b3d1505": "engineering conglomerate"}          # L&T: its only hold reason was the round-name tag
TAGS = {                                                    # id prefix -> (topic_l1, subtopic_l2) the owner approved
    "5eead679": ("Entertainment", "Bollywood"),
    "935b36a2": ("Entertainment", "Bollywood"),
    "600ea992": ("Entertainment", "Bollywood"),
    "9b3d1505": ("Economy", "Indian Economy"),
    "50c0540b": ("Culture", "People and Biographies"),
}
RELEASE_DONE = {"2b9f8410"}                                 # released in the first wave11b apply
Q_COLS = ("topic", "subtopic", "topics", "tags", "question_format", "format_payload", "content_hash", "anomalies_json",
          "guard_version", "format_needs_review", "question_text", "answer", "options", "question_images",
          "answer_images", "image_refs")


def _qsnap(q) -> Dict[str, Any]:
    return {c: copy.deepcopy(getattr(q, c, None)) for c in Q_COLS}


def run(db, apply: bool, out_dir: Path, sections=("counts", "release", "tags")) -> Dict[str, Any]:
    from sqlalchemy import text

    from backend.app.models.document import Document
    from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag, QshalaTagChange
    from backend.app.models.question import Question
    from backend.app.models.question_meta import QuestionTopicPath
    from backend.app.services.ingestion.anomaly_rules import SCRIPT_HOLD_CODES, detect_anomalies
    from backend.app.services.ingestion.canonical_gate import (
        canonicalize_question_orm, set_format_review, stale_hold_reason, sync_document_question_count,
    )
    from backend.app.services.question_meta_service import apply_tag_to_meta, meta_to_dict
    from backend.app.services.tagging import topic_paths as tp

    if not apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    emb = lambda qid: db.execute(text("SELECT embedding IS NOT NULL FROM questions WHERE id=:i"), {"i": qid}).scalar()
    high = lambda q: [a.code for a in detect_anomalies(q, has_embedding=emb(q.id)) if a.severity == "HIGH"]
    full = lambda p: db.execute(text("SELECT id FROM questions WHERE left(id, 8) = :p"), {"p": p}).scalar()
    rb: Dict[str, Any] = {"counts": {}, "questions": {}, "tags": {}, "meta": {}, "paths": {}}
    report: Dict[str, Any] = {"counts": [], "release": [], "tags": []}

    with db.no_autoflush:
        # counts
        for d_id, stored, live in ([] if "counts" not in sections else db.execute(text(
                "SELECT d.id, d.question_count, (SELECT count(*) FROM questions q WHERE q.document_id = d.id) "
                "FROM documents d WHERE d.question_count IS DISTINCT FROM "
                "(SELECT count(*) FROM questions q WHERE q.document_id = d.id)")).all()):
            rb["counts"][d_id] = stored
            report["counts"].append({"doc": d_id, "title": db.get(Document, d_id).title, "stored": stored, "live": live})
            if apply:
                sync_document_question_count(db, d_id)

        # release
        for pfx, must in (RELEASE.items() if "release" in sections else []):
            q = db.get(Question, full(pfx))
            if not q.format_needs_review and pfx in RELEASE_DONE:
                continue
            codes = high(q)
            script = [c for c in (q.anomalies_json or []) if c in SCRIPT_HOLD_CODES]
            ok = (q.format_needs_review and must in (q.question_text or "") and not codes and not script
                  and q.duplicate_status in (None, "UNIQUE", "RESOLVED") and stale_hold_reason(q, codes) is None)
            report["release"].append({"id": q.id, "held": bool(q.format_needs_review), "high": codes, "script_codes": script,
                                      "dup": q.duplicate_status, "anomalies_json": q.anomalies_json, "ok": bool(ok)})
            if not ok:
                raise SystemExit(f"{pfx}: not safe to release: {report['release'][-1]}")
            rb["questions"].setdefault(q.id, _qsnap(q))
            if apply:
                set_format_review(q, False, actor=ACTOR, db=db,
                                  reason="wave11b: only MEDIUM DEICTIC_SLIDE_REF left; owner approved release")

        # tags
        for pfx, (l1, l2) in (TAGS.items() if "tags" in sections else []):
            q = db.get(Question, full(pfx))
            ts = db.query(QshalaTag).filter(QshalaTag.question_id == q.id).all()
            live = [t for t in ts if t.status in ("confirmed", "draft")]
            latest = sorted(live, key=lambda t: (t.status == "confirmed", t.created_at or datetime.min, t.id))[-1]
            older = [t for t in ts if t.id != latest.id and (t.topic_l1, t.subtopic_l2) == (l1, l2)]
            if not older:
                raise SystemExit(f"{pfx}: no older tag {l1} / {l2}")
            target = sorted(older, key=lambda t: (t.created_at or datetime.min, t.id))[-1]
            entry = {"id": q.id, "answer": q.answer, "from": f"{latest.topic_l1} / {latest.subtopic_l2}",
                     "to": f"{l1} / {l2}", "to_tag": target.id, "to_status_before": target.status,
                     "trusted_before_held": bool(q.format_needs_review)}
            report["tags"].append(entry)
            rb["questions"].setdefault(q.id, _qsnap(q))
            rb["tags"].update({t.id: t.status for t in ts})
            meta = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == q.id).first()
            rb["meta"][q.id] = meta_to_dict(meta) if meta is not None else None
            rb["paths"][q.id] = [{"l1": p.l1, "l2": p.l2, "keywords": list(p.keywords or []), "source": p.source}
                                 for p in db.query(QuestionTopicPath).filter(QuestionTopicPath.question_id == q.id)]
            if not apply:
                continue
            for t in live:
                if t.id != target.id:
                    t.status = "superseded"
            target.status = "confirmed"
            target.verification_notes = "restored older real tag (wave11b, owner approved)"
            db.add(QshalaTagChange(question_id=q.id, from_tag_id=latest.id, to_tag_id=target.id, change_type="PROMOTE",
                                   actor=ACTOR, reason="wave11b: round-name subtopic replaced by the older real tag"))
            db.flush()
            apply_tag_to_meta(db, q.id, target)
            tp.replace_paths(db, q.id, [{"l1": l1, "l2": l2, "keywords": list(target.keywords_l3 or [])}],
                             source="HUMAN", actor=ACTOR, record_history=True, question=q)
            canonicalize_question_orm(q, has_embedding=emb(q.id), preserve_human_release=True)
            entry["topic_after"], entry["subtopic_after"] = q.topic, q.subtopic

    if apply:
        stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
        p = out_dir / f"wave11b_rollback_{stamp}.json"
        p.write_text(json.dumps(rb, indent=1, default=str), encoding="utf-8")      # before the commit
        report["rollback_file"] = str(p)
        db.commit()
    else:
        db.rollback()
    return report


def undo(db, path: Path, apply: bool) -> Dict[str, int]:
    from sqlalchemy import text

    from backend.app.models.document import Document
    from backend.app.models.qshala_tag import QshalaTag
    from backend.app.models.question import Question
    from backend.app.services.tagging import topic_paths as tp

    if not apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    rb = json.loads(path.read_text(encoding="utf-8"))
    for d_id, n in rb["counts"].items():
        doc = db.get(Document, d_id)
        if doc is not None:
            doc.question_count = n
    for t_id, st in rb["tags"].items():
        t = db.get(QshalaTag, t_id)
        if t is not None:
            t.status = st
    for qid, cols in rb["questions"].items():
        q = db.get(Question, qid)
        if q is None:
            continue
        for c, v in cols.items():
            setattr(q, c, v)
        if qid in rb["paths"] and rb["paths"][qid]:
            src = rb["paths"][qid][0].get("source") or "LLM"
            tp.replace_paths(db, qid, rb["paths"][qid], source=src, actor=ACTOR + ":undo", record_history=True)
    db.commit() if apply else db.rollback()
    return {"counts": len(rb["counts"]), "questions": len(rb["questions"]), "tags": len(rb["tags"])}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default=None)
    ap.add_argument("--sections", default="counts,release,tags")
    ap.add_argument("--out-dir", default=str(Path.home() / "qshala_wave9"))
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
        res = undo(db, Path(args.undo), args.apply) if args.undo else run(db, args.apply, out_dir, tuple(s.strip() for s in args.sections.split(",")))
    finally:
        db.close()
    print(json.dumps(res, indent=1, default=str, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
