"""Wave 12: retag the 17 live questions whose subtopic is the round name "HOTSPOT".

Must land BEFORE the HOTSPOT rule (review_queue._UNTRUSTED_SUBTOPICS) deploys, or these live rows drop out of the
trusted bank. For each row: the current confirmed tag (topic_l1 kept, subtopic_l2 'HOTSPOT') is superseded by a new
confirmed RULE tag with the same payload and the subtopic from rule-based classify_taxonomy (pinned below, owner
reviewed). questions.subtopic and the topic path follow; the change is logged in qshala_tag_changes and
question_edit_history. No Gemini call. The embedding text (L1, topics, question, answer) does not change.

Dry-run by default: READ ONLY transaction; the changes are made on the in-memory objects only (never flushed) to show
every column that would change, then rolled back. --apply: trash.snapshot_questions() first, writes, then checks
inside the transaction that all 17 are still trusted and not held (with the HOTSPOT rule on AND off) before the
commit; any failure rolls everything back. Rollback JSON goes outside the repo. --undo FILE --apply restores.

Usage (repo root):
  PYTHONPATH=. python backend/scripts/remediate_wave12_hotspot.py
  PYTHONPATH=. python backend/scripts/remediate_wave12_hotspot.py --apply
  PYTHONPATH=. python backend/scripts/remediate_wave12_hotspot.py --undo FILE --apply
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

ACTOR = "script:remediate_wave12_hotspot"
HOTSPOT = {"hotspot", "hotspot round", "hot spot"}
TAGS = {   # id prefix -> (topic_l1 it must have now, new subtopic_l2 from classify_taxonomy)
    "e9351541": ("Finance", "Central Banking"),
    "ec900c7f": ("Business", "Advertising"),
    "2bd144b7": ("Economy", "Global Trade"),
    "4e97e8fc": ("Finance", "Banks and Banking"),
    "ae44fc34": ("Business", "Brand Collaborations"),
    "2c4d9704": ("Finance", "IPOs and Listings"),
    "065a1cd8": ("Finance", "Stock Markets"),
    "8ff1fe02": ("Entertainment", "Musicians and Bands"),
    "d1842308": ("Finance", "Stock Markets"),
    "e7d67214": ("Business", "Startups"),
    "b7c6d09e": ("Finance", "Stock Markets"),
    "645b73c9": ("Business", "Business Leaders"),
    "878d6ba6": ("Finance", "Central Banking"),
    "bdc89cb1": ("Business", "Company Origins"),
    "9a80fd25": ("Finance", "Stock Markets"),
    "b7e0534b": ("Finance", "Stock Markets"),
    "1d041a64": ("Finance", "Central Banking"),
}
Q_COLS = ("topic", "subtopic", "topics", "tags", "question_format", "format_payload", "content_hash", "anomalies_json",
          "guard_version", "format_needs_review", "question_text", "answer", "options", "duplicate_status")
TAG_COPY = ("taxonomy_version", "topic_l1", "keywords_l3", "secondary_l2", "entity_type", "city_name", "geo_region",
            "india_international", "relevant_year", "shelf_life", "sensitivity", "fit", "search_summary", "confidence")


def _snap(obj, cols) -> Dict[str, Any]:
    return {c: copy.deepcopy(getattr(obj, c, None)) for c in cols}


def _trusted(db, ids, with_rule: bool) -> set:
    import backend.app.services.review_queue as rq
    from backend.app.models.question import Question
    saved = rq._UNTRUSTED_SUBTOPICS
    base = tuple(x for x in saved if x not in HOTSPOT)
    rq._UNTRUSTED_SUBTOPICS = base + tuple(HOTSPOT) if with_rule else base
    try:
        return {r[0] for r in db.query(Question.id).filter(rq.trusted_question_clause(), Question.id.in_(ids))}
    finally:
        rq._UNTRUSTED_SUBTOPICS = saved


def run(db, apply: bool, out_dir: Path) -> Dict[str, Any]:
    from sqlalchemy import text

    from backend.app.models.qshala_tag import QshalaTag, QshalaTagChange
    from backend.app.models.question import Question
    from backend.app.models.question_meta import QuestionTopicPath
    from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm
    from backend.app.services.question_meta_service import apply_tag_to_meta, log_edit
    from backend.app.services.tagging import topic_paths as tp

    if not apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    full = {p: db.execute(text("SELECT id FROM questions WHERE left(id, 8) = :p"), {"p": p}).scalar() for p in TAGS}
    missing = [p for p, i in full.items() if i is None]
    if missing:
        raise SystemExit(f"not found: {missing}")
    ids = list(full.values())
    emb = {r[0]: r[1] for r in db.execute(text("SELECT id, embedding IS NOT NULL FROM questions WHERE id = ANY(:i)"),
                                           {"i": ids})}
    before_trusted = _trusted(db, ids, with_rule=False)
    before_trusted_rule = _trusted(db, ids, with_rule=True)
    rb: Dict[str, Any] = {"questions": {}, "tag_status": {}, "new_tags": [], "paths": {}}
    report: Dict[str, Any] = {"mode": "apply" if apply else "dry-run", "rows": [],
                              "trusted_before": len(before_trusted), "trusted_before_if_rule_shipped": len(before_trusted_rule)}
    plan = []
    with db.no_autoflush:
        for pfx, (l1, l2) in TAGS.items():
            q = db.get(Question, full[pfx])
            ts = db.query(QshalaTag).filter(QshalaTag.question_id == q.id).all()
            live = [t for t in ts if t.status in ("confirmed", "draft")]
            latest = sorted(live, key=lambda t: (t.status == "confirmed", t.created_at or datetime.min, t.id))[-1]
            human = latest.source == "HUMAN" or latest.verified_by is not None
            ok = ((latest.subtopic_l2 or "").strip().lower() in HOTSPOT and latest.topic_l1 == l1 and not human
                  and q.id in before_trusted and not q.format_needs_review)
            paths = [{"l1": p.l1, "l2": p.l2, "keywords": list(p.keywords or []), "source": p.source}
                     for p in db.query(QuestionTopicPath).filter(QuestionTopicPath.question_id == q.id)
                     .order_by(QuestionTopicPath.position)]
            if not ok:
                raise SystemExit(f"{pfx}: precondition failed (tag {latest.topic_l1}/{latest.subtopic_l2} "
                                 f"src={latest.source} human={human} trusted={q.id in before_trusted} "
                                 f"held={q.format_needs_review}); nothing written")
            rb["questions"][q.id] = _snap(q, Q_COLS)
            rb["tag_status"].update({t.id: t.status for t in ts})
            rb["paths"][q.id] = paths
            plan.append((q, latest, live, l1, l2, paths))

    if apply:
        from backend.app.services.trash import snapshot_questions
        report["snapshot_id"] = snapshot_questions(db, "wave12 hotspot retag (before)", ids)

    with db.no_autoflush:
        for q, latest, live, l1, l2, paths in plan:
            before = _snap(q, Q_COLS)
            new_paths = [{"l1": p["l1"], "l2": (l2 if (p["l2"] or "").strip().lower() in HOTSPOT else p["l2"]),
                          "keywords": p["keywords"]} for p in paths] or [{"l1": l1, "l2": l2,
                                                                         "keywords": list(latest.keywords_l3 or [])}]
            entry = {"id": q.id, "answer": q.answer, "deck_format": q.question_format,
                     "tag": f"{latest.topic_l1} / {latest.subtopic_l2}  ->  {l1} / {l2}",
                     "old_tag": latest.id, "paths": f"{[(p['l1'], p['l2']) for p in paths]} -> "
                                                    f"{[(p['l1'], p['l2']) for p in new_paths]}"}
            if apply:
                for t in live:
                    t.status = "superseded"
                new = QshalaTag(question_id=q.id, source="RULE", model_version="rule-v1 (wave12 hotspot retag)",
                                subtopic_l2=l2, status="confirmed", **{c: copy.deepcopy(getattr(latest, c)) for c in TAG_COPY},
                                verification_notes="wave12: subtopic 'HOTSPOT' is a round name; L2 from rule-based "
                                                   "classify_taxonomy, L1 and the rest kept (owner approved)")
                db.add(new)
                db.flush()
                rb["new_tags"].append(new.id)
                db.add(QshalaTagChange(question_id=q.id, from_tag_id=latest.id, to_tag_id=new.id, change_type="SUPERSEDE",
                                       actor=ACTOR, reason="wave12: round-name subtopic HOTSPOT replaced"))
                old_sub = q.subtopic
                q.subtopic = l2
                log_edit(db, q.id, "subtopic", old_sub, l2, kind="EDIT", actor=ACTOR)
                db.flush()
                apply_tag_to_meta(db, q.id, new)
                tp.replace_paths(db, q.id, new_paths, source="RULES", actor=ACTOR, record_history=True, question=q)
                entry["new_tag"] = new.id
            else:
                q.subtopic = l2                       # in memory only: shows what canonicalize would also change
            canonicalize_question_orm(q, has_embedding=emb.get(q.id), preserve_human_release=True)
            after = _snap(q, Q_COLS)
            entry["question_columns_changed"] = {c: [before[c], after[c]] for c in Q_COLS if before[c] != after[c]}
            entry["embedding_kept"] = bool(emb.get(q.id))
            report["rows"].append(entry)

    if apply:
        db.flush()
        t_off, t_on = _trusted(db, ids, with_rule=False), _trusted(db, ids, with_rule=True)
        held = db.execute(text("SELECT count(*) FROM questions WHERE id = ANY(:i) AND format_needs_review"),
                          {"i": ids}).scalar()
        lost_emb = db.execute(text("SELECT count(*) FROM questions WHERE id = ANY(:i) AND embedding IS NULL"),
                              {"i": ids}).scalar()
        report.update(trusted_after=len(t_off), trusted_after_with_rule=len(t_on), held_after=held,
                      embedding_lost=lost_emb)
        if len(t_off) != len(ids) or len(t_on) != len(ids) or held or lost_emb:
            db.rollback()
            report["result"] = "ROLLED BACK: verification failed, nothing committed"
            return report
        stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
        p = out_dir / f"wave12_hotspot_rollback_{stamp}.json"
        p.write_text(json.dumps(rb, indent=1, default=str), encoding="utf-8")      # before the commit
        report["rollback_file"] = str(p)
        db.commit()
        report["result"] = "COMMITTED"
        from backend.app.services.prompt_quiz import engine
        engine.invalidate_bank_cache()   # this process only; the Cloud Run instance's in-memory cache is separate
    else:
        db.rollback()
        report["result"] = "dry run: nothing written"
    return report


def undo(db, path: Path, apply: bool) -> Dict[str, int]:
    from sqlalchemy import text

    from backend.app.models.qshala_tag import QshalaTag
    from backend.app.models.question import Question
    from backend.app.services.tagging import topic_paths as tp

    if not apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    rb = json.loads(path.read_text(encoding="utf-8"))
    for t_id in rb["new_tags"]:
        t = db.get(QshalaTag, t_id)
        if t is not None:
            t.status = "superseded"
    for t_id, st in rb["tag_status"].items():
        t = db.get(QshalaTag, t_id)
        if t is not None:
            t.status = st
    for qid, cols in rb["questions"].items():
        q = db.get(Question, qid)
        if q is None:
            continue
        for c, v in cols.items():
            setattr(q, c, v)
        if rb["paths"].get(qid):
            src = rb["paths"][qid][0].get("source") or "LLM"
            tp.replace_paths(db, qid, rb["paths"][qid], source=src, actor=ACTOR + ":undo", record_history=True)
    db.commit() if apply else db.rollback()
    if apply:
        from backend.app.services.prompt_quiz import engine
        engine.invalidate_bank_cache()
    return {"questions": len(rb["questions"]), "tags": len(rb["tag_status"]) + len(rb["new_tags"])}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default=None)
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
        res = undo(db, Path(args.undo), args.apply) if args.undo else run(db, args.apply, out_dir)
    finally:
        db.close()
    print(json.dumps(res, indent=1, default=str, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
