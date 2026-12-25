"""Wave 10b: apply the owner-approved P1-4 merges and P1-6 collateral trash from a plan file.

The plan (built from the wave 10 dry-run and reviewed by the owner) lists:
  pairs            [{canonical_id, merged_id, kind}]  kind: clean | confirmed | fragment
  trash_decks      [{document_id, deck, questions}]   whole collateral decks -> trash.snapshot(kind="deck") + delete
  trash_questions  [question ids]                     single junk rows -> trash.snapshot_questions() + delete

Every row is checked again before any write (it still exists, a merged id is never a canonical id, answers still match for
clean/confirmed pairs, a trashed row is not trusted and still carries a collateral code, a trashed deck holds exactly the
planned questions and none is trusted). A row that fails a check is skipped and reported, never forced.

Merges follow the app's resolve-duplicate MERGE (keep EXISTING): the canonical row keeps its id, text, tags and media;
the merged row's deck becomes a Repeated entry (CONFIRMED) on the canonical row, its provenance_decks are folded in, and
every reference to it (duplicate_of_id, retrieval_sources, question_repeats, question_edit_history) is repointed to the
canonical id. A 'fragment' pair (a leftover piece of a question the same deck already stores in full) adds no repeat and no
occurrence. No Gemini, embedding or R2 call is made (picture files are left in R2).

Dry-run by default: only checks and reports. ``--apply`` first copies every merged/trashed row into trash holding tables
(30-day restore) and writes a rollback JSON (canonical rows before, every repointed reference, retrieval links that the
delete would null) outside the repo. ``--undo FILE --apply`` restores from that JSON.

  PYTHONPATH=. python backend/scripts/remediate_wave10b.py --plan ~/qshala_wave9/wave10b_plan.json
  PYTHONPATH=. python backend/scripts/remediate_wave10b.py --plan ~/qshala_wave9/wave10b_plan.json --apply
  PYTHONPATH=. python backend/scripts/remediate_wave10b.py --undo ~/qshala_wave9/wave10b_rollback_X.json --apply
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.scripts.remediate_wave9 import _ensure_env, _high  # noqa: E402
from backend.scripts.remediate_wave10 import answers_match  # noqa: E402

ACTOR = "script:remediate_wave10b"
TRASH_CODES = {"COLLATERAL_SLIDE", "PDF_GARBLED_OR_NON_QUESTION", "ANSWER_IS_QUESTION"}
CANON_COLS = ("occurrence_count", "provenance_decks", "duplicate_status", "duplicate_of_id", "duplicate_similarity")


def _prov(rows: List[Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for p in rows:
        p = p if isinstance(p, dict) else {"document_id": str(p), "slide_id": None}
        if p.get("document_id") and not any(x.get("document_id") == p["document_id"] for x in out):
            out.append({"document_id": p["document_id"], "slide_id": p.get("slide_id")})
    return out


def check_plan(db: Any, plan: Dict[str, Any]) -> Dict[str, Any]:
    """Re-check every planned row against the live data. Returns the subset that is still safe, plus skips."""
    from sqlalchemy.orm import defer

    import backend.app.services.ingestion.anomaly_rules  # noqa: F401  (import order)
    from backend.app.models.question import Question
    from backend.app.services.review_queue import trusted_question_clause

    trusted = {r[0] for r in db.query(Question.id).filter(trusted_question_clause()).all()}
    ids = ({p["canonical_id"] for p in plan["pairs"]} | {p["merged_id"] for p in plan["pairs"]}
           | set(plan["trash_questions"]))
    by_id = {q.id: q for q in db.query(Question).options(defer(Question.embedding)).filter(Question.id.in_(ids)).all()}
    skips: List[Dict[str, Any]] = []
    canon_ids = {p["canonical_id"] for p in plan["pairs"]}
    trash_ids = set(plan["trash_questions"])
    deck_q: Dict[str, List[Any]] = {}
    for d in plan["trash_decks"]:
        deck_q[d["document_id"]] = db.query(Question).options(defer(Question.embedding)).filter(
            Question.document_id == d["document_id"]).all()
    deck_qids = {q.id for qs in deck_q.values() for q in qs}

    pairs, merged_seen = [], set()
    for p in plan["pairs"]:
        c, m = by_id.get(p["canonical_id"]), by_id.get(p["merged_id"])
        why = None
        if c is None or m is None:
            why = "row no longer exists"
        elif m.id in canon_ids:
            why = "merged id is a canonical id in another pair"
        elif m.id in merged_seen:
            why = "merged id appears twice"
        elif {c.id, m.id} & (trash_ids | deck_qids):
            why = "row is also planned for trash"
        elif p["kind"] != "fragment" and not answers_match(c.answer, m.answer):
            why = "answers no longer match"
        elif p["kind"] == "fragment" and c.document_id != m.document_id and not answers_match(c.answer, m.answer):
            why = "fragment twin in another deck with a different answer"
        if why:
            skips.append({"section": "merge", "canonical_id": p["canonical_id"], "merged_id": p["merged_id"], "why": why})
            continue
        merged_seen.add(m.id)
        pairs.append({**p, "same_deck": c.document_id == m.document_id, "canonical_trusted": c.id in trusted,
                      "merged_trusted": m.id in trusted, "answer": (c.answer or "")[:50]})

    tq = []
    for qid in plan["trash_questions"]:
        q = by_id.get(qid)
        codes = set(_high(q)) if q is not None else set()
        why = ("row no longer exists" if q is None else "trusted" if qid in trusted
               else "no collateral code now" if not codes & TRASH_CODES else None)
        if why:
            skips.append({"section": "trash_questions", "id": qid, "why": why})
            continue
        tq.append({"id": qid, "codes": sorted(codes), "document_id": q.document_id,
                   "question": (q.question_text or "")[:80], "answer": (q.answer or "")[:40]})

    decks = []
    for d in plan["trash_decks"]:
        qs = deck_q[d["document_id"]]
        why = ("question count changed" if len(qs) != d["questions"]
               else "holds a trusted question" if any(q.id in trusted for q in qs)
               else "a question is in a merge pair" if {q.id for q in qs} & ids - trash_ids else None)
        if why:
            skips.append({"section": "trash_decks", "document_id": d["document_id"], "deck": d["deck"], "why": why})
            continue
        decks.append({**d, "question_ids": [q.id for q in qs]})
    # rows outside the plan whose duplicate_of_id points at a row that will be deleted
    gone = {t["id"] for t in tq} | {i for d in decks for i in d["question_ids"]}
    dangling = [{"id": q.id, "points_at": q.duplicate_of_id, "status": q.duplicate_status}
                for q in db.query(Question).options(defer(Question.embedding)).filter(Question.duplicate_of_id.in_(gone)).all()
                if q.id not in gone] if gone else []
    return {"pairs": pairs, "trash_questions": tq, "trash_decks": decks, "skips": skips,
            "trusted_before": len(trusted), "dup_links_into_trash": dangling}


def apply_plan(db: Any, checked: Dict[str, Any], out_dir: Path) -> Dict[str, Any]:
    from sqlalchemy import text

    from backend.app.models.document import Document
    from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag, QshalaTagChange
    from backend.app.models.question import Question
    from backend.app.models.question_meta import QuestionEditHistory, QuestionRepeat, QuestionTopicPath
    from backend.app.models.quiz import RetrievalSource
    from backend.app.services import trash
    from backend.app.services.ingestion.canonical_gate import sync_document_question_count
    from backend.app.services.question_meta_service import add_repeat, log_edit, meta_to_dict, remove_repeats_for_document
    from backend.app.services.review_queue import trusted_question_clause

    stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    rb: Dict[str, Any] = {"stamp": stamp, "snapshots": [], "canonical_before": {}, "repoints": [], "retrieval_nulled": [],
                         "added_repeats": []}
    merged_ids = [p["merged_id"] for p in checked["pairs"]]
    trash_q = [t["id"] for t in checked["trash_questions"]]
    deck_qids = [i for d in checked["trash_decks"] for i in d["question_ids"]]

    # 1. Recoverable copies first, in the same transaction as the deletes.
    if merged_ids:
        rb["snapshots"].append(trash.snapshot_questions(db, f"wave10b merged duplicates ({len(merged_ids)})", merged_ids))
    if trash_q:
        rb["snapshots"].append(trash.snapshot_questions(db, f"wave10b collateral rows ({len(trash_q)})", trash_q))
    for d in checked["trash_decks"]:
        rb["snapshots"].append(trash.snapshot(db, "deck", f"wave10b collateral deck: {d['deck']}"[:200], d["document_id"]))
    # Links the deletes would null (retrieval_sources.historical_question_id is ON DELETE SET NULL).
    gone = trash_q + deck_qids
    if gone:
        rb["retrieval_nulled"] = [{"id": r[0], "historical_question_id": r[1]} for r in db.execute(text(
            "SELECT id, historical_question_id FROM retrieval_sources WHERE historical_question_id = ANY(:i)"),
            {"i": gone}).all()]

    def repoint(model: Any, col: str, old: str, new: Any, extra=None) -> int:
        qy = db.query(model).filter(getattr(model, col) == old)
        if extra is not None:
            qy = qy.filter(extra)
        rows = qy.all()
        for r in rows:
            rb["repoints"].append({"table": model.__tablename__, "id": r.id, "col": col, "old": old, "new": new})
            setattr(r, col, new)
        return len(rows)

    # 2. Merges.
    merged_report = []
    for p in checked["pairs"]:
        c = db.query(Question).filter(Question.id == p["canonical_id"]).one()
        m = db.query(Question).filter(Question.id == p["merged_id"]).one()
        if c.id not in rb["canonical_before"]:
            rb["canonical_before"][c.id] = {k: getattr(c, k) for k in CANON_COLS}
        m_meta = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == m.id).first()
        n = {"repeats": 0, "dup_chains": 0, "retrieval": 0, "history": 0}
        # the merged row's own Repeated entries move to the canonical row unless the canonical row already has them
        for rep in db.query(QuestionRepeat).filter(QuestionRepeat.question_id == m.id).all():
            clash = rep.document_id == c.document_id or db.query(QuestionRepeat).filter(
                QuestionRepeat.question_id == c.id, QuestionRepeat.document_id == rep.document_id,
                QuestionRepeat.question_number == rep.question_number).first() is not None
            if clash:
                db.delete(rep)  # kept in the trash snapshot of the merged row
            else:
                rb["repoints"].append({"table": "question_repeats", "id": rep.id, "col": "question_id", "old": m.id, "new": c.id})
                rep.question_id = c.id
                n["repeats"] += 1
        db.flush()
        added = 0
        if p["kind"] != "fragment":
            if m.document_id == c.document_id:
                added = 1
            else:
                rep = add_repeat(db, c, m.document_id, meta_to_dict(m_meta), m.source_slide_range,
                                 match_type="CONFIRMED", actor=ACTOR)
                if rep is not None:
                    rb["added_repeats"].append(rep.id)
                    added = 1
        c.occurrence_count = (c.occurrence_count or 1) + added + n["repeats"]
        c.provenance_decks = _prov(list(c.provenance_decks or []) + list(m.provenance_decks or [])
                                   + ([{"document_id": m.document_id, "slide_id": m.slide_id}]
                                      if p["kind"] != "fragment" else []))
        if c.duplicate_of_id == m.id:
            c.duplicate_status, c.duplicate_of_id, c.duplicate_similarity = "RESOLVED", None, None
        n["dup_chains"] = repoint(Question, "duplicate_of_id", m.id, c.id, Question.id != c.id)
        n["retrieval"] = repoint(RetrievalSource, "historical_question_id", m.id, c.id)
        n["history"] = repoint(QuestionEditHistory, "question_id", m.id, c.id)
        log_edit(db, c.id, "merged", None, f"{m.id} ({p['kind']})", kind="SYSTEM", actor=ACTOR)
        for model in (QshalaQuestionMetadata, QuestionTopicPath, QshalaTag, QshalaTagChange):
            db.query(model).filter(model.question_id == m.id).delete(synchronize_session=False)
        m_doc = m.document_id
        db.delete(m)
        db.flush()
        sync_document_question_count(db, m_doc)
        sync_document_question_count(db, c.document_id)
        merged_report.append({**p, **n, "occurrence_after": c.occurrence_count})

    # 3. Single collateral rows (as DELETE /questions/{id}, without the R2 picture cleanup).
    for qid in trash_q:
        q = db.query(Question).filter(Question.id == qid).one()
        repoint(Question, "duplicate_of_id", qid, q.duplicate_of_id)
        for model in (QshalaQuestionMetadata, QuestionTopicPath, QuestionEditHistory, QshalaTag, QshalaTagChange,
                      QuestionRepeat):
            db.query(model).filter(model.question_id == qid).delete(synchronize_session=False)
        doc_id = q.document_id
        db.delete(q)
        db.flush()
        sync_document_question_count(db, doc_id)

    # 4. Whole collateral decks (as DELETE /documents/{id}, without touching storage).
    for d in checked["trash_decks"]:
        for qid in d["question_ids"]:
            repoint(Question, "duplicate_of_id", qid, None, ~Question.id.in_(d["question_ids"]))
        remove_repeats_for_document(db, d["document_id"])
        doc = db.query(Document).filter(Document.id == d["document_id"]).one()
        db.delete(doc)
        db.flush()

    rp = out_dir / f"wave10b_rollback_{stamp}.json"
    rp.write_text(json.dumps(rb, default=str, ensure_ascii=False, indent=1), encoding="utf-8")
    db.commit()
    return {"rollback_file": str(rp), "snapshots": rb["snapshots"], "merged": merged_report,
            "repoints": dict(Counter(r["table"] for r in rb["repoints"])), "retrieval_nulled": len(rb["retrieval_nulled"]),
            "trusted_after": db.query(Question.id).filter(trusted_question_clause()).count()}


def undo(db: Any, path: Path, apply: bool) -> Dict[str, Any]:
    """Restore the trash snapshots, then put canonical columns and every repointed reference back."""
    from sqlalchemy import text

    from backend.app.models.question import Question
    from backend.app.services import trash

    rb = json.loads(path.read_text(encoding="utf-8"))
    if not apply:
        return {"snapshots": rb["snapshots"], "canonical": len(rb["canonical_before"]), "repoints": len(rb["repoints"])}
    restored = {sid: trash.restore(db, sid) for sid in rb["snapshots"]}
    db.flush()
    for r in reversed(rb["repoints"]):
        db.execute(text(f"UPDATE {r['table']} SET {r['col']} = :o WHERE id = :i"), {"o": r["old"], "i": r["id"]})
    for rid in rb.get("added_repeats", []):  # Repeated entries this script added on canonical rows
        db.execute(text("DELETE FROM question_repeats WHERE id = :i"), {"i": rid})
    for cid, cols in rb["canonical_before"].items():
        q = db.query(Question).filter(Question.id == cid).first()
        if q is not None:
            for k, v in cols.items():
                setattr(q, k, v)
    for r in rb["retrieval_nulled"]:
        db.execute(text("UPDATE retrieval_sources SET historical_question_id = :q WHERE id = :i"),
                   {"q": r["historical_question_id"], "i": r["id"]})
    db.commit()
    return {"restored": restored}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", default=None)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default=None)
    ap.add_argument("--out-dir", default=str(Path.home() / "qshala_wave9"))
    args = ap.parse_args()
    out_dir = Path(args.out_dir).expanduser()
    if REPO_ROOT in out_dir.resolve().parents or out_dir.resolve() == REPO_ROOT:
        raise SystemExit("--out-dir must be outside the repo")
    out_dir.mkdir(parents=True, exist_ok=True)

    _ensure_env()
    from sqlalchemy import text

    from backend.app.database import SessionLocal

    db = SessionLocal()
    try:
        if db.get_bind().dialect.name != "postgresql":
            raise SystemExit("refusing to run: not connected to Postgres")
        if args.undo:
            print(json.dumps(undo(db, Path(args.undo).expanduser(), args.apply), default=str, indent=1))
            return 0
        if not args.plan:
            raise SystemExit("--plan is required")
        plan = json.loads(Path(args.plan).expanduser().read_text(encoding="utf-8"))
        if not args.apply:
            db.execute(text("SET TRANSACTION READ ONLY"))
        db.autoflush = False
        checked = check_plan(db, plan)
        report: Dict[str, Any] = {
            "apply": args.apply, "trusted_before": checked["trusted_before"],
            "pairs": dict(Counter(p["kind"] for p in checked["pairs"])),
            "pairs_same_deck": sum(p["same_deck"] for p in checked["pairs"]),
            "merged_rows_trusted": sum(p["merged_trusted"] for p in checked["pairs"]),
            "trash_questions": len(checked["trash_questions"]),
            "trash_decks": len(checked["trash_decks"]),
            "trash_deck_questions": sum(len(d["question_ids"]) for d in checked["trash_decks"]),
            "skips": checked["skips"],
            "dup_links_into_trash": checked["dup_links_into_trash"],
        }
        if args.apply:
            report["result"] = apply_plan(db, checked, out_dir)
        else:
            db.rollback()
    finally:
        db.close()
    stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    rp = out_dir / f"wave10b_{'apply' if args.apply else 'dryrun'}_{stamp}.json"
    rp.write_text(json.dumps({**report, "checked": checked}, default=str, ensure_ascii=False, indent=1), encoding="utf-8")
    brief = {k: v for k, v in report.items() if k != "result"}
    if "result" in report:
        brief["result"] = {k: v for k, v in report["result"].items() if k != "merged"}
    print(json.dumps(brief, default=str, ensure_ascii=False, indent=1))
    print(f"full report: {rp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
