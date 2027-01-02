"""What one question cannot show: does the deck as a whole look right?

Run at the end of extraction, before anything is saved:
  1. second copies of a question inside the deck are dropped (`drop_copies`);
  2. "Answer" slides are counted against the questions that use them (`check_deck`). A question next to an "Answer" slide that
     found no question is held, because it is the likeliest one to be paired wrongly. The whole deck is held only when most of
     it went wrong. The counts always go into the upload report.

Measured on 279 stored decks: holding a deck for any difference would stop 196 decks for few errors, so it only reports them.

Pure Python on dicts: no database, no network, no AI.
"""
from __future__ import annotations

import difflib
import re
from typing import Any, Dict, List, Optional, Tuple

NEAR = 3                 # slides on each side of an unused "Answer" slide
DECK_BAD_SHARE = 0.5     # more than half of the deck's questions have a problem
DECK_MIN_QUESTIONS = 4   # below this a share says nothing

NEAR_REASON = "an \"Answer\" slide next to this question has no question of its own: check the pairing"
DECK_REASON = "most of this deck could not be read safely: check every question"


def _norm(text: Any) -> str:
    return re.sub(r"[\W_]+", " ", str(text or "").lower()).strip()


def _range(q: Dict[str, Any]) -> Tuple[int, int]:
    n = [int(x) for x in re.findall(r"\d+", str(q.get("source_slide_range") or ""))]
    return (n[0], n[-1]) if n else (0, -1)


def is_held(q: Dict[str, Any]) -> bool:
    payload = q.get("format_payload")
    extraction = payload.get("extraction") if isinstance(payload, dict) else None
    return bool(q.get("format_needs_review") or (q.get("_ingest") or {}).get("needs_review")
                or (isinstance(extraction, dict) and extraction.get("needs_review")))


def hold(q: Dict[str, Any], reason: str) -> None:
    """Send a question to review in every place the later steps look at, with the reason the reviewer reads."""
    ingest = q.setdefault("_ingest", {})
    ingest["needs_review"] = True
    ingest.setdefault("reasons", []).append(reason)
    payload = q.get("format_payload")
    if isinstance(payload, dict):
        extraction = payload.setdefault("extraction", {})
        extraction["needs_review"] = True
        extraction["route"] = "review"
        if reason not in extraction.setdefault("reasons", []):
            extraction["reasons"].append(reason)
    q["format_needs_review"] = True
    if not q.get("review_reason"):
        q["review_reason"] = reason


def _media_count(q: Dict[str, Any]) -> int:
    return sum(len(q.get(c) or []) for c in ("question_images", "question_videos", "question_audio"))


def _same_question(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    if a.get("question_format") == "LVC" or b.get("question_format") == "LVC":
        return False
    if not _norm(a.get("answer")) or _norm(a.get("answer")) != _norm(b.get("answer")):
        return False
    ta, tb = _norm(a.get("question_text")), _norm(b.get("question_text"))
    (la, ha), (lb, hb) = _range(a), _range(b)
    if la <= hb and lb <= ha and ha >= la and hb >= lb:           # read twice from the same slides
        return difflib.SequenceMatcher(None, ta, tb, autojunk=False).ratio() >= 0.8
    # shown twice in the deck; a short prompt ("What connects these?") says too little to tell
    return ta == tb and len(ta.split()) >= 6 and _media_count(a) == _media_count(b)


def drop_copies(questions: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """(questions without second copies, slide ranges of the dropped ones). The copy that is not held and has more media stays."""
    by_answer: Dict[str, List[int]] = {}
    dropped: set = set()
    better = lambda i: (not is_held(questions[i]), _media_count(questions[i]), len(questions[i].get("question_text") or ""), -i)
    for i, q in enumerate(questions):
        for j in by_answer.setdefault(_norm(q.get("answer")), []):
            if j not in dropped and i not in dropped and _same_question(questions[j], q):
                dropped.add(min(i, j, key=better))
        by_answer[_norm(q.get("answer"))].append(i)
    return ([q for i, q in enumerate(questions) if i not in dropped],
            [str(questions[i].get("source_slide_range") or "") for i in sorted(dropped)])


def check_deck(analysis: Any, questions: List[Dict[str, Any]], unused_slides: List[Dict[str, Any]],
               copies: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """Count "Answer" slides against questions, hold what looks unsafe, and return the summary for the upload report."""
    if analysis is None:
        return None
    from backend.app.services.ingestion.slide_roles import ANSWER_MARKER

    markers = [n for n, r in sorted(analysis.roles.items()) if r.role == ANSWER_MARKER]
    ranges = [_range(q) for q in questions]
    unpaired = [n for n in markers if not any(lo <= n <= hi for lo, hi in ranges)
                and not any(u.marker_slide == n for u in analysis.units)]
    # "Answers!" right in front of a written round's repeated questions belongs to the pairs that follow it
    unpaired = [n for n in unpaired if not any(lo == n + 1 for lo, _ in ranges)]

    near = 0
    for q, (lo, hi) in zip(questions, ranges):
        if not is_held(q) and any(lo - NEAR <= n <= hi + NEAR for n in unpaired):
            hold(q, NEAR_REASON)
            near += 1

    no_answer = sum(1 for q in questions if not _norm(q.get("answer")))
    left_out = sum(1 for u in unused_slides if u.get("looks_like_question"))
    total = len(questions) + len(unpaired) + left_out
    all_held = len(questions) >= 2 and all(is_held(q) for q in questions)
    all_unanswered = len(questions) >= 2 and no_answer == len(questions)
    whole = (
        all_unanswered
        or all_held
        or (len(questions) >= DECK_MIN_QUESTIONS and (len(unpaired) + no_answer + left_out) / total > DECK_BAD_SHARE)
    )
    if whole:
        for q in questions:
            if not is_held(q):
                hold(q, DECK_REASON)
    return {"answer_slides": len(markers), "answer_slides_without_question": unpaired, "questions": len(questions),
            "questions_without_answer": no_answer, "held": sum(1 for q in questions if is_held(q)), "held_near": near,
            "whole_deck_held": whole, "copies_dropped": len(copies or []), "copy_slides": list(copies or [])}


def hold_missing_media(questions: List[Dict[str, Any]], failed_files: List[str]) -> List[Dict[str, Any]]:
    """Hold questions that point at a file that did not reach storage. Returns [{question_text, files}] for the report."""
    failed = set(failed_files or [])
    out = []
    if not failed:
        return out
    for q in questions:
        urls = [u for c in ("question_images", "answer_images", "question_videos", "answer_videos", "question_audio", "answer_audio")
                for u in q.get(c) or [] if isinstance(u, str)]
        missing = sorted({u.rsplit("/", 1)[-1] for u in urls} & failed)
        if missing:
            hold(q, "a picture or clip could not be saved: " + ", ".join(missing[:3]))
            out.append({"question_text": (q.get("question_text") or "")[:160], "files": missing})
    return out
