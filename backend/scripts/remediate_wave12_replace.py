"""Wave 12 Gate 8 (DRY RUN ONLY): replace broken special-format rows with today's reading of their source deck.

Two steps:
  extract  offline: parse each local deck (<decks-dir>/<doc_id>.pptx) with today's parser + extractor, R2 switched off
           (nothing is uploaded), and cache the fresh questions as <cache>/<doc_id>.json. No database is needed; run it
           with a scratch DATABASE_URL.
  plan     read-only (SET TRANSACTION READ ONLY): for every target row (``--targets`` JSON, kept outside the repo
           because it carries audit notes), find the fresh unit(s) on the same slides and propose a replacement:
             SAME             today's reading matches the stored row
             REPLACE          one fresh unit; text / answer / format / payload / media differ
             SPLIT            several fresh units inside the stored row's slides (a merged row): the first keeps the
                              stored id, the others would be new rows
             LVC              the slides are now one Long Visual Connect round
             RECLASSIFY       a "Connect" with 0 or 1 picture: VISUAL_CLUE (1 picture) or STANDARD_QA (0); never
                              re-extracted as CONNECT
             TRASH            a 0/1-picture "Connect" with no usable question or answer
             REPAIRED_ELSEWHERE  already edited by another repair series (--skip-actor-like): reported, not replaced
             NO_MATCH         no fresh unit on those slides (needs a person or vision)
             MEDIA_MISSING    the proposal names pictures not in R2: pulled out, never replaced
           Each proposal is run through detect_anomalies() (would it hold?), keeps the three format columns equal
           (question_format, question_type, the metadata copy: see services/format_columns.py), checks the media is
           already in R2 (HEAD only), and flags letters that may be initials ("C. Rajagopalachari") in the answer
           and options of every group. Rows held with VISUAL_ANSWER_IN_IMAGE are never released by this script.

``--apply`` is refused: the owner approves the dry run first, and the apply step is written against it then
(snapshot, keep the stored id, repoint retrieval_sources / duplicate_of_id / question_repeats, carry human tags,
rollback file, re-embed).

Usage (repo root):
  DATABASE_URL=sqlite:///scratch.db python backend/scripts/remediate_wave12_replace.py extract --decks-dir D --cache C --docs FILE
  PYTHONPATH=. python backend/scripts/remediate_wave12_replace.py plan --cache C --targets FILE --out FILE
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
for p in (str(REPO_ROOT), str(REPO_ROOT / "backend" / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

_RANGE = re.compile(r"(\d+)\s*(?:-\s*(\d+))?")
# "C. Rajagopalachari": one capital, a full stop, then a capitalised word. As an answer or option this is a person's
# initial, not an option letter (Phase C refused two such rows).
_INITIAL_NAME = re.compile(r"^\(?([A-Z])[.)]\s*([A-Z][a-z]{2,})")
_OPTION_LETTER = re.compile(r"^\s*\(?([A-F])[.):]\s+")
KEEP = ("question_text", "answer", "question_format", "options", "format_payload", "question_images", "answer_images",
        "question_videos", "answer_videos", "question_audio", "answer_audio", "explanation", "source_slide_range")


def slide_span(rng: Optional[str], fallback: Optional[int] = None) -> Tuple[int, int]:
    m = _RANGE.search(rng or "")
    if not m:
        return (fallback or 0, fallback or 0)
    a = int(m.group(1))
    b = int(m.group(2) or a)
    return (min(a, b), max(a, b))


def overlap(a: Tuple[int, int], b: Tuple[int, int]) -> int:
    return max(0, min(a[1], b[1]) - max(a[0], b[0]) + 1)


def initial_flags(answer: str, options: Any, stored_answer: str = "") -> List[str]:
    """Places where a single capital letter may be a person's initial rather than an option letter."""
    flags = []
    opts = [o for o in options if isinstance(o, str)] if isinstance(options, list) else []
    if _INITIAL_NAME.match(answer or "") and not opts:
        flags.append(f"answer starts with an initial: {answer[:30]!r}")
    m = _OPTION_LETTER.match(stored_answer or "")
    if m and not opts and (answer or "").strip() == stored_answer[m.end():].strip() and re.match(r"[A-Z][a-z]", answer or ""):
        flags.append(f"letter {m.group(1)!r} stripped from an answer with no options")
    for i, o in enumerate(opts):
        body = _OPTION_LETTER.sub("", o, count=1)
        if body != o and _INITIAL_NAME.match(body):
            flags.append(f"option {i + 1} body starts with an initial: {body[:30]!r}")
    return flags


# ------------------------------------------------------------------------------------------------------------ extract

def _extract_one(doc_id: str, path: str, cache: str) -> str:
    import repair_media_questions as rmq
    out = Path(cache) / f"{doc_id}.json"
    if out.exists():
        return f"have {doc_id[:8]}"
    try:
        _slides, new, _ex = rmq.extract_deck(path, doc_id, {})
    except Exception as e:  # a broken deck is reported, never fatal
        out.write_text(json.dumps({"error": f"{type(e).__name__}: {e}"[:300]}), encoding="utf-8")
        return f"ERROR {doc_id[:8]} {type(e).__name__}"
    rows = [{k: q.get(k) for k in KEEP + ("slide_number", "answer_slide_number", "_ingest")} for q in new]
    out.write_text(json.dumps({"questions": rows}, default=str), encoding="utf-8")
    return f"done {doc_id[:8]} {len(rows)} questions"


def cmd_extract(args) -> int:
    docs = json.loads(Path(args.docs).read_text(encoding="utf-8"))
    Path(args.cache).mkdir(parents=True, exist_ok=True)
    jobs = []
    for d in docs:
        p = Path(args.decks_dir) / f"{d}.pptx"
        if p.exists():
            jobs.append((d, str(p)))
        else:
            print(f"no local pptx for {d[:8]}")
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        futs = [ex.submit(_extract_one, d, p, args.cache) for d, p in jobs]
        for f in as_completed(futs):
            print(f.result(), flush=True)
    return 0


# --------------------------------------------------------------------------------------------------------------- plan

def _pictures(q) -> int:
    return len([u for u in (q.question_images or []) if isinstance(u, str) and u])


def _media_keys(obj, doc_id: str) -> List[str]:
    """Local parser addresses (/static/slides/<doc>/media/x) -> the R2 keys production serves them from."""
    out: List[str] = []
    prefix = f"/static/slides/{doc_id}/media/"

    def walk(o):
        if isinstance(o, str) and o.startswith(prefix):
            out.append(f"slides/{doc_id}/media/{o[len(prefix):]}")
        elif isinstance(o, list):
            for x in o:
                walk(x)
        elif isinstance(o, dict):
            for x in o.values():
                walk(x)
    walk(obj)
    return sorted(set(out))


def cmd_plan(args) -> int:
    from sqlalchemy import text

    import backend.app.services.ingestion.anomaly_rules as ar
    from backend.app.database import SessionLocal
    from backend.app.models.document import Slide
    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    from backend.app.models.question import Question
    from backend.app.services.review_queue import trusted_question_clause

    targets = json.loads(Path(args.targets).read_text(encoding="utf-8"))   # [{id, reasons:[...], group?}]
    by_id = {t["id"]: t for t in targets}
    db = SessionLocal()
    if db.get_bind().dialect.name != "postgresql":
        raise SystemExit("refusing to run: not connected to Postgres")
    db.execute(text("SET TRANSACTION READ ONLY"))
    trusted = {r[0] for r in db.query(Question.id).filter(trusted_question_clause(), Question.id.in_(list(by_id)))}
    # Rows another repair series has already edited are reported, never replaced: one fix per row, from one side.
    repaired: Dict[str, List[str]] = {}
    for qid_, actor in db.execute(text("SELECT DISTINCT question_id, actor FROM question_edit_history "
                                       "WHERE actor LIKE :p AND question_id = ANY(:i)"),
                                  {"p": args.skip_actor_like, "i": list(by_id)}):
        repaired.setdefault(qid_, []).append(actor)
    r2 = None
    if not args.no_r2:
        from backend.app.services.storage.r2_storage import get_media_storage
        r2 = get_media_storage()
    head_cache: Dict[str, bool] = {}

    def in_r2(key: str) -> bool:
        if r2 is None:
            return True
        if key not in head_cache:
            try:
                r2._client.head_object(Bucket=r2.bucket_name, Key=key)
                head_cache[key] = True
            except Exception:
                head_cache[key] = False
        return head_cache[key]

    fresh_cache: Dict[str, Any] = {}
    report: Dict[str, Any] = {"mode": "dry-run", "rows": [], "new_rows": 0}
    groups: Counter = Counter()
    for qid, t in by_id.items():
        q = db.get(Question, qid)
        if q is None:
            groups["GONE"] += 1
            report["rows"].append({"id": qid, "group": "GONE"})
            continue
        if qid in repaired:
            groups["REPAIRED_ELSEWHERE"] += 1
            report["rows"].append({"id": qid, "group": "REPAIRED_ELSEWHERE", "deck": q.document_id,
                                   "actors": sorted(repaired[qid])})
            continue
        held = bool(q.format_needs_review)
        stored_codes = {a.get("code") for a in (q.anomalies_json or []) if isinstance(a, dict)} if isinstance(q.anomalies_json, list) else set()
        visual_answer = "VISUAL_ANSWER_IN_IMAGE" in stored_codes or "VISUAL_ANSWER_IN_IMAGE" in t.get("reasons", [])
        sn = db.query(Slide.slide_number).filter(Slide.id == q.slide_id).scalar() if q.slide_id else None
        span = slide_span(q.source_slide_range, sn)
        m = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == qid).first()
        row: Dict[str, Any] = {"id": qid, "deck": q.document_id, "slides": f"{span[0]}-{span[1]}",
                               "bucket": "held" if held else ("live" if qid in trusted else "needs_review"),
                               "format_before": [q.question_format, q.question_type, m.question_format if m else None],
                               "reasons": t.get("reasons", []), "visual_answer_in_image": visual_answer}
        if t.get("group") == "NOT_A_CONNECT_0_1_PICTURES":
            pics = _pictures(q)
            usable = bool((q.answer or "").strip()) and len((q.question_text or "").strip()) >= 15
            if pics == 1 and usable:
                row.update(group="RECLASSIFY", proposed_format="VISUAL_CLUE")
            elif pics == 0 and usable:
                row.update(group="RECLASSIFY", proposed_format="STANDARD_QA")
            else:
                row.update(group="TRASH", why=f"{pics} pictures, answer={'yes' if (q.answer or '').strip() else 'no'}")
            row["format_after"] = [row.get("proposed_format")] * 3 if row["group"] == "RECLASSIFY" else None
            row["initials"] = initial_flags(q.answer or "", q.options)
            groups[row["group"]] += 1
            report["rows"].append(row)
            continue
        if q.document_id not in fresh_cache:
            f = Path(args.cache) / f"{q.document_id}.json"
            fresh_cache[q.document_id] = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"error": "deck not extracted"}
        fresh = fresh_cache[q.document_id]
        if "error" in fresh:
            row.update(group="NO_SOURCE", why=fresh["error"])
            groups["NO_SOURCE"] += 1
            report["rows"].append(row)
            continue
        cands = []
        for i, n in enumerate(fresh["questions"]):
            ns = slide_span(n.get("source_slide_range"), n.get("slide_number"))
            ov = overlap(span, ns)
            if ov:
                cands.append((ov, i, n, ns))
        if not cands:
            row["group"] = "NO_MATCH"
            groups["NO_MATCH"] += 1
            report["rows"].append(row)
            continue
        inside = [c for c in cands if span[0] <= c[3][0] and c[3][1] <= span[1]]
        if len(inside) >= 2 and (span[1] - span[0]) >= 2:
            chosen = sorted(inside, key=lambda c: c[3][0])
            row["group"] = "SPLIT"
        else:
            chosen = [max(cands, key=lambda c: (c[0], -abs(c[3][0] - span[0])))]
        lead = chosen[0][2]
        fmt = lead.get("question_format") or "STANDARD_QA"
        if fmt == "LVC":
            row["group"] = "LVC"
        proposal = {k: lead.get(k) for k in KEEP}
        found = {a.code: a for a in ar.detect_anomalies(proposal)}
        high = sorted(c for c, a in found.items() if a.severity == ar.HIGH)
        ex = (lead.get("format_payload") or {}).get("extraction") if isinstance(lead.get("format_payload"), dict) else None
        needs_review = bool(high) or bool(isinstance(ex, dict) and ex.get("needs_review"))
        keys = _media_keys(proposal, q.document_id)
        missing = [k for k in keys if not in_r2(k)]
        same = (norm(proposal.get("question_text")) == norm(q.question_text) and norm(proposal.get("answer")) == norm(q.answer)
                and fmt == q.question_format)
        if missing:
            # the replacement names pictures that are not in R2 (the stored row's are): it would come back broken
            row["group"] = "MEDIA_MISSING"
        elif "group" not in row:
            row["group"] = "SAME" if same else "REPLACE"
        row.update(
            fresh_slides=[f"{c[3][0]}-{c[3][1]}" for c in chosen], format_after=[fmt, fmt, fmt if m is not None else None],
            text_changes=norm(proposal.get("question_text")) != norm(q.question_text),
            answer_changes=norm(proposal.get("answer")) != norm(q.answer), would_hold=needs_review, high=high,
            medium=sorted(c for c, a in found.items() if a.severity == ar.MEDIUM),
            media=len(keys), media_missing_in_r2=len(missing),
            release=bool(held and not needs_review and not visual_answer and not missing),
            initials=initial_flags(lead.get("answer") or "", lead.get("options"), q.answer or ""),
            extra_new_rows=len(chosen) - 1,
            answer_before=(q.answer or "")[:80], answer_after=(lead.get("answer") or "")[:80],
            text_before=(q.question_text or "")[:120], text_after=(lead.get("question_text") or "")[:120])
        if visual_answer:
            row["release"] = False        # owner rule: never bulk-release VISUAL_ANSWER_IN_IMAGE rows
        report["new_rows"] += row["extra_new_rows"]
        for c in chosen[1:]:
            row.setdefault("split_initials", []).extend(initial_flags(c[2].get("answer") or "", c[2].get("options")))
        groups[row["group"]] += 1
        report["rows"].append(row)
    db.rollback()
    rows = [r for r in report["rows"] if "group" in r]
    report["summary"] = {
        "targets": len(by_id), "groups": dict(groups.most_common()),
        "by_bucket": dict(Counter(f"{r.get('bucket')}/{r['group']}" for r in rows if r.get("bucket")).most_common()),
        "would_hold_after": sum(1 for r in rows if r.get("would_hold")),
        "would_release": sum(1 for r in rows if r.get("release")),
        "visual_answer_rows_kept_held": sum(1 for r in rows if r.get("visual_answer_in_image")),
        "media_missing_rows": sum(1 for r in rows if r.get("media_missing_in_r2")),
        "initial_flags_rows": sum(1 for r in rows if r.get("initials") or r.get("split_initials")),
        "reembed_needed": sum(1 for r in rows if r.get("text_changes") or r.get("answer_changes")),
        "new_rows_from_splits": report["new_rows"],
        "format_columns_in_step_after": all(r["format_after"][0] == r["format_after"][1] and r["format_after"][2] in (None, r["format_after"][0])
                                            for r in rows if r.get("format_after")),
    }
    Path(args.out).write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(report["summary"], indent=1, default=str))
    return 0


def norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract")
    e.add_argument("--decks-dir", required=True)
    e.add_argument("--cache", required=True)
    e.add_argument("--docs", required=True, help="JSON list of document ids")
    e.add_argument("--workers", type=int, default=4)
    p = sub.add_parser("plan")
    p.add_argument("--cache", required=True)
    p.add_argument("--targets", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--no-r2", action="store_true", help="skip the R2 HEAD check")
    p.add_argument("--skip-actor-like", default="script:repair_%",
                   help="rows edited by these history actors are left to that series (SQL LIKE)")
    p.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    for d in (getattr(args, "cache", None), getattr(args, "out", None)):
        if d and (REPO_ROOT in Path(d).resolve().parents):
            raise SystemExit("--cache / --out must be outside the repo")
    if getattr(args, "apply", False):
        raise SystemExit("--apply is not available: Gate 8 is dry-run only until the owner approves the plan")
    return cmd_extract(args) if args.cmd == "extract" else cmd_plan(args)


if __name__ == "__main__":
    raise SystemExit(main())
