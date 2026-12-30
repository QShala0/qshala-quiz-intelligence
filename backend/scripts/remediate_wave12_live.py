"""Wave 12 Phase C: clean live (trusted) rows found by scan_live_corruption.py.

  mcq     MCQs stored as STANDARD_QA with the options merged into the text: question_format MCQ, a canonical MCQ
          format_payload (with extraction), options, the clean stem as question_text. Values come from a plan file
          built outside the repo from the source decks (--plan). Groups: MCQ_FILL, MCQ_VOCAB (the answer also changes:
          the live answer is the word being defined), MCQ_UNMARKED (no "(Correct)" in the deck; the answer slide
          matches one option; owner confirms these separately).
  letter  strip a leading MCQ letter from the answer ("B. 1930" -> "1930").
  nav     strip merged navigation text from the start of the question ("JUMP TO PRELIM AV ...").

Only rows that are trusted and not held now, and whose current text/answer is exactly what the plan saw, are
touched. Rows in an LVC-quarantined deck are flagged, never skipped. No Gemini call: embeddings are kept; rows whose
embedding text changes are counted (re-embed later with backfill_embeddings.py if wanted).

Dry-run by default: READ ONLY transaction; changes made on in-memory objects only (never flushed), every changed
column reported, then rolled back. --apply: trash.snapshot_questions() first, writes, then checks inside the
transaction that every row is still trusted, not held and keeps its embedding before the commit; any failure rolls
everything back. Rollback JSON goes outside the repo; --undo FILE --apply restores.

Usage (repo root):
  PYTHONPATH=. python backend/scripts/remediate_wave12_live.py --plan PLAN.json [--sections mcq,letter,nav] [--groups ...]
  PYTHONPATH=. python backend/scripts/remediate_wave12_live.py --plan PLAN.json --apply
  PYTHONPATH=. python backend/scripts/remediate_wave12_live.py --undo FILE --apply
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.scripts.remediate_wave9 import _ensure_env  # noqa: E402

ACTOR = "script:remediate_wave12_live"
LETTER = {   # id prefix -> answer it must have now
    "7bcba547": "A. Joint Accounts",
    "70fa4bc0": "A. Independent Monetary Policy (Setting Interest Rates)",
    "d5d06747": "B. Muhurat Trading",
    "8739a9dd": "B. 1930",
}
# Not letters, left alone (owner review 29 Dec): "C. Rajagopalachari" (cb6647bc) and "B. Pattabhi Sitaramayya" (b77dcbc1)
# are written-round answers where the letter is the person's initial (Chakravarti, Bhogaraju).
NAV = {     # id prefix -> the start the question must have now
    "61cdfe58": "JUMP TO PRELIM AV POTPOURRI AV POTPOURRI AV ",
    "1e6dfde1": "PRELIM AV ",
}
_LETTER_RE = re.compile(r"^\s*[A-F]\s*[.)]\s+")
_NAV_RE = re.compile(r"^\W*(?:jump\s+to|prelim\s+av|potpourri\s+av|back\s+to\s+(?:menu|home)|next\s+round)\b\W*", re.I)
Q_COLS = ("question_text", "answer", "options", "question_format", "question_type", "format_payload", "format_data",
          "topic", "subtopic", "topics", "tags", "content_hash", "anomalies_json", "guard_version", "format_needs_review",
          "duplicate_status")
EMBED_INPUTS = ("question_text", "answer", "topic", "topics")


def strip_letter(ans: str) -> str:
    return _LETTER_RE.sub("", ans or "", count=1).strip()


def strip_nav(qt: str) -> str:
    out = qt or ""
    while True:
        new = _NAV_RE.sub("", out, count=1)
        if new == out:
            return out.strip()
        out = new


def mcq_payload(old: Dict[str, Any], stem: str, options: List[str], correct: str, letters_printed: bool) -> Dict[str, Any]:
    old = old or {}
    return {"type": "MCQ", "prompt": stem, "options": [{"letter": chr(65 + i), "text": o} for i, o in enumerate(options)],
            "correct_letter": correct, "letters_inferred": not letters_printed, "star": bool(old.get("star", False)),
            "round_name": old.get("round_name"), "round_number": old.get("round_number"), "team": old.get("team"),
            "extraction": {"confidence": 0.9, "needs_review": False, "route": "accept", "source": "wave12_remediation",
                           "reasons": ["wave12: options split out of the merged question text (owner approved)"]}}


def _snap(q) -> Dict[str, Any]:
    return {c: copy.deepcopy(getattr(q, c, None)) for c in Q_COLS}


def _meta_format(db, qid: str):
    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    with db.no_autoflush:
        m = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == qid).first()
    return (True, m.question_format) if m is not None else (False, None)


def write_row(db, q, new: Dict[str, Any], *, apply: bool, has_embedding: bool) -> Dict[str, Any]:
    """Apply one row's planned values, re-run the canonical gate, then bring question_type and the metadata format in
    step with questions.question_format (Phase C wrote only the first; hybrid retrieval filters on the metadata copy).
    Returns what sync_format_columns changed."""
    from backend.app.services.format_columns import sync_format_columns
    from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm
    from backend.app.services.question_meta_service import log_edit

    for c, val in new.items():
        if apply and c in ("question_text", "answer", "question_format", "options"):
            log_edit(db, q.id, c, getattr(q, c), val, kind="EDIT", actor=ACTOR)
        setattr(q, c, val)
    if apply:
        db.flush()
    canonicalize_question_orm(q, has_embedding=has_embedding, preserve_human_release=True)
    return sync_format_columns(db, q, actor=ACTOR, log=apply)


def _trusted(db, ids) -> set:
    from backend.app.models.question import Question
    from backend.app.services.review_queue import trusted_question_clause
    return {r[0] for r in db.query(Question.id).filter(trusted_question_clause(), Question.id.in_(ids))}


def run(db, apply: bool, out_dir: Path, plan: Dict[str, Any], sections, groups, lvc: set) -> Dict[str, Any]:
    from sqlalchemy import text

    from backend.app.models.question import Question

    if not apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    work: List[Dict[str, Any]] = []
    if "mcq" in sections:
        for qid, v in plan.items():
            if v["group"] in groups:
                work.append(dict(id=qid, cls=v["group"], v=v))
    for sec, table in (("letter", LETTER), ("nav", NAV)):
        if sec in sections:
            for pfx, must in table.items():
                qid = db.execute(text("SELECT id FROM questions WHERE left(id, 8) = :p"), {"p": pfx}).scalar()
                if qid is None:
                    raise SystemExit(f"{pfx}: not found")
                work.append(dict(id=qid, cls="LETTER_STRIP" if sec == "letter" else "NAV_STRIP", must=must))
    ids = [w["id"] for w in work]
    trusted = _trusted(db, ids)
    emb = {r[0]: r[1] for r in db.execute(text("SELECT id, embedding IS NOT NULL FROM questions WHERE id = ANY(:i)"),
                                           {"i": ids})}
    rb: Dict[str, Any] = {"questions": {}}
    report: Dict[str, Any] = {"mode": "apply" if apply else "dry-run", "rows": [], "refused": []}

    def refuse(w, why):
        report["refused"].append({"id": w["id"], "class": w["cls"], "why": why})

    todo = []
    with db.no_autoflush:
        for w in work:
            q = db.get(Question, w["id"])
            if q is None:
                refuse(w, "not found")
                continue
            if w["id"] not in trusted or q.format_needs_review:
                refuse(w, f"not live now (trusted={w['id'] in trusted}, held={q.format_needs_review})")
                continue
            if w["cls"].startswith("MCQ"):
                v = w["v"]
                if (q.question_text or "") != v["expect_qt"] or (q.answer or "") != v["expect_ans"] or q.question_format == "MCQ":
                    refuse(w, "question text / answer / format changed since the plan was built")
                    continue
            elif w["cls"] == "LETTER_STRIP" and (q.answer or "") != w["must"]:
                refuse(w, f"answer is now {q.answer!r}")
                continue
            elif w["cls"] == "NAV_STRIP" and not (q.question_text or "").startswith(w["must"]):
                refuse(w, "question no longer starts with the navigation text")
                continue
            rb["questions"][q.id] = _snap(q)
            has_meta, mfmt = _meta_format(db, q.id)
            if has_meta:
                rb.setdefault("meta_question_format", {})[q.id] = mfmt
            todo.append((w, q))

    if apply and todo:
        from backend.app.services.trash import snapshot_questions
        report["snapshot_id"] = snapshot_questions(db, "wave12 phase C live cleanup (before)", [q.id for _, q in todo])

    with db.no_autoflush:
        for w, q in todo:
            before = _snap(q)
            new: Dict[str, Any] = {}
            if w["cls"].startswith("MCQ"):
                v = w["v"]
                new = {"question_text": v["stem"], "answer": v["answer"], "question_format": "MCQ",
                       "options": [f"{chr(65 + i)}) {o}" for i, o in enumerate(v["options"])],
                       "format_payload": mcq_payload(q.format_payload, v["stem"], v["options"], v["correct"],
                                                     v.get("letters_printed", False))}
            elif w["cls"] == "LETTER_STRIP":
                new = {"answer": strip_letter(q.answer)}
            else:
                new = {"question_text": strip_nav(q.question_text)}
            meta_before = _meta_format(db, q.id)[1]
            synced = write_row(db, q, new, apply=apply, has_embedding=bool(emb.get(q.id)))
            after = _snap(q)
            changed = {c: [before[c], after[c]] for c in Q_COLS if before[c] != after[c]}
            if "meta.question_format" in synced:
                changed["meta.question_format"] = [meta_before, q.question_format]
            row = {"id": q.id, "class": w["cls"], "deck": q.document_id, "lvc_quarantined_deck": q.id in lvc,
                   "changed": changed, "embedding_kept": bool(emb.get(q.id)),
                   "embedding_text_changes": any(c in changed for c in EMBED_INPUTS),
                   "held_after": bool(q.format_needs_review)}
            if w["cls"].startswith("MCQ"):
                row["evidence"] = w["v"]["evidence"]
                row["correct"] = w["v"]["correct"]
            report["rows"].append(row)

    by = {}
    for r in report["rows"]:
        b = by.setdefault(r["class"], {"rows": 0, "lvc_flagged": 0, "held_after": 0, "embedding_text_changes": 0})
        b["rows"] += 1
        b["lvc_flagged"] += r["lvc_quarantined_deck"]
        b["held_after"] += r["held_after"]
        b["embedding_text_changes"] += r["embedding_text_changes"]
    report["by_class"] = by
    report["embeddings_lost"] = 0
    report["reembed_recommended"] = sum(r["embedding_text_changes"] for r in report["rows"])

    if apply:
        if not todo:
            db.rollback()
            report["result"] = "nothing to apply"
            return report
        db.flush()
        tids = [q.id for _, q in todo]
        t_after = _trusted(db, tids)
        held = db.execute(text("SELECT count(*) FROM questions WHERE id = ANY(:i) AND format_needs_review"), {"i": tids}).scalar()
        lost = db.execute(text("SELECT count(*) FROM questions WHERE id = ANY(:i) AND embedding IS NULL"), {"i": tids}).scalar()
        from backend.app.services.format_columns import format_columns_out_of_step
        drift = format_columns_out_of_step(db, tids)
        report.update(trusted_after=len(t_after), of=len(tids), held_after=held, embeddings_lost=lost,
                      format_columns_out_of_step=len(drift))
        if len(t_after) != len(tids) or held or lost or drift:
            db.rollback()
            report["result"] = "ROLLED BACK: verification failed, nothing committed"
            return report
        stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
        p = out_dir / f"wave12_live_rollback_{stamp}.json"
        p.write_text(json.dumps(rb, indent=1, default=str), encoding="utf-8")      # before the commit
        report["rollback_file"] = str(p)
        db.commit()
        report["result"] = "COMMITTED"
        from backend.app.services.prompt_quiz import engine
        engine.invalidate_bank_cache()   # this process only; the Cloud Run instance refreshes on its own TTL
    else:
        db.rollback()
        report["result"] = "dry run: nothing written"
    return report


def undo(db, path: Path, apply: bool) -> Dict[str, int]:
    from sqlalchemy import text

    from backend.app.models.question import Question

    if not apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    rb = json.loads(path.read_text(encoding="utf-8"))
    for qid, cols in rb["questions"].items():
        q = db.get(Question, qid)
        if q is not None:
            for c, v in cols.items():
                setattr(q, c, v)
    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    for qid, v in rb.get("meta_question_format", {}).items():     # absent in Phase C's own rollback files
        m = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == qid).first()
        if m is not None:
            m.question_format = v
    db.commit() if apply else db.rollback()
    if apply:
        from backend.app.services.prompt_quiz import engine
        engine.invalidate_bank_cache()
    return {"questions": len(rb["questions"])}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default=None)
    ap.add_argument("--plan", default=None, help="MCQ plan JSON (outside the repo)")
    ap.add_argument("--sections", default="mcq,letter,nav")
    ap.add_argument("--groups", default="MCQ_FILL,MCQ_VOCAB,MCQ_UNMARKED")
    ap.add_argument("--lvc-ids", default=None, help="JSON list of LVC question ids; default: the LVC round detector")
    ap.add_argument("--out-dir", default=str(Path.home() / "qshala_wave9"))
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args()
    out_dir = Path(args.out_dir).expanduser()
    if REPO_ROOT in out_dir.resolve().parents or out_dir.resolve() == REPO_ROOT:
        raise SystemExit("--out-dir must be outside the repo")
    out_dir.mkdir(parents=True, exist_ok=True)
    sections = tuple(s.strip() for s in args.sections.split(","))
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8")) if args.plan else {}
    if "mcq" in sections and not plan and not args.undo:
        raise SystemExit("--plan is required for the mcq section")
    lvc = set(json.loads(Path(args.lvc_ids).read_text())) if args.lvc_ids else None
    _ensure_env()
    from backend.app.database import SessionLocal

    db = SessionLocal()
    try:
        if db.get_bind().dialect.name != "postgresql":
            raise SystemExit("refusing to run: not connected to Postgres")
        if lvc is None and not args.undo:
            from backend.app.services.ingestion.lvc import lvc_question_ids
            lvc = set(lvc_question_ids(db))
            db.rollback()                  # run() starts its own (READ ONLY on a dry run) transaction
        res = undo(db, Path(args.undo), args.apply) if args.undo else \
            run(db, args.apply, out_dir, plan, sections, set(args.groups.split(",")), lvc)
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
