"""Wave 12 Gate 8: replace broken special-format rows with today's reading of their source deck.

Steps:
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
           and options of every group. VISUAL_ANSWER_IN_IMAGE is information only (a picture may show the answer).

  apply    writes an owner-approved plan (``--approved``): every row is re-planned inside the write transaction and
           skipped unless its group, release decision and stored-state hash still match the plan. Applied groups:
           REPLACE, LVC, RECLASSIFY, TRASH, and SAME only when it releases a held row. Never written: SPLIT,
           MEDIA_MISSING, NO_SOURCE, NO_MATCH, REPAIRED_ELSEWHERE, ``--exclude-ids``. The stored id (and its tags) is
           kept. Guards before any write: REPLACE and released within ``--tolerance`` of ``--compare``, no media-missing
           or excluded row in the set, format columns in step. Then a trash
           snapshot, the writes, checks inside the transaction (any failure rolls back), the rollback file outside the
           repo, the commit. Re-embed afterwards with backfill_embeddings.py --ids <reembed file> --apply.
  undo     ``--rollback FILE [--apply]``: resets the written rows and restores the trashed ones from the snapshot.

Usage (repo root):
  DATABASE_URL=sqlite:///scratch.db python backend/scripts/remediate_wave12_replace.py extract --decks-dir D --cache C --docs FILE
  PYTHONPATH=. python backend/scripts/remediate_wave12_replace.py plan --cache C --targets FILE --out FILE
"""
from __future__ import annotations

import argparse
import copy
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


def normalize_proposal_format(proposal: Dict[str, Any], stored_round: Optional[str]) -> None:
    """Bring a fresh extraction to the formats-and-rounds rules (PR 108), in place.

    Extractions cached before PR 108 can carry BUZZER / POTPOURRI as the format, or STEPPED_CLUE: the round moves to
    ``round_type``, the format becomes what the question looks like, STEPPED_CLUE is written as THREE_CLUE. A round the
    stored row already has is never dropped by a re-extraction that does not name one."""
    from backend.app.services.ingestion.question_normalizer import FORMAT_ALIASES
    from backend.app.services.ingestion.round_types import normalize_round_type, split_round_from_format

    split_round_from_format(proposal)
    fmt = proposal.get("question_format") or "STANDARD_QA"
    proposal["question_format"] = FORMAT_ALIASES.get(fmt, fmt)
    payload = proposal.get("format_payload")
    if isinstance(payload, dict) and payload.get("type") in FORMAT_ALIASES:
        payload["type"] = FORMAT_ALIASES[payload["type"]]
    if proposal.get("round_type") is None:
        proposal["round_type"] = normalize_round_type(stored_round)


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


STATE_COLS = ("question_text", "answer", "question_format", "question_type", "options", "format_payload",
              "question_images", "answer_images", "format_needs_review", "source_slide_range", "anomalies_json", "round_type")
ROLLBACK_COLS = tuple(dict.fromkeys(KEEP + STATE_COLS + ("content_hash", "guard_version", "image_refs", "explanation")))
ACTOR = "script:remediate_wave12_replace"
APPLY_GROUPS = ("REPLACE", "LVC", "RECLASSIFY", "TRASH", "SAME")     # SAME only when it releases a held row
EMBED_INPUTS = ("question_text", "answer")


def state_hash(q) -> str:
    """The stored row as the plan saw it; apply refuses a row whose hash moved (another writer touched it)."""
    import hashlib
    blob = json.dumps({c: getattr(q, c, None) for c in STATE_COLS}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def stored_codes(q) -> set:
    """anomalies_json holds plain codes (canonical gate) or dicts with a code (older scans): read both."""
    out = set()
    for a in (q.anomalies_json or []) if isinstance(q.anomalies_json, list) else []:
        if isinstance(a, str):
            out.add(a)
        elif isinstance(a, dict) and a.get("code"):
            out.add(a["code"])
    return out


class Planner:
    """One row's proposal, shared by `plan` (read-only) and `apply` (re-planned inside the write transaction)."""

    def __init__(self, db, cache: str, skip_actor_like: str, ids: List[str], no_r2: bool = False):
        from sqlalchemy import text

        from backend.app.models.question import Question
        from backend.app.services.review_queue import trusted_question_clause
        self.db, self.cache = db, cache
        self.trusted = {r[0] for r in db.query(Question.id).filter(trusted_question_clause(), Question.id.in_(ids))}
        # Rows another repair series has already edited are reported, never replaced: one fix per row, from one side.
        self.repaired: Dict[str, List[str]] = {}
        for qid_, actor in db.execute(text("SELECT DISTINCT question_id, actor FROM question_edit_history "
                                           "WHERE actor LIKE :p AND question_id = ANY(:i)"), {"p": skip_actor_like, "i": ids}):
            self.repaired.setdefault(qid_, []).append(actor)
        self.r2 = None
        if not no_r2:
            from backend.app.services.storage.r2_storage import get_media_storage
            self.r2 = get_media_storage()
            if self.r2 is None:
                raise SystemExit("R2 is not configured: load the production R2_* settings (never the local .env)")
        self.head_cache: Dict[str, bool] = {}
        self.fresh_cache: Dict[str, Any] = {}

    def in_r2(self, key: str) -> bool:
        if self.r2 is None:
            return True
        if key not in self.head_cache:
            try:
                self.r2._client.head_object(Bucket=self.r2.bucket_name, Key=key)
                self.head_cache[key] = True
            except Exception:
                self.head_cache[key] = False
        return self.head_cache[key]

    def plan_one(self, qid: str, t: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        import backend.app.services.ingestion.anomaly_rules as ar
        from backend.app.models.document import Slide
        from backend.app.models.qshala_tag import QshalaQuestionMetadata
        from backend.app.models.question import Question
        db = self.db
        q = db.get(Question, qid)
        if q is None:
            return {"id": qid, "group": "GONE"}, None
        if qid in self.repaired:
            return {"id": qid, "group": "REPAIRED_ELSEWHERE", "deck": q.document_id, "actors": sorted(self.repaired[qid])}, None
        held = bool(q.format_needs_review)
        visual_answer = "VISUAL_ANSWER_IN_IMAGE" in stored_codes(q) or "VISUAL_ANSWER_IN_IMAGE" in t.get("reasons", [])
        sn = db.query(Slide.slide_number).filter(Slide.id == q.slide_id).scalar() if q.slide_id else None
        span = slide_span(q.source_slide_range, sn)
        m = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == qid).first()
        row: Dict[str, Any] = {"id": qid, "deck": q.document_id, "slides": f"{span[0]}-{span[1]}", "state": state_hash(q),
                               "bucket": "held" if held else ("live" if qid in self.trusted else "needs_review"),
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
            prop = {"question_format": row["proposed_format"], "format_payload": None} if row["group"] == "RECLASSIFY" else None
            return row, prop
        if q.document_id not in self.fresh_cache:
            f = Path(self.cache) / f"{q.document_id}.json"
            self.fresh_cache[q.document_id] = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"error": "deck not extracted"}
        fresh = self.fresh_cache[q.document_id]
        if "error" in fresh:
            row.update(group="NO_SOURCE", why=fresh["error"])
            return row, None
        cands = []
        for i, n in enumerate(fresh["questions"]):
            ns = slide_span(n.get("source_slide_range"), n.get("slide_number"))
            ov = overlap(span, ns)
            if ov:
                cands.append((ov, i, n, ns))
        if not cands:
            row["group"] = "NO_MATCH"
            return row, None
        inside = [c for c in cands if span[0] <= c[3][0] and c[3][1] <= span[1]]
        if len(inside) >= 2 and (span[1] - span[0]) >= 2:
            chosen = sorted(inside, key=lambda c: c[3][0])
            row["group"] = "SPLIT"
        else:
            chosen = [max(cands, key=lambda c: (c[0], -abs(c[3][0] - span[0])))]
        lead = chosen[0][2]
        proposal = {k: copy.deepcopy(lead.get(k)) for k in KEEP}
        proposal["question_format"] = lead.get("question_format") or "STANDARD_QA"
        normalize_proposal_format(proposal, getattr(q, "round_type", None))
        fmt = proposal["question_format"]
        if fmt == "LVC" and row.get("group") != "SPLIT":
            row["group"] = "LVC"
        if fmt == "LVC" and isinstance(proposal.get("format_payload"), dict):
            from backend.app.services.ingestion.lvc import per_clue_answers
            proposal["format_payload"].setdefault("per_clue_answers", per_clue_answers(proposal["format_payload"]))
        found = {a.code: a for a in ar.detect_anomalies(proposal)}
        high = sorted(c for c, a in found.items() if a.severity == ar.HIGH)
        ex = (lead.get("format_payload") or {}).get("extraction") if isinstance(lead.get("format_payload"), dict) else None
        needs_review = bool(high) or bool(isinstance(ex, dict) and ex.get("needs_review"))
        keys = _media_keys(proposal, q.document_id)
        missing = [k for k in keys if not self.in_r2(k)]
        same = (norm(proposal.get("question_text")) == norm(q.question_text) and norm(proposal.get("answer")) == norm(q.answer)
                and fmt == q.question_format and proposal.get("round_type") == getattr(q, "round_type", None))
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
            release=bool(held and not needs_review and not missing),
            initials=initial_flags(lead.get("answer") or "", lead.get("options"), q.answer or ""),
            extra_new_rows=len(chosen) - 1,
            answer_before=(q.answer or "")[:80], answer_after=(lead.get("answer") or "")[:80],
            text_before=(q.question_text or "")[:120], text_after=(lead.get("question_text") or "")[:120])
        for c in chosen[1:]:
            row.setdefault("split_initials", []).extend(initial_flags(c[2].get("answer") or "", c[2].get("options")))
        return row, proposal


def _summary(rows: List[Dict[str, Any]], targets: int) -> Dict[str, Any]:
    groups = Counter(r["group"] for r in rows)
    return {
        "targets": targets, "groups": dict(groups.most_common()),
        "by_bucket": dict(Counter(f"{r.get('bucket')}/{r['group']}" for r in rows if r.get("bucket")).most_common()),
        "would_hold_after": sum(1 for r in rows if r.get("would_hold")),
        "would_release": sum(1 for r in rows if r.get("release")),
        "visual_answer_rows": sum(1 for r in rows if r.get("visual_answer_in_image")),
        "media_missing_rows": sum(1 for r in rows if r.get("media_missing_in_r2")),
        "initial_flags_rows": sum(1 for r in rows if r.get("initials") or r.get("split_initials")),
        "reembed_needed": sum(1 for r in rows if r.get("text_changes") or r.get("answer_changes")),
        "new_rows_from_splits": sum(r.get("extra_new_rows", 0) for r in rows),
        "format_columns_in_step_after": all(r["format_after"][0] == r["format_after"][1] and r["format_after"][2] in (None, r["format_after"][0])
                                            for r in rows if r.get("format_after")),
    }


def cmd_plan(args) -> int:
    from sqlalchemy import text

    from backend.app.database import SessionLocal

    targets = json.loads(Path(args.targets).read_text(encoding="utf-8"))   # [{id, reasons:[...], group?}]
    by_id = {t["id"]: t for t in targets}
    db = SessionLocal()
    if db.get_bind().dialect.name != "postgresql":
        raise SystemExit("refusing to run: not connected to Postgres")
    db.execute(text("SET TRANSACTION READ ONLY"))
    pl = Planner(db, args.cache, args.skip_actor_like, list(by_id), no_r2=args.no_r2)
    rows = [pl.plan_one(qid, t)[0] for qid, t in by_id.items()]
    db.rollback()
    report = {"mode": "dry-run", "rows": rows, "new_rows": sum(r.get("extra_new_rows", 0) for r in rows),
              "summary": _summary(rows, len(by_id))}
    Path(args.out).write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(report["summary"], indent=1, default=str))
    return 0


def _applies(r: Dict[str, Any]) -> bool:
    return r.get("group") in APPLY_GROUPS and (r["group"] != "SAME" or bool(r.get("release")))


def check_guards(v3: Dict[str, Any], v2: Optional[Dict[str, Any]], exclude: List[str], tol: int) -> List[str]:
    """The owner's apply guards (30 Dec). Any message returned stops the apply before a write."""
    bad = []
    s3 = v3["summary"]
    if v2 is not None:
        s2 = v2["summary"]
        for name, a, b in (("REPLACE", s3["groups"].get("REPLACE", 0), s2["groups"].get("REPLACE", 0)),
                           ("released", s3["would_release"], s2["would_release"])):
            if abs(a - b) > tol:
                bad.append(f"{name}: plan {a} vs v2 {b} (more than {tol} apart)")
    rows = [r for r in v3["rows"] if _applies(r)]
    if any(r.get("media_missing_in_r2") for r in rows):
        bad.append("a row with media missing in R2 is in the apply set")
    if any(r["id"].startswith(tuple(exclude)) for r in rows):
        bad.append("an excluded row (unconfirmed deck version) is in the apply set")
    if not s3["format_columns_in_step_after"]:
        bad.append("format columns would not be in step")
    return bad


def _delete_question(db, q) -> None:
    """Same steps as DELETE /questions/{id} (the row is in this run's trash snapshot), without the commit."""
    from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag, QshalaTagChange
    from backend.app.models.question import Question
    from backend.app.models.question_meta import QuestionEditHistory, QuestionRepeat, QuestionTopicPath
    qid = q.id
    db.query(Question).filter(Question.duplicate_of_id == qid).update({Question.duplicate_of_id: q.duplicate_of_id},
                                                                     synchronize_session=False)
    for model in (QshalaQuestionMetadata, QuestionTopicPath, QuestionEditHistory, QshalaTag, QshalaTagChange, QuestionRepeat):
        db.query(model).filter(model.question_id == qid).delete(synchronize_session=False)
    db.delete(q)


def cmd_apply(args) -> int:
    from datetime import datetime, timezone

    from sqlalchemy import text

    from backend.app.database import SessionLocal
    from backend.app.models.question import Question
    from backend.app.services.format_columns import format_columns_out_of_step, sync_format_columns
    from backend.app.services.ingestion.anomaly_rules import SCRIPT_HOLD_CODES
    from backend.app.services.ingestion.canonical_gate import (canonicalize_question_orm, set_format_review,
                                                               sync_document_question_count)
    from backend.app.services.question_meta_service import log_edit
    from backend.app.services.review_queue import trusted_question_clause
    from backend.app.services.trash import snapshot_questions

    v3 = json.loads(Path(args.approved).read_text(encoding="utf-8"))
    v2 = json.loads(Path(args.compare).read_text(encoding="utf-8")) if args.compare else None
    exclude = [x.strip() for x in args.exclude_ids.split(",") if x.strip()]
    bad = check_guards(v3, v2, exclude, args.tolerance)
    if bad:
        print(json.dumps({"result": "STOPPED: guard tripped, nothing written", "guards": bad}, indent=1))
        return 2
    targets = {t["id"]: t for t in json.loads(Path(args.targets).read_text(encoding="utf-8"))}
    approved = [r for r in v3["rows"] if _applies(r)]
    skipped_live = []
    if args.skip_live_that_would_hold:     # never swap a live row for a reading that would hold it
        skipped_live = [r["id"] for r in approved if r.get("bucket") == "live" and r.get("would_hold")]
        approved = [r for r in approved if r["id"] not in set(skipped_live)]
    db = SessionLocal()
    if db.get_bind().dialect.name != "postgresql":
        raise SystemExit("refusing to run: not connected to Postgres")
    report: Dict[str, Any] = {"mode": "apply", "skipped_changed": [], "skipped_live_would_hold": skipped_live, "rows": []}
    trusted_before = db.query(Question.id).filter(trusted_question_clause()).count()
    pl = Planner(db, args.cache, args.skip_actor_like, [r["id"] for r in approved])
    todo = []
    with db.no_autoflush:
        for a in approved:
            row, prop = pl.plan_one(a["id"], targets.get(a["id"], {}))
            same_plan = (row.get("group") == a["group"] and row.get("state") == a.get("state")
                         and bool(row.get("release")) == bool(a.get("release")))
            if not same_plan:
                report["skipped_changed"].append({"id": a["id"], "planned": a["group"], "now": row.get("group")})
                continue
            todo.append((a, row, prop))
    if not todo:
        db.rollback()
        print(json.dumps({"result": "nothing to apply", "skipped_changed": len(report["skipped_changed"])}))
        return 0
    ids = [a["id"] for a, _, _ in todo]
    rb: Dict[str, Any] = {"questions": {}, "meta_question_format": {}, "trashed": []}
    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    for qid in ids:
        q = db.get(Question, qid)
        rb["questions"][qid] = {c: copy.deepcopy(getattr(q, c, None)) for c in ROLLBACK_COLS}
        m = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == qid).first()
        if m is not None:
            rb["meta_question_format"][qid] = m.question_format
    report["snapshot_id"] = rb["snapshot_id"] = snapshot_questions(db, "wave12 gate 8 replace (before)", ids)
    emb = {r[0]: r[1] for r in db.execute(text("SELECT id, embedding IS NOT NULL FROM questions WHERE id = ANY(:i)"), {"i": ids})}
    reembed, written, docs = [], [], set()
    released, release_blocked, live_to_held = [], [], []
    with db.no_autoflush:
        for a, row, prop in todo:
            q = db.get(Question, a["id"])
            docs.add(q.document_id)
            if a["group"] == "TRASH":
                _delete_question(db, q)
                rb["trashed"].append(a["id"])
                report["rows"].append({"id": a["id"], "group": "TRASH"})
                continue
            before = {c: copy.deepcopy(getattr(q, c, None)) for c in EMBED_INPUTS}
            was_held = bool(q.format_needs_review)
            for c, val in prop.items():
                if c in ("question_text", "answer", "question_format", "options", "round_type"):
                    log_edit(db, q.id, c, getattr(q, c), val, kind="EDIT", actor=ACTOR)
                setattr(q, c, val)
            db.flush()
            canonicalize_question_orm(q, has_embedding=bool(emb.get(q.id)))      # holds on any HIGH, never releases
            if a.get("release") and q.format_needs_review:
                blocked = [c for c in (q.anomalies_json or []) if c in SCRIPT_HOLD_CODES]
                if blocked:                 # a repair script's hold (STUB_QUESTION_TEXT, ...): left for a person
                    release_blocked.append(q.id)
                elif set_format_review(q, False, reason="wave12 gate 8: today's reading passes", actor=ACTOR, db=db):
                    released.append(q.id)
            if not was_held and q.format_needs_review:
                live_to_held.append(q.id)
            sync_format_columns(db, q, actor=ACTOR, log=True)
            if any(before[c] != getattr(q, c, None) for c in EMBED_INPUTS) and emb.get(q.id) is not None:
                reembed.append(q.id)
            written.append(q.id)
            report["rows"].append({"id": q.id, "group": a["group"], "held_after": bool(q.format_needs_review),
                                   "format": q.question_format})
    db.flush()
    for d in docs:
        sync_document_question_count(db, d)
    # ---- checks inside the transaction: any failure rolls everything back ----
    drift = format_columns_out_of_step(db, written)
    still_there = db.execute(text("SELECT count(*) FROM questions WHERE id = ANY(:i)"), {"i": rb["trashed"]}).scalar() if rb["trashed"] else 0
    touched_excluded = [i for i in ids if i.startswith(tuple(exclude))]
    trusted_after = db.query(Question.id).filter(trusted_question_clause()).count()
    report.update(written=len(written), trashed=len(rb["trashed"]), format_columns_out_of_step=len(drift),
                  trusted_before=trusted_before, trusted_after=trusted_after,
                  planned_release=sum(1 for a, _, _ in todo if a.get("release")), released=len(released),
                  release_blocked_by_script_hold=len(release_blocked), not_held_before_now_held=len(live_to_held),
                  live_to_held_ids=live_to_held,
                  held_after=sum(1 for r in report["rows"] if r.get("held_after")), reembed=len(reembed))
    if drift or still_there or touched_excluded:
        db.rollback()
        report["result"] = "ROLLED BACK: verification failed, nothing committed"
        print(json.dumps({k: v for k, v in report.items() if k != "rows"}, indent=1, default=str))
        return 3
    stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    out_dir = Path(args.out_dir)
    p = out_dir / f"wave12_gate8_rollback_{stamp}.json"
    p.write_text(json.dumps(rb, indent=1, default=str), encoding="utf-8")       # before the commit
    (out_dir / f"wave12_gate8_reembed_ids_{stamp}.json").write_text(json.dumps(reembed), encoding="utf-8")
    db.commit()
    report.update(result="COMMITTED", rollback_file=str(p), reembed_ids_file=str(out_dir / f"wave12_gate8_reembed_ids_{stamp}.json"))
    from backend.app.services.prompt_quiz import engine
    engine.invalidate_bank_cache()     # this process only; POST /prompt-quiz/admin/bank-cache/invalidate for the service
    (out_dir / f"wave12_gate8_apply_{stamp}.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}, indent=1, default=str))
    return 0


def cmd_undo(args) -> int:
    """Put every written row back from the rollback file, then restore the trashed rows from the snapshot."""
    from sqlalchemy import text

    from backend.app.database import SessionLocal
    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    from backend.app.models.question import Question
    from backend.app.services import trash
    rb = json.loads(Path(args.rollback).read_text(encoding="utf-8"))
    db = SessionLocal()
    if db.get_bind().dialect.name != "postgresql":
        raise SystemExit("refusing to run: not connected to Postgres")
    if not args.apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    n = 0
    for qid, cols in rb["questions"].items():
        q = db.get(Question, qid)
        if q is not None and qid not in rb.get("trashed", []):
            for c, v in cols.items():
                setattr(q, c, v)
            n += 1
    for qid, v in rb.get("meta_question_format", {}).items():
        m = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == qid).first()
        if m is not None:
            m.question_format = v
    restored = trash.restore(db, rb["snapshot_id"]) if args.apply and rb.get("trashed") else {}
    db.commit() if args.apply else db.rollback()
    print(json.dumps({"rows_reset": n, "restored": restored, "applied": bool(args.apply)}))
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
    for name in ("plan", "apply"):
        p = sub.add_parser(name)
        p.add_argument("--cache", required=True)
        p.add_argument("--targets", required=True)
        p.add_argument("--skip-actor-like", default="script:repair_%",
                       help="rows edited by these history actors are left to that series (SQL LIKE)")
        if name == "plan":
            p.add_argument("--out", required=True)
            p.add_argument("--no-r2", action="store_true", help="skip the R2 HEAD check")
            p.add_argument("--apply", action="store_true", help=argparse.SUPPRESS)
        else:
            p.add_argument("--approved", required=True, help="the dry-run plan the owner approved")
            p.add_argument("--compare", default=None, help="the previous plan, for the +-tolerance guard")
            p.add_argument("--tolerance", type=int, default=10)
            p.add_argument("--exclude-ids", default="fb81fb58,74177870", help="id prefixes never written")
            p.add_argument("--skip-live-that-would-hold", action="store_true",
                           help="leave live rows alone when today's reading of them would hold")
            p.add_argument("--out-dir", default=str(Path.home() / "qshala_wave9"))
    u = sub.add_parser("undo")
    u.add_argument("--rollback", required=True)
    u.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    for d in (getattr(args, "cache", None), getattr(args, "out", None), getattr(args, "out_dir", None)):
        if d and (REPO_ROOT in Path(d).resolve().parents or Path(d).resolve() == REPO_ROOT):
            raise SystemExit("--cache / --out / --out-dir must be outside the repo")
    if args.cmd == "plan" and args.apply:
        raise SystemExit("plan is dry-run only: use the apply command with --approved PLAN")
    return {"extract": cmd_extract, "plan": cmd_plan, "apply": cmd_apply, "undo": cmd_undo}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
