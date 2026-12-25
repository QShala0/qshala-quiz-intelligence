"""Wave 10 (Wave 9 P1, zero-PPT): stepped rebuild, duplicate clearing, merge map, slide links, collateral split,
round-name subtopics.

Dry-run by default (SET TRANSACTION READ ONLY, everything rolled back). No Gemini, embedding, OCR or R2 call is made.

Sections that can write with ``--apply`` (each needs ``--approved-ids``, the list the owner approved from the dry-run):
  stepped       P1-1  rebuild short / legacy STEPPED_CLUE rows from stored Slide rows (one clue per slide)
  dup_clear     P1-3  clear POSSIBLE_DUPLICATE pairs ONLY when live similarity < 0.92 AND the normalized answers differ
  slide_links   P1-5  set a missing slide_id / extend source_slide_range to an adjacent unmapped question slide

Report-only sections (refuse ``--apply``; they produce the review files):
  merge_map     P1-4  canonical vs merged id for the near-identical pairs and CONFIRMED_DUPLICATE rows, with every row
                      that points at the merged id (FKs, QuestionRepeat, RetrievalSource, provenance_decks)
  collateral    P1-6  split the Wave 9 collateral candidates into (a) whole demo/collateral decks for trash.snapshot()
                      and (b) single promo/instruction rows inside real quiz decks (never trash the deck)
  round_subtopics P1-8  rows whose latest tag uses a round/format name as subtopic: is a deterministic re-route possible?

Usage (repo root):
  PYTHONPATH=. python backend/scripts/remediate_wave10.py                         # dry-run, all sections
  PYTHONPATH=. python backend/scripts/remediate_wave10.py --sections stepped,dup_clear,slide_links \
      --approved-ids ~/qshala_wave9/wave10_approved_ids.json --apply
  PYTHONPATH=. python backend/scripts/remediate_wave10.py --rollback FILE --apply
Reports, CSVs and the rollback file go to --out-dir (default ~/qshala_wave9, outside the repo).
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.scripts.remediate_wave9 import (  # noqa: E402
    SNAP_COLS, _ensure_env, _nums, _norm, _snap, _high, plan_stepped, restore,
)

WRITE_SECTIONS = ("stepped", "dup_clear", "slide_links")
REPORT_SECTIONS = ("merge_map", "collateral", "round_subtopics")
ACTOR = "script:remediate_wave10"
CLEAR_BELOW = 0.92          # P1-3: only pairs under this live similarity may be cleared
MERGE_AT = 0.97             # P1-4: still a near-identical pair at or above this
MAX_LINK_SPAN = 10          # P1-5: a stored range wider than this is itself suspect; a person decides
SNAP = tuple(SNAP_COLS) + ("slide_id", "answer_slide_id", "source_slide_range")
DEMO_DECK = re.compile(r"\b(demo|pitch|showcase|sales|credentials|insight|workshop|programs?|brochure|overview|"
                       r"sign[- ]?off|proposal|capabilit)", re.I)


_PLACEHOLDER_ANS = re.compile(r"^(see|refer|check)?\s*(the\s+)?(image|picture|pic|slide|video|audio|answer|below|above)s?$|^(n/?a|tbd|-+|\?+)$")
_GENERIC = {"the", "and", "with", "from", "that", "this", "which", "company", "companies", "india", "indian", "first",
            "name", "year", "years", "world", "also", "known", "slide", "slides", "image", "images", "round", "answer",
            "question", "theme", "clue", "clues"}


def _tokens(v: Any) -> Set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", _norm(v)) if len(w) >= 4 and w not in _GENERIC}


def answers_match(a: Any, b: Any) -> bool:
    """Could the two answers be the same answer? Conservative: True unless they are clearly different.
    Equal, one the other's leading part ('SEBI' vs 'SEBI (Securities...'), a shared key word ('Balance' vs 'Minimum
    Balance'), or either side empty or a placeholder like 'See image' (we cannot tell) all count as a match."""
    x, y = _norm(a), _norm(b)
    if not x or not y or _PLACEHOLDER_ANS.match(x) or _PLACEHOLDER_ANS.match(y):
        return True
    if x == y or x.replace(" ", "") == y.replace(" ", ""):
        return True
    short, long_ = sorted((x, y), key=len)
    if len(short) >= 3 and long_.startswith(short):
        return True
    return bool(_tokens(x) & _tokens(y))


def same_question_start(a: Any, b: Any, n: int = 60) -> bool:
    x, y = _norm(a), _norm(b)
    return len(x) >= 25 and len(y) >= 25 and x[:n] == y[:n]


def run(db: Any, sections: List[str], apply: bool, out_dir: Path, approved: Optional[Set[str]],
        collateral_csv: Optional[Path]) -> Dict[str, Any]:
    from sqlalchemy import text
    from sqlalchemy.orm import defer

    import backend.app.services.ingestion.anomaly_rules  # noqa: F401  (import order: avoids a circular import)
    from backend.app.models.document import Document, Slide
    from backend.app.models.qshala_tag import QshalaTag
    from backend.app.models.question import Question
    from backend.app.services.ingestion.canonical_gate import (
        canonicalize_question_orm, set_format_review, stale_hold_reason, sync_document_question_count,
    )
    from backend.app.services.question_meta_service import log_edit
    from backend.app.services.review_queue import _UNTRUSTED_SUBTOPICS, trusted_question_clause

    if not apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    db.autoflush = False

    report: Dict[str, Any] = {"apply": apply, "sections": sections}
    rollback: Dict[str, Dict[str, Any]] = {}

    def touch(q: Any) -> None:
        if q.id not in rollback:
            snap = _snap(q)
            snap.update({c: getattr(q, c, None) for c in ("slide_id", "answer_slide_id", "source_slide_range")})
            rollback[q.id] = snap

    def ok(qid: str) -> bool:
        return approved is None or qid in approved

    questions = db.query(Question).options(defer(Question.embedding)).all()
    by_id = {q.id: q for q in questions}
    trusted = {r[0] for r in db.query(Question.id).filter(trusted_question_clause()).all()}
    docs = {d.id: d for d in db.query(Document).all()}
    slides = db.query(Slide).all()
    slide_no = {s.id: s.slide_number for s in slides}
    slides_by_doc: Dict[str, Dict[int, Any]] = defaultdict(dict)
    for s in slides:
        slides_by_doc[s.document_id][s.slide_number] = s
    qs_by_doc: Dict[str, List[Any]] = defaultdict(list)
    for q in questions:
        qs_by_doc[q.document_id].append(q)
    hashes: Dict[str, List[Any]] = defaultdict(list)
    for q in questions:
        if q.content_hash:
            hashes[q.content_hash].append(q)
    report["before"] = {"questions": len(questions), "trusted": len(trusted)}

    def row(q: Any, **extra: Any) -> Dict[str, Any]:
        d = docs.get(q.document_id)
        return {"id": q.id, "deck": (d.title if d else "")[:60], "format": q.question_format,
                "question": (q.question_text or "")[:110], "answer": (q.answer or "")[:60], **extra}

    # ------------------------------------------------------------------ P1-1 stepped rebuild
    if "stepped" in sections:
        out = defaultdict(list)
        for q in questions:
            p = q.format_payload if isinstance(q.format_payload, dict) else None
            if q.question_format != "STEPPED_CLUE" or p is None:
                continue
            clues = p.get("clues") if isinstance(p.get("clues"), list) else []
            if len(clues) >= 2 and isinstance(p.get("extraction"), dict):
                continue
            status, new = plan_stepped(q, slides_by_doc[q.document_id], slide_no)
            if not new:
                out[status].append(row(q))
                continue
            r = row(q, old_clues=len(clues), new_clues=len(new["format_payload"]["clues"]),
                    old_range=q.source_slide_range, new_range=new["source_slide_range"],
                    new_question=new["question_text"][:200], new_answer=new["answer"][:60], approved=ok(q.id))
            if not ok(q.id):
                out["rebuildable_not_approved"].append(r)
                continue
            # A short row is often a leftover fragment of a question the deck already stores in full: never copy it.
            twin = next((o for o in qs_by_doc[q.document_id] if o.id != q.id and o.question_format == "STEPPED_CLUE"
                         and answers_match(o.answer, new["answer"])), None)
            if twin is not None:
                out["already_stored_in_deck"].append({**r, "twin": twin.id})
                continue
            before = {k: getattr(q, k) for k in SNAP + ("explanation",)}
            for k, v in new.items():
                setattr(q, k, v)
            canonicalize_question_orm(q)
            clash = [o.id for o in hashes.get(q.content_hash, []) if o.id != q.id]
            if clash:  # same text as a row in another deck: that is a repeat for the duplicate review, not a rebuild
                for k, v in before.items():
                    setattr(q, k, v)
                out["same_as_other_row"].append({**r, "twin": clash[0]})
                continue
            touch(q)
            rollback[q.id].update({k: before[k] for k in rollback[q.id] if k in before})
            for k in ("question_text", "answer", "explanation", "source_slide_range"):
                log_edit(db, q.id, k, before[k], getattr(q, k), kind="SYSTEM", actor=ACTOR)
            still = _high(q)
            three = len(new["format_payload"]["clues"]) == 3
            if q.format_needs_review and three and not still and stale_hold_reason(q, still) is None:
                set_format_review(q, False, reason="wave 10: stepped clue rebuilt from stored slides", actor=ACTOR)
            r.update(high_after=still, held_after=bool(q.format_needs_review), embedding_stale=True)
            out["rebuildable"].append(r)
        report["stepped"] = {k: {"count": len(v), "rows": v} for k, v in out.items()}

    # ------------------------------------------------------------------ P1-3 duplicate clearing
    dup_rows: List[Dict[str, Any]] = []
    if "dup_clear" in sections or "merge_map" in sections:
        live = {r[0]: float(r[1]) for r in db.execute(text(
            "SELECT q.id, 1 - (q.embedding <=> t.embedding) FROM questions q JOIN questions t ON t.id = q.duplicate_of_id "
            "WHERE q.duplicate_status IN ('POSSIBLE_DUPLICATE','CONFIRMED_DUPLICATE') "
            "AND q.embedding IS NOT NULL AND t.embedding IS NOT NULL")).all()}
        for q in questions:
            if q.duplicate_status not in ("POSSIBLE_DUPLICATE", "CONFIRMED_DUPLICATE"):
                continue
            t = by_id.get(q.duplicate_of_id or "")
            sim = live.get(q.id)
            same_text = t is not None and _norm(q.question_text) == _norm(t.question_text)
            same_ans = t is not None and answers_match(q.answer, t.answer)
            if q.duplicate_status == "CONFIRMED_DUPLICATE":
                kind = "confirmed"
            elif t is None or sim is None:
                kind = "no_target_or_vector"
            elif same_text and same_ans:
                kind = "near_identical"
            elif sim >= MERGE_AT:
                kind = "high_similarity"
            elif sim < CLEAR_BELOW and not same_ans:
                kind = "clear"
            elif sim < CLEAR_BELOW:
                kind = "kept_answers_match"
            else:
                kind = "kept_similarity_0.92_to_0.97"
            dup_rows.append({"q": q, "t": t, "sim": sim, "kind": kind, "same_text": same_text, "same_ans": same_ans})

    if "dup_clear" in sections:
        out = defaultdict(list)
        for d in dup_rows:
            q, t = d["q"], d["t"]
            r = row(q, status=q.duplicate_status, live_sim=round(d["sim"], 4) if d["sim"] is not None else None,
                    stored_sim=q.duplicate_similarity, target=q.duplicate_of_id,
                    target_question=(t.question_text or "")[:110] if t else None,
                    target_answer=(t.answer or "")[:60] if t else None, held=bool(q.format_needs_review),
                    question_text_starts_same=bool(t and same_question_start(q.question_text, t.question_text)))
            if d["kind"] != "clear":
                out[d["kind"]].append(r)
                continue
            if not ok(q.id):
                out["clear_not_approved"].append(r)
                continue
            touch(q)
            log_edit(db, q.id, "duplicate_status", q.duplicate_status, "RESOLVED", kind="SYSTEM", actor=ACTOR)
            log_edit(db, q.id, "duplicate_of_id", q.duplicate_of_id, None, kind="SYSTEM", actor=ACTOR)
            q.duplicate_status, q.duplicate_of_id = "RESOLVED", None
            r["would_be_trusted_if_tagged"] = not q.format_needs_review
            out["clear"].append(r)
        report["dup_clear"] = {k: {"count": len(v), "rows": v} for k, v in out.items()}
        report["dup_clear"]["rule"] = f"clear only when live_sim < {CLEAR_BELOW} and normalized answers differ"

    # ------------------------------------------------------------------ P1-4 merge map (report only)
    if "merge_map" in sections:
        fk_cols = [(r[0], r[1]) for r in db.execute(text(
            "SELECT tc.table_name, kcu.column_name FROM information_schema.table_constraints tc "
            "JOIN information_schema.key_column_usage kcu ON tc.constraint_name = kcu.constraint_name "
            "AND tc.table_schema = kcu.table_schema "
            "JOIN information_schema.constraint_column_usage ccu ON ccu.constraint_name = tc.constraint_name "
            "AND ccu.table_schema = tc.table_schema "
            "WHERE tc.constraint_type = 'FOREIGN KEY' AND ccu.table_name = 'questions' AND ccu.column_name = 'id' "
            "AND tc.table_schema = current_schema()")).all()]
        fk_cols = sorted(set(fk_cols))
        pairs = [d for d in dup_rows if d["kind"] in ("near_identical", "high_similarity", "confirmed") and d["t"]]
        ids = sorted({d["q"].id for d in pairs} | {d["t"].id for d in pairs})
        refs: Dict[str, Dict[str, int]] = defaultdict(dict)
        if ids:
            for table, col in fk_cols:
                for qid, n in db.execute(text(f"SELECT {col}, COUNT(*) FROM {table} WHERE {col} = ANY(:ids) GROUP BY {col}"),
                                         {"ids": ids}).all():
                    refs[qid][f"{table}.{col}"] = int(n)
        chain = Counter(q.duplicate_of_id for q in questions if q.duplicate_of_id)

        def has_ex(q: Any) -> bool:
            p = q.format_payload if isinstance(q.format_payload, dict) else None
            return bool(p and isinstance(p.get("extraction"), dict))

        def rank(q: Any) -> tuple:
            # canonical = trusted, then not held, then has a canonical payload, then most references, then oldest
            return (q.id in trusted, not q.format_needs_review, has_ex(q), sum(refs[q.id].values()),
                    -(q.created_at.timestamp() if q.created_at else 0))

        mapping, seen = [], set()
        for d in sorted(pairs, key=lambda d: (d["kind"], d["q"].id)):
            a, b = d["q"], d["t"]
            canon, merged = (b, a) if rank(b) >= rank(a) else (a, b)
            key = tuple(sorted((a.id, b.id)))
            if key in seen:
                continue
            seen.add(key)
            prov = []
            for p in list(canon.provenance_decks or []) + list(merged.provenance_decks or []) + [
                    {"document_id": merged.document_id, "slide_id": merged.slide_id}]:
                p = p if isinstance(p, dict) else {"document_id": str(p), "slide_id": None}
                if p.get("document_id") and not any(x.get("document_id") == p["document_id"] for x in prov):
                    prov.append(p)
            same_imgs = len(canon.question_images or []) == len(merged.question_images or [])
            flags = []
            if d["kind"] == "near_identical" and (d["sim"] or 0) < CLEAR_BELOW:
                flags.append("same text+answer but embeddings differ: check pictures")
            if not same_imgs:
                flags.append("different number of question pictures")
            if not answers_match(canon.answer, merged.answer):
                flags.append("ANSWERS DIFFER: do not merge without a person")
            if canon.document_id == merged.document_id:
                flags.append("same deck: merge adds occurrence, no repeat row")
            mapping.append({
                "group": d["kind"], "canonical_id": canon.id, "merged_id": merged.id,
                "pointer_was": f"{a.id[:8]} -> {b.id[:8]}", "live_sim": round(d["sim"], 4) if d["sim"] is not None else None,
                "canonical_deck": (docs[canon.document_id].title if canon.document_id in docs else "")[:50],
                "merged_deck": (docs[merged.document_id].title if merged.document_id in docs else "")[:50],
                "canonical_trusted": canon.id in trusted, "merged_trusted": merged.id in trusted,
                "canonical_held": bool(canon.format_needs_review), "merged_held": bool(merged.format_needs_review),
                "question": (canon.question_text or "")[:90], "canonical_answer": (canon.answer or "")[:50],
                "merged_answer": (merged.answer or "")[:50],
                "repoint_from_merged": refs.get(merged.id, {}), "dup_chains_to_merged": chain.get(merged.id, 0),
                "provenance_after": len(prov), "new_repeat_row": canon.document_id != merged.document_id,
                "flags": flags,
            })
        report["merge_map"] = {"fk_columns_to_questions_id": [f"{t}.{c}" for t, c in fk_cols],
                               "by_group": dict(Counter(m["group"] for m in mapping)),
                               "flagged": sum(1 for m in mapping if m["flags"]), "count": len(mapping), "rows": mapping}

    # ------------------------------------------------------------------ P1-5 slide links
    if "slide_links" in sections:
        linked = {q.slide_id for q in questions if q.slide_id} | {q.answer_slide_id for q in questions if q.answer_slide_id}
        covered = set()
        for q in questions:
            n = _nums(q.source_slide_range)
            if len(n) >= 2 and n[-1] >= n[0] and n[-1] - n[0] <= 40:
                covered.update((q.document_id, i) for i in range(n[0], n[-1] + 1))
            elif len(n) == 1:
                covered.add((q.document_id, n[0]))
        orig_range = {q.id: _nums(q.source_slide_range) for q in questions}
        out = defaultdict(list)
        for s in sorted(slides, key=lambda s: (s.document_id, s.slide_number)):
            if (s.slide_type or "").upper() != "QUESTION" or s.id in linked or (s.document_id, s.slide_number) in covered:
                continue
            key = _norm(s.extracted_text)[:40]
            if len(key) <= 25:
                continue
            owners = [q for q in qs_by_doc[s.document_id] if key in _norm(q.question_text)]
            if len(owners) != 1:
                continue
            q = owners[0]
            n = orig_range[q.id]  # extend from the stored range only, never from a range this run already extended
            if n and n[-1] - n[0] > MAX_LINK_SPAN:
                out["range_too_wide_needs_person"].append(row(q, slide=s.slide_number, old_range=q.source_slide_range))
                continue
            if not q.slide_id:
                kind, change = "set_slide_id", {"slide_id": s.id}
            elif n and min(abs(s.slide_number - n[0]), abs(s.slide_number - n[-1])) <= 3:
                lo, hi = min(n[0], s.slide_number), max(n[-1], s.slide_number)
                kind, change = "extend_slide_range", {"source_slide_range": f"Slide {lo}-{hi}" if hi > lo else f"Slide {lo}"}
            else:
                continue
            if all(getattr(q, k) == v for k, v in change.items()):
                continue  # already in place
            r = row(q, slide=s.slide_number, old_slide_id=q.slide_id, old_range=q.source_slide_range, change=change)
            if not ok(q.id):
                out[kind + "_not_approved"].append(r)
                continue
            high_before = set(_high(q))
            old = {k: getattr(q, k) for k in change}
            for k, v in change.items():
                setattr(q, k, v)
            new_high = sorted(set(_high(q)) - high_before)
            if new_high:  # e.g. a longer range trips SLIDES_MERGED: leave the row as it was
                for k, v in old.items():
                    setattr(q, k, v)
                out["would_add_high_needs_person"].append({**r, "new_high": new_high})
                continue
            for k, v in old.items():
                setattr(q, k, v)
            touch(q)
            for k, v in change.items():
                log_edit(db, q.id, k, getattr(q, k), v, kind="SYSTEM", actor=ACTOR)
                setattr(q, k, v)
            linked.add(s.id)
            covered.add((s.document_id, s.slide_number))
            out[kind].append(r)
        report["slide_links"] = {k: {"count": len(v), "rows": v} for k, v in out.items()}

    # ------------------------------------------------------------------ P1-6 collateral split (report only)
    if "collateral" in sections:
        cands: Dict[str, Dict[str, str]] = {}
        if collateral_csv and collateral_csv.exists():
            with collateral_csv.open(encoding="utf-8-sig") as f:
                for r in csv.DictReader(f):
                    cands[r["id"]] = r
        by_doc: Dict[str, List[str]] = defaultdict(list)
        missing = []
        for qid in cands:
            q = by_id.get(qid)
            if q is None:
                missing.append(qid)
            else:
                by_doc[q.document_id].append(qid)
        decks, singles = [], []
        for did, qids in by_doc.items():
            d = docs.get(did)
            title = (d.title if d else "") or ""
            allq = qs_by_doc[did]
            others = [q for q in allq if q.id not in cands]
            others_trusted = sum(1 for q in others if q.id in trusted)
            whole = not others and bool(DEMO_DECK.search(title))
            entry = {"document_id": did, "deck": title[:70], "deck_questions": len(allq), "candidates": len(qids),
                     "other_questions": len(others), "other_trusted": others_trusted,
                     "title_looks_like_collateral": bool(DEMO_DECK.search(title))}
            if whole:
                entry["action"] = "trash.snapshot(kind='deck') then delete the deck"
                decks.append(entry)
            else:
                entry["reason_not_whole_deck"] = ("deck has other questions" if others else "title is not a demo/collateral deck")
                for qid in qids:
                    q = by_id[qid]
                    singles.append({**row(q, codes=cands[qid].get("codes")), "document_id": did,
                                    "deck_questions": len(allq), "deck_trusted": others_trusted,
                                    "reason": entry["reason_not_whole_deck"],
                                    "action": "trash.snapshot_questions() for this row only; the deck stays"})
        report["collateral"] = {
            "candidates": len(cands), "missing_now": missing,
            "a_whole_decks": {"count": len(decks), "questions": sum(e["candidates"] for e in decks),
                              "rows": sorted(decks, key=lambda e: -e["candidates"])},
            "b_single_rows": {"count": len(singles), "decks": len({s["document_id"] for s in singles}),
                              "rows": sorted(singles, key=lambda s: (s["deck"], s["id"]))},
        }

    # ------------------------------------------------------------------ P1-8 round-name subtopics (report only)
    if "round_subtopics" in sections:
        bad = set(_UNTRUSTED_SUBTOPICS)

        def clean(v: Any) -> str:
            return (v or "").strip().lower().replace("\u2018", "'").replace("\u2019", "'")

        tags = db.query(QshalaTag).filter(QshalaTag.status.in_(("confirmed", "draft", "superseded"))).all()
        per_q: Dict[str, List[Any]] = defaultdict(list)
        for t in tags:
            per_q[t.question_id].append(t)
        out = defaultdict(list)
        for qid, ts in per_q.items():
            live_tags = [t for t in ts if t.status in ("confirmed", "draft")]
            if not live_tags:
                continue
            latest = sorted(live_tags, key=lambda t: (t.status == "confirmed", t.created_at or datetime.min, t.id))[-1]
            if clean(latest.subtopic_l2) not in bad and clean(latest.topic_l1) not in bad:
                continue
            q = by_id.get(qid)
            if q is None:
                continue
            older_real = [t for t in ts if t.id != latest.id and t.subtopic_l2 and clean(t.subtopic_l2) not in bad
                          and clean(t.topic_l1) not in bad]
            sec = [s for s in (latest.secondary_l2 or []) if isinstance(s, str) and clean(s) not in bad]
            r = row(q, topic=latest.topic_l1, subtopic=latest.subtopic_l2, source=latest.source, status=latest.status,
                    fit=latest.fit, confidence=latest.confidence, trusted=qid in trusted, held=bool(q.format_needs_review),
                    older_real_tag=(f"{older_real[-1].topic_l1} / {older_real[-1].subtopic_l2}" if older_real else None),
                    secondary_real=sec)
            if qid in trusted:
                out["LEAK_trusted_with_round_subtopic"].append(r)
            elif older_real:
                out["deterministic_reroute_possible_older_tag"].append(r)
            elif sec:
                out["secondary_subtopic_available_needs_person"].append(r)
            else:
                out["wait_for_tagging_review"].append(r)
        report["round_subtopics"] = {k: {"count": len(v), "rows": v} for k, v in out.items()}

    report["changed_rows"] = len(rollback)
    if apply and rollback:
        stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
        rb = out_dir / f"wave10_rollback_{stamp}.json"
        rb.write_text(json.dumps(rollback, default=str, ensure_ascii=False), encoding="utf-8")
        report["rollback_file"] = str(rb)
        db.flush()
        for did in {by_id[i].document_id for i in rollback if i in by_id}:
            sync_document_question_count(db, did)
        db.commit()
        report["after"] = {"trusted": db.query(Question.id).filter(trusted_question_clause()).count()}
    else:
        db.rollback()
    return report


def write_csvs(report: Dict[str, Any], out_dir: Path, stamp: str) -> List[Path]:
    files = []

    def dump(name: str, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        p = out_dir / f"wave10_{name}_{stamp}.csv"
        cols = list(dict.fromkeys(k for r in rows for k in r))
        with p.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for r in rows:
                w.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in r.items()})
        files.append(p)

    for sec, name in (("stepped", "P1-1_stepped"), ("dup_clear", "P1-3_dup_clear"), ("slide_links", "P1-5_slide_links"),
                      ("round_subtopics", "P1-8_round_subtopics")):
        if sec in report:
            dump(name, [{"group": k, **r} for k, v in report[sec].items() if isinstance(v, dict) for r in v.get("rows", [])])
    if "merge_map" in report:
        dump("P1-4_merge_map", report["merge_map"]["rows"])
    if "collateral" in report:
        dump("P1-6a_whole_decks", report["collateral"]["a_whole_decks"]["rows"])
        dump("P1-6b_single_rows", report["collateral"]["b_single_rows"]["rows"])
    return files


def _summary(report: Dict[str, Any]) -> str:
    lines = [f"apply={report['apply']} before={report.get('before')}"]
    for sec in WRITE_SECTIONS + REPORT_SECTIONS:
        if sec not in report:
            continue
        brief = {k: (v["count"] if isinstance(v, dict) and "count" in v else v)
                 for k, v in report[sec].items() if k not in ("rows", "fk_columns_to_questions_id")}
        lines.append(f"[{sec}] {json.dumps(brief, default=str, ensure_ascii=False)}")
    lines.append(f"changed_rows={report.get('changed_rows')} after={report.get('after')} rollback={report.get('rollback_file')}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sections", default=",".join(WRITE_SECTIONS + REPORT_SECTIONS))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--approved-ids", default=None, help="JSON list of question ids approved from the dry-run.")
    ap.add_argument("--rollback", default=None, help="Restore the rows saved in this rollback file.")
    ap.add_argument("--collateral-csv", default=str(Path.home() / "qshala_wave9" / "wave9_P1-6_collateral_candidates.csv"))
    ap.add_argument("--out-dir", default=str(Path.home() / "qshala_wave9"))
    args = ap.parse_args()

    sections = [s.strip() for s in args.sections.split(",") if s.strip()]
    unknown = [s for s in sections if s not in WRITE_SECTIONS + REPORT_SECTIONS]
    if unknown:
        raise SystemExit(f"unknown sections: {unknown}")
    if args.apply and not args.rollback:
        if any(s in REPORT_SECTIONS for s in sections):
            raise SystemExit("merge_map, collateral and round_subtopics are report-only; run them without --apply.")
        if not args.approved_ids:
            raise SystemExit("--apply needs --approved-ids (the list approved from the dry-run).")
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
        if args.rollback:
            n = restore(db, Path(args.rollback), args.apply)
            print(f"rollback {'applied' if args.apply else 'dry-run'}: {n} rows")
            return 0
        approved = (set(json.loads(Path(args.approved_ids).expanduser().read_text(encoding="utf-8")))
                    if args.approved_ids else None)
        report = run(db, sections, args.apply, out_dir, approved, Path(args.collateral_csv).expanduser())
    finally:
        db.close()
    stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    rp = out_dir / f"wave10_{'apply' if args.apply else 'dryrun'}_{stamp}.json"
    rp.write_text(json.dumps(report, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
    print(_summary(report))
    for p in write_csvs(report, out_dir, stamp):
        print(f"csv: {p}")
    print(f"full report: {rp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
