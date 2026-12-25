"""Wave 9 Neon remediation: trust-gate leaks, stale holds, stale duplicate pointers, deterministic format fixes.

Dry-run by default (SET TRANSACTION READ ONLY, everything rolled back). ``--apply`` writes only the P0 sections and
saves a rollback file first. The P1 sections are inventories for the owner to review and refuse ``--apply``.
No Gemini, embedding, OCR or R2 call is made by any section.

P0 sections (apply after the owner approves the dry-run counts):
  guard         rows with a current HIGH anomaly that are not held (e.g. a "this video" cue with no video) -> held
  release       stale holds (no HIGH, no script hold code) that pair cleanly -> released; the other stale holds
                get an explicit hold code (STUB_QUESTION_TEXT / SUSPECT_PAIRING / NO_ANSWER_SLIDE)
  dup_pointers  RESOLVED rows that still carry duplicate_of_id -> pointer cleared
  formats       bare IMAGE_REVEAL and one-picture CONNECT -> VISUAL_CLUE; letter-grid BUILD puzzles stored as CONNECT
                -> STANDARD_QA; legacy LIST_IT payloads rebuilt from stored slide text and answer notes

P1 sections (report only):
  stepped       rebuild of short / legacy STEPPED_CLUE rows from stored Slide rows
  dup_rescore   POSSIBLE_DUPLICATE pairs re-scored on the stored gemini-embedding-001 vectors
  slide_links   unmapped QUESTION slides whose text sits in a question of the same deck
  collateral    held demo / workshop / pitch / sign-off rows proposed for trash
  video_sources decks of rows held by MEDIA_CUE_NO_MEDIA: can they be re-ingested from SharePoint?

Usage (repo root):
  PYTHONPATH=. python backend/scripts/remediate_wave9.py                       # dry-run, all sections
  PYTHONPATH=. python backend/scripts/remediate_wave9.py --sections guard,release
  PYTHONPATH=. python backend/scripts/remediate_wave9.py --sections guard,release,dup_pointers,formats --apply
  PYTHONPATH=. python backend/scripts/remediate_wave9.py --rollback FILE --apply   # undo an apply
Reports and the rollback file go to --out-dir (default: ~/qshala_wave9, outside the repo).
"""
from __future__ import annotations

import argparse
import copy
import difflib
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

P0_SECTIONS = ("guard", "release", "dup_pointers", "formats")
P1_SECTIONS = ("stepped", "dup_rescore", "slide_links", "collateral", "video_sources")
ACTOR = "script:remediate_wave9"
# Columns saved in the rollback file for every row a P0 section changes.
SNAP_COLS = ("question_text", "answer", "explanation", "options", "question_format", "format_payload", "format_data",
             "question_images", "answer_images", "image_refs", "content_hash", "anomalies_json", "guard_version",
             "format_needs_review", "duplicate_status", "duplicate_of_id", "duplicate_similarity")


def _ensure_env() -> None:
    os.environ.setdefault("REQUIRE_POSTGRES", "1")
    os.environ.setdefault("STARTUP_MAINTENANCE_MODE", "off")
    if os.environ.get("DATABASE_URL"):
        return
    gcloud = "gcloud.cmd" if os.name == "nt" else "gcloud"
    try:
        val = subprocess.check_output([gcloud, "secrets", "versions", "access", "latest", "--secret=DATABASE_URL"],
                                      text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        val = ""
    if not val:
        raise SystemExit("DATABASE_URL is not set and could not be read from gcloud secrets.")
    os.environ["DATABASE_URL"] = val


def _norm(s: Any) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (s or "").lower())).strip() if isinstance(s, str) else ""


def _strs(vals: Any) -> List[str]:
    return [v.strip() for v in (vals or []) if isinstance(v, str) and v.strip()]


def _nums(rng: Any) -> List[int]:
    return [int(n) for n in re.findall(r"\d+", rng or "")]


def _snap(q: Any) -> Dict[str, Any]:
    out = {}
    for c in SNAP_COLS:
        v = getattr(q, c, None)
        out[c] = copy.deepcopy(v) if isinstance(v, (dict, list)) else v
    return out


def _high(q: Any) -> List[str]:
    from backend.app.services.ingestion.anomaly_rules import detect_anomalies

    return [a.code for a in detect_anomalies(q) if a.severity == "HIGH"]


# --------------------------------------------------------------------------------------------- classification

def classify_stale(q: Any, slides_by_doc: Dict[str, Dict[int, Any]], slide_no: Dict[str, int],
                   qtexts_by_doc: Dict[str, List[Tuple[str, str]]]) -> str:
    """Why a stale hold (no HIGH, no script code) should stay held, or 'clean' when it can be released."""
    qt, ans = q.question_text or "", q.answer or ""
    if len(_norm(qt)) < 12:
        return "STUB_QUESTION_TEXT"
    a40 = _norm(ans)[:40]
    if a40 and any(oid != q.id and _norm(t).startswith(a40[:30]) for oid, t in qtexts_by_doc.get(q.document_id, [])):
        return "SUSPECT_PAIRING"
    if ans.strip().endswith("?") or (len(ans) > 160 and re.search(r"\b(which|what|who|name|identify)\b", ans, re.I)):
        return "SUSPECT_PAIRING"
    qn, an = slide_no.get(q.slide_id or ""), slide_no.get(q.answer_slide_id or "")
    if qn is not None and an is not None and an > qn:
        between = [slides_by_doc[q.document_id].get(n) for n in range(qn + 1, an)]
        if any(s is not None and (s.slide_type or "").upper() == "QUESTION" for s in between):
            return "SUSPECT_PAIRING"
    if an is None:
        return "NO_ANSWER_SLIDE"
    return "clean"


# --------------------------------------------------------------------------------------------- format fixes

# HIGH codes a deterministic format fix resolves (SLIDES_MERGED only via the <=3-slide one-picture rule).
FIX_RESOLVES = {"IMAGE_REVEAL_NO_STEPS", "PAYLOAD_NO_EXTRACTION", "IMAGE_FORMAT_NO_IMAGES", "SLIDES_MERGED",
                "LEGACY_CONNECT_4", "FORMAT_PAYLOAD_MISMATCH"}
_LETTER_GRID = re.compile(r"(?:\b[A-Z]\b\s+){10,}")
_ANS_HEAD_SPLIT = re.compile(r"\s+[–—-]\s+|\s*[:(]")


def _similar(a: str, b: str) -> bool:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    if a == b or a.startswith(b) or b.startswith(a):
        return True
    return difflib.SequenceMatcher(None, a.split()[0], b.split()[0]).ratio() >= 0.8 and len(a.split()[0]) >= 4


def rebuild_list_it(q: Any, q_slide: Any, a_slide: Any) -> Optional[Dict[str, Any]]:
    """Legacy LIST_IT (no extraction): options from the question slide, ticks from the answer slide's notes."""
    if q_slide is None or a_slide is None:
        return None
    lines = [ln.strip() for ln in (q_slide.extracted_text or "").splitlines()]
    lines = [ln for ln in lines if ln and not re.fullmatch(r"[|\s]*", ln)]
    if len(lines) < 4:
        return None
    prompt, opts = lines[0], lines[1:]
    note_lines = [ln.strip() for ln in ((a_slide.speaker_notes or "") + "\n" + (a_slide.extracted_text or "")).splitlines()]
    heads = [_ANS_HEAD_SPLIT.split(ln, 1)[0].strip() for ln in note_lines if ln and not ln.lower().startswith("http")]
    correct = {i for i, o in enumerate(opts) for h in heads if _similar(o, h)}
    if len(correct) < 2:
        return None
    options = [{"text": o, "correct": i in correct} for i, o in enumerate(opts)]
    ans = ", ".join(o for i, o in enumerate(opts) if i in correct)
    payload = {"type": "LIST_IT", "prompt": prompt, "timer_seconds": None, "max_picks": len(correct),
               "scoring": {"per_correct": None}, "options": options,
               "extraction": {"confidence": 0.8, "needs_review": False, "route": "accept",
                              "reasons": ["wave 9: rebuilt from stored slide text and the answer slide notes"]}}
    return {"question_text": prompt, "answer": ans, "format_payload": payload, "question_format": "LIST_IT"}


def plan_format_fix(q: Any, slide_by_id: Dict[str, Any]) -> Optional[Tuple[str, Dict[str, Any]]]:
    fmt = q.question_format or ""
    p = q.format_payload if isinstance(q.format_payload, dict) else None
    has_ex = bool(p and isinstance(p.get("extraction"), dict))
    qimgs = _strs(q.question_images)
    ans = (q.answer or "").strip()
    if fmt == "IMAGE_REVEAL" and not has_ex and not (p or {}).get("reveal_steps") and len(qimgs) >= 1 and ans:
        return "image_reveal_to_visual_clue", {"question_format": "VISUAL_CLUE", "format_payload": None}
    if fmt in ("CONNECT", "CONNECT_4") and p is not None:
        items = p.get("items") if isinstance(p.get("items"), list) else []
        item_imgs = [i for i in items if isinstance(i, dict) and i.get("image")]
        if _LETTER_GRID.search(q.question_text or "") and re.search(r"\bBUILD\b", q.question_text or "") and not item_imgs:
            return "letter_grid_to_standard_qa", {"question_format": "STANDARD_QA", "format_payload": None}
        from backend.app.services.ingestion.anomaly_rules import slide_span

        qt = q.question_text or ""
        if (len(items) < 2 and len(qimgs) == 1 and ans and "?" in qt and not re.search(r"\bconnect", qt, re.I)
                and slide_span(q.source_slide_range) <= 3):
            return "one_picture_connect_to_visual_clue", {"question_format": "VISUAL_CLUE", "format_payload": None}
    if fmt == "LIST_IT" and p is not None and not has_ex:
        new = rebuild_list_it(q, slide_by_id.get(q.slide_id or ""), slide_by_id.get(q.answer_slide_id or ""))
        if new:
            return "legacy_list_it_rebuilt", new
        return "legacy_list_it_unrebuildable", {}
    return None


# --------------------------------------------------------------------------------------------- stepped rebuild (P1)

_CLUE_LINE = re.compile(r"^\s*(?:Q?\.?\s*\d+\.?\s*)?Clue\s*[–—:-]?\s*(\d)\b[^\n]*$", re.I | re.M)
_MIN_CLUE_WORDS = 4
_POINTS_LINE = re.compile(r"^\s*[+\-]?\d+\s*/\s*[+\-]?\d+\s*$", re.M)
_STOP_TYPES = {"SECTION_MARKER", "TEAM_INTRO", "RULES", "SCOREBOARD", "TITLE", "ANNOUNCEMENT"}


def _clue_text(t: str) -> str:
    t = _CLUE_LINE.sub("", t or "")
    t = _POINTS_LINE.sub("", t)
    return re.sub(r"\s+", " ", t).strip()


def plan_stepped(q: Any, deck: Dict[int, Any], slide_no: Dict[str, int]) -> Tuple[str, Optional[Dict[str, Any]]]:
    from backend.app.services.ingestion.format_extractors import DEFAULT_LADDER

    start = slide_no.get(q.slide_id or "") or (_nums(q.source_slide_range) or [None])[0]
    if start is None or start not in deck:
        return "no_start_slide", None
    first_label = _CLUE_LINE.search(deck[start].extracted_text or "")
    label_start = start
    if first_label and int(first_label.group(1)) > 1:  # the stored row started mid-series: walk back to clue 1
        for _ in range(int(first_label.group(1)) - 1):
            prev = deck.get(start - 1)
            # only a real clue slide: a question slide with a sentence on it (not a one-word answer read as a question)
            if (prev is None or (prev.slide_type or "").upper() != "QUESTION"
                    or len(_clue_text(prev.extracted_text).split()) < 8):
                break
            start -= 1
        if label_start - start != int(first_label.group(1)) - 1:
            return "clue_1_not_found", None
    clues, n, answer_slide = [], start, None
    while n in deck and len(clues) < 6:
        s = deck[n]
        st = (s.slide_type or "").upper()
        labelled = bool(_CLUE_LINE.search(s.extracted_text or ""))
        if st == "ANSWER_TRANSITION":
            answer_slide = deck.get(n + 1)
            break
        if st in _STOP_TYPES and not labelled:
            break
        if st == "ANSWER" and not labelled:
            answer_slide = s
            break
        clues.append(s)
        n += 1
    texts = [_clue_text(s.extracted_text) for s in clues]
    if len(clues) < 2 or not all(texts):
        return "fewer_than_2_clue_slides", None
    if any(len(t.split()) < _MIN_CLUE_WORDS or re.search(r"\bexample\s+question\b", t, re.I) for t in texts):
        return "a_clue_is_too_short", None
    if answer_slide is None or not (answer_slide.extracted_text or "").strip():
        return "no_answer_slide", None
    paras = [p.strip() for p in re.split(r"\n\s*\n", answer_slide.extracted_text.strip()) if p.strip()]
    answer, expl = paras[0], "\n\n".join(paras[1:])
    if _CLUE_LINE.search(answer):
        return "answer_slide_is_a_clue", None
    ladder = DEFAULT_LADDER
    built = [{"step": i + 1, "text": t, "correct": ladder[i][0] if i < len(ladder) else None,
              "wrong": -ladder[i][1] if i < len(ladder) else None, "images": _strs(s.image_paths)}
             for i, (s, t) in enumerate(zip(clues, texts))]
    payload = {"type": "STEPPED_CLUE", "clues": built, "scoring_ladder_ok": len(built) == 3, "answer": answer,
               "extraction": {"confidence": 0.85, "needs_review": len(built) != 3, "route": "accept" if len(built) == 3 else "review",
                              "reasons": ["wave 9: rebuilt from stored slides (clue slides had been read as answers)"]}}
    return "rebuildable", {
        "question_text": " ".join(f"Clue {c['step']}: {c['text']}" for c in built), "answer": answer,
        "explanation": expl or None, "format_payload": payload, "slide_id": clues[0].id,
        "answer_slide_id": answer_slide.id, "source_slide_range": f"Slide {clues[0].slide_number}-{answer_slide.slide_number}",
    }


# --------------------------------------------------------------------------------------------- main run

def run(db: Any, sections: List[str], apply: bool, out_dir: Path,
        release_ids: Optional[set] = None) -> Dict[str, Any]:
    from sqlalchemy import text
    from sqlalchemy.orm import defer

    from backend.app.models.document import Document, Slide
    from backend.app.models.question import Question
    from backend.app.services.deduplication.deduplicator import Deduplicator
    from backend.app.services.ingestion.anomaly_rules import SCRIPT_HOLD_CODES
    from backend.app.services.ingestion.canonical_gate import (
        canonicalize_question_orm,
        set_format_review,
        stale_hold_reason,
    )
    from backend.app.services.question_meta_service import log_edit
    from backend.app.services.review_queue import trusted_question_clause

    if not apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    db.autoflush = False

    report: Dict[str, Any] = {"apply": apply, "sections": sections}
    rollback: Dict[str, Dict[str, Any]] = {}

    def touch(q: Any) -> None:
        if q.id not in rollback:
            rollback[q.id] = _snap(q)

    questions = db.query(Question).options(defer(Question.embedding)).all()
    by_id = {q.id: q for q in questions}
    trusted = {r[0] for r in db.query(Question.id).filter(trusted_question_clause()).all()}
    docs = {d.id: d for d in db.query(Document).all()}
    slides = db.query(Slide).all()
    slide_by_id = {s.id: s for s in slides}
    slide_no = {s.id: s.slide_number for s in slides}
    slides_by_doc: Dict[str, Dict[int, Any]] = defaultdict(dict)
    for s in slides:
        slides_by_doc[s.document_id][s.slide_number] = s
    qtexts_by_doc: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    for q in questions:
        qtexts_by_doc[q.document_id].append((q.id, q.question_text or ""))
    report["before"] = {"questions": len(questions), "trusted": len(trusted)}

    def row(q: Any, **extra: Any) -> Dict[str, Any]:
        d = docs.get(q.document_id)
        return {"id": q.id, "deck": (d.title if d else "")[:60], "format": q.question_format,
                "question": (q.question_text or "")[:110], "answer": (q.answer or "")[:60], **extra}

    # ---------------------------------------------------------------- P0: guard
    if "guard" in sections:
        hits = []
        for q in questions:
            if q.format_needs_review:
                continue
            codes = _high(q)
            if not codes:
                continue
            touch(q)
            before = _snap(q)
            canonicalize_question_orm(q)
            changed = [c for c in SNAP_COLS if c not in ("anomalies_json", "guard_version", "format_needs_review")
                       and before[c] != getattr(q, c, None)]
            hits.append(row(q, codes=codes, trusted=q.id in trusted, other_fields_changed=changed))
        report["guard"] = {"newly_held": len(hits), "were_trusted": sum(1 for h in hits if h["trusted"]),
                           "by_code": dict(Counter(c for h in hits for c in h["codes"])), "rows": hits}

    # ---------------------------------------------------------------- P0: formats (before release, so fixed rows can release)
    fixed_ids = set()
    if "formats" in sections:
        out = defaultdict(list)
        for q in questions:
            plan = plan_format_fix(q, slide_by_id)
            if not plan:
                continue
            kind, changes = plan
            if not changes:
                out[kind].append(row(q))
                continue
            touch(q)
            before_high = set(_high(q))
            for k, v in changes.items():
                setattr(q, k, v)
            canonicalize_question_orm(q)
            still = _high(q)
            # Release only when every hold the row had is one this fix resolves; converting a format must never be a
            # way around a SLIDES_MERGED or answer hold. Letter-grid puzzles always wait for a person.
            resolvable = before_high <= FIX_RESOLVES and kind != "letter_grid_to_standard_qa"
            listed = release_ids is None or q.id in release_ids
            if q.format_needs_review and resolvable and listed and not still and stale_hold_reason(q, still) is None:
                set_format_review(q, False, reason="wave 9 format fix, no HIGH anomaly left", actor=ACTOR)
            fixed_ids.add(q.id)
            out[kind].append(row(q, new_format=q.question_format, high_before=sorted(before_high), high_after=still,
                                 released=not q.format_needs_review))
        report["formats"] = {k: {"count": len(v), "released": sum(1 for r in v if r.get("released")), "rows": v}
                             for k, v in out.items()}

    # ---------------------------------------------------------------- P0: release stale holds
    if "release" in sections:
        cls_rows = defaultdict(list)
        for q in questions:
            if not q.format_needs_review or q.id in fixed_ids:
                continue
            if q.duplicate_status in ("POSSIBLE_DUPLICATE", "CONFIRMED_DUPLICATE"):
                continue  # held by dedup too; it waits for the duplicate review
            codes = _high(q)
            if stale_hold_reason(q, codes) is not None:
                continue
            c = classify_stale(q, slides_by_doc, slide_no, qtexts_by_doc)
            touch(q)
            if c == "clean" and release_ids is not None and q.id not in release_ids:
                cls_rows["clean_not_in_release_list"].append(row(q))
                continue
            if c == "clean":
                canonicalize_question_orm(q)
                if _high(q):  # canonicalizing exposed a HIGH anomaly: keep it held
                    cls_rows["held_after_canonicalize"].append(row(q))
                    continue
                set_format_review(q, False, reason="wave 9: stale hold, no HIGH anomaly, clean question/answer pair",
                                  actor=ACTOR)
            else:
                codes_now = list(q.anomalies_json or [])
                if c not in codes_now:
                    q.anomalies_json = codes_now + [c]
                    log_edit(db, q.id, "anomalies_json", codes_now, q.anomalies_json, kind="SYSTEM", actor=ACTOR)
            cls_rows[c].append(row(q))
        report["release"] = {k: {"count": len(v), "rows": v} for k, v in cls_rows.items()}
        report["release"]["script_hold_codes_kept"] = dict(Counter(
            c for q in questions if q.format_needs_review for c in (q.anomalies_json or []) if c in SCRIPT_HOLD_CODES))

    # ---------------------------------------------------------------- P0: stale duplicate pointers
    if "dup_pointers" in sections:
        rows_ = []
        for q in questions:
            if q.duplicate_of_id and q.duplicate_status not in ("POSSIBLE_DUPLICATE", "CONFIRMED_DUPLICATE"):
                target = by_id.get(q.duplicate_of_id)
                touch(q)
                rows_.append(row(q, status=q.duplicate_status, pointer=q.duplicate_of_id, target_exists=target is not None,
                                 trusted=q.id in trusted))
                log_edit(db, q.id, "duplicate_of_id", q.duplicate_of_id, None, kind="SYSTEM", actor=ACTOR)
                q.duplicate_of_id = None
        report["dup_pointers"] = {"cleared": len(rows_), "rows": rows_}

    # ---------------------------------------------------------------- P1: stepped rebuild preview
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
            r = row(q)
            if new:
                r.update(new_question=new["question_text"][:160], new_answer=new["answer"][:60],
                         clues=len(new["format_payload"]["clues"]), new_range=new["source_slide_range"])
            out[status].append(r)
        report["stepped"] = {k: {"count": len(v), "rows": v} for k, v in out.items()}

    # ---------------------------------------------------------------- P1: duplicate re-score
    if "dup_rescore" in sections:
        live = {r[0]: r[1] for r in db.execute(text(
            "SELECT q.id, 1 - (q.embedding <=> t.embedding) FROM questions q JOIN questions t ON t.id = q.duplicate_of_id "
            "WHERE q.duplicate_status IN ('POSSIBLE_DUPLICATE','CONFIRMED_DUPLICATE') "
            "AND q.embedding IS NOT NULL AND t.embedding IS NOT NULL")).all()}
        out = defaultdict(list)
        for q in questions:
            if q.duplicate_status not in ("POSSIBLE_DUPLICATE", "CONFIRMED_DUPLICATE"):
                continue
            t = by_id.get(q.duplicate_of_id or "")
            sim = live.get(q.id)
            r = row(q, status=q.duplicate_status, stored_sim=q.duplicate_similarity,
                    live_sim=round(float(sim), 4) if sim is not None else None, target=q.duplicate_of_id,
                    target_question=(t.question_text or "")[:110] if t else None, target_answer=(t.answer or "")[:60] if t else None)
            if q.duplicate_status == "CONFIRMED_DUPLICATE":
                out["confirmed_waiting_for_merge"].append(r)
                continue
            if t is None or sim is None:
                out["no_target_or_vector"].append(r)
                continue
            keep = Deduplicator.is_plausible_semantic_duplicate(q.question_text or "", q.answer or "", t.question_text or "",
                                                                t.answer or "", float(sim), 0.92)
            same = _norm(q.question_text) == _norm(t.question_text) and _norm(q.answer) == _norm(t.answer)
            if same:
                out["near_identical_merge_candidate"].append(r)
            elif keep:
                out["still_a_duplicate_under_current_rule"].append(r)
            else:
                out["would_clear_under_current_rule"].append(r)
        report["dup_rescore"] = {k: {"count": len(v), "rows": v} for k, v in out.items()}

    # ---------------------------------------------------------------- P1: slide links
    if "slide_links" in sections:
        linked = {q.slide_id for q in questions if q.slide_id} | {q.answer_slide_id for q in questions if q.answer_slide_id}
        covered = set()
        for q in questions:
            n = _nums(q.source_slide_range)
            if len(n) >= 2 and n[-1] >= n[0] and n[-1] - n[0] <= 40:
                covered.update((q.document_id, i) for i in range(n[0], n[-1] + 1))
            elif len(n) == 1:
                covered.add((q.document_id, n[0]))
        qs_by_doc = defaultdict(list)
        for q in questions:
            qs_by_doc[q.document_id].append(q)
        out = defaultdict(list)
        for s in slides:
            if (s.slide_type or "").upper() != "QUESTION" or s.id in linked or (s.document_id, s.slide_number) in covered:
                continue
            key = _norm(s.extracted_text)[:40]
            if len(key) <= 25:
                continue
            owners = [q for q in qs_by_doc[s.document_id] if key in _norm(q.question_text)]
            if not owners:
                continue
            q = owners[0]
            n = _nums(q.source_slide_range)
            if len(owners) > 1:
                kind = "text_in_several_questions"
            elif not q.slide_id:
                kind = "set_slide_id"
            elif n and min(abs(s.slide_number - n[0]), abs(s.slide_number - n[-1])) <= 3:
                kind = "extend_slide_range"
            else:
                kind = "same_text_elsewhere_in_deck"
            out[kind].append(row(q, slide=s.slide_number, range=q.source_slide_range))
        report["slide_links"] = {k: {"count": len(v), "rows": v} for k, v in out.items()}

    # ---------------------------------------------------------------- P1: collateral inventory
    if "collateral" in sections:
        coll_codes = {"COLLATERAL_SLIDE", "PROMO_SLIDE", "INSTRUCTION_SLIDE", "PDF_GARBLED_OR_NON_QUESTION"}
        demo_deck = re.compile(r"\b(demo|pitch|showcase|sales|credentials|insight)\b", re.I)
        out = defaultdict(list)
        for q in questions:
            if not q.format_needs_review:
                continue
            codes = set(_high(q))
            d = docs.get(q.document_id)
            title = d.title if d else ""
            if codes & coll_codes:
                out["collateral_code"].append(row(q, codes=sorted(codes)))
            elif demo_deck.search(title or "") and codes & {"SLIDES_MERGED", "ANSWER_EMPTY", "ANSWER_FURNITURE"}:
                out["demo_deck_structural"].append(row(q, codes=sorted(codes)))
        report["collateral"] = {k: {"count": len(v), "decks": dict(Counter(r["deck"] for r in v)), "rows": v}
                                for k, v in out.items()}

    # ---------------------------------------------------------------- P1: video sources
    if "video_sources" in sections:
        per_doc: Dict[str, Dict[str, Any]] = {}
        for q in questions:
            if "MEDIA_CUE_NO_MEDIA" not in _high(q):
                continue
            d = docs.get(q.document_id)
            if d is None:
                continue
            e = per_doc.setdefault(d.id, {
                "document_id": d.id, "deck": (d.title or "")[:60], "source": d.source,
                "has_sharepoint_file_id": bool(d.sharepoint_file_id), "has_blob_url": bool(d.blob_url),
                "slides_with_video": sum(1 for s in slides_by_doc[d.id].values()
                                         if isinstance(s.metadata_json, dict) and (s.metadata_json.get("video_count") or 0) > 0),
                "rows": []})
            e["rows"].append(q.id)
        for e in per_doc.values():
            e["path"] = ("re-ingest from SharePoint" if e["has_sharepoint_file_id"]
                         else "re-ingest from stored blob" if e["has_blob_url"] else "needs the source deck uploaded again")
        report["video_sources"] = {"decks": len(per_doc), "by_path": dict(Counter(e["path"] for e in per_doc.values())),
                                   "rows": sorted(per_doc.values(), key=lambda e: e["path"])}

    report["changed_rows"] = len(rollback)
    if apply:
        stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
        rb = out_dir / f"wave9_rollback_{stamp}.json"
        rb.write_text(json.dumps(rollback, default=str, ensure_ascii=False), encoding="utf-8")
        report["rollback_file"] = str(rb)
        db.flush()
        touched_docs = {by_id[i].document_id for i in rollback if i in by_id}
        from backend.app.services.ingestion.canonical_gate import sync_document_question_count
        for did in touched_docs:
            sync_document_question_count(db, did)
        db.commit()
    else:
        db.rollback()
    after_trusted = {r[0] for r in db.query(Question.id).filter(trusted_question_clause()).all()} if apply else None
    if apply:
        report["after"] = {"trusted": len(after_trusted)}
    return report


def restore(db: Any, path: Path, apply: bool) -> int:
    from sqlalchemy import text

    from backend.app.models.question import Question

    if not apply:
        db.execute(text("SET TRANSACTION READ ONLY"))
    data = json.loads(path.read_text(encoding="utf-8"))
    n = 0
    for qid, cols in data.items():
        q = db.query(Question).filter(Question.id == qid).first()
        if q is None:
            continue
        for c, v in cols.items():
            setattr(q, c, v)
        n += 1
    if apply:
        db.commit()
    else:
        db.rollback()
    return n


def _summary(report: Dict[str, Any]) -> str:
    lines = [f"apply={report['apply']} sections={','.join(report['sections'])} before={report.get('before')}"]
    for sec in P0_SECTIONS + P1_SECTIONS:
        if sec not in report:
            continue
        val = report[sec]
        if isinstance(val, dict):
            brief = {k: (v["count"] if isinstance(v, dict) and "count" in v else v) for k, v in val.items() if k != "rows"}
        else:
            brief = val
        lines.append(f"[{sec}] {json.dumps(brief, default=str, ensure_ascii=False)}")
    lines.append(f"changed_rows={report.get('changed_rows')} after={report.get('after')} rollback={report.get('rollback_file')}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sections", default=",".join(P0_SECTIONS + P1_SECTIONS))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", default=None, help="Restore the rows saved in this rollback file.")
    ap.add_argument("--out-dir", default=str(Path.home() / "qshala_wave9"))
    ap.add_argument("--release-ids", default=None,
                    help="JSON list of question ids: release and formats release only these (the approved list).")
    args = ap.parse_args()
    sections = [s.strip() for s in args.sections.split(",") if s.strip()]
    unknown = [s for s in sections if s not in P0_SECTIONS + P1_SECTIONS]
    if unknown:
        raise SystemExit(f"unknown sections: {unknown}")
    if args.apply and not args.rollback and any(s in P1_SECTIONS for s in sections):
        raise SystemExit("P1 sections are report-only in this wave; run them without --apply.")

    out_dir = Path(args.out_dir)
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
        rel = set(json.loads(Path(args.release_ids).read_text(encoding="utf-8"))) if args.release_ids else None
        if args.apply and ("release" in sections or "formats" in sections) and rel is None:
            raise SystemExit("--apply with the release section needs --release-ids (the list approved from the dry-run).")
        report = run(db, sections, args.apply, out_dir, release_ids=rel)
    finally:
        db.close()
    stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    rp = out_dir / f"wave9_{'apply' if args.apply else 'dryrun'}_{stamp}.json"
    rp.write_text(json.dumps(report, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
    print(_summary(report))
    print(f"full report: {rp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
