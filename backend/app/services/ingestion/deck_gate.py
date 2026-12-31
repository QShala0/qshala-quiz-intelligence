"""Shadow-mode deck quarantine gate (Phase 4).

Evaluates deck-level structural and safety rules after slide extraction and before
question persistence. In shadow mode this records `held_decks` rows with
`status='shadow'` (plus their `held_deck_candidates`) and returns `None` without
modifying extracted questions, slides, or ingestion outcomes.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from backend.app.models.held_deck import HeldDeck, HeldDeckCandidate
from backend.app.services.ingestion.canonical_gate import GUARD_VERSION
from backend.app.services.ingestion.deck_check import DECK_REASON

logger = logging.getLogger(__name__)

GATE_VERSION = "shadow-v1"

PPTX_EXTENSIONS = {".pptx", ".ppt"}
NOT_A_QUIZ_THRESHOLD = 0.15
NO_YIELD_MIN_SLIDES = 12
YIELD_GAP_MIN_Q_SLIDES = 10
YIELD_GAP_LOW_RATIO = 0.6
YIELD_GAP_HIGH_RATIO = 1.5

# Priority order when multiple rules trigger on the same deck.
RULE_PRIORITY = (
    "SECRET_IN_DECK",
    "NOT_A_QUIZ",
    "NO_YIELD",
    "BULK_FAULT",
    "YIELD_GAP",
)

# High-precision credential assignment patterns; deliberately never matches bare "pass"
# (quiz scoring slides routinely say "+10 for a pass" or "Direct / Pass").
_PASSWORD_ASSIGN_RE = re.compile(
    r"(?:^|[\s;|,(])(?:login\s+)?(?:password|passwd|pwd|passcode)\s*[:=\-]\s*([^\s,;|)]{3,})",
    re.IGNORECASE | re.MULTILINE,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CRED_CONTEXT_RE = re.compile(
    r"\b(?:login|sign[\s\-]*in|password|passwd|pwd|passcode|credentials?|username|user[\s\-]*id)\b",
    re.IGNORECASE,
)
_CRED_LABEL_RE = re.compile(
    r"(?:^|[\s;|,(])(?:username|user[\s\-]*id|login(?:\s*id)?|account(?:\s*id)?)\s*[:=\-]\s*\S+",
    re.IGNORECASE | re.MULTILINE,
)
_CREDENTIALS_HEADER_RE = re.compile(r"\bcredentials?\s*[:=\-]", re.IGNORECASE)
_LOGIN_WORD_RE = re.compile(r"\b(?:login|sign[\s\-]*in)\b", re.IGNORECASE)


@dataclass(frozen=True)
class GateEvaluation:
    """Pure evaluation output of the deck gate."""

    triggered: bool
    reason_code: Optional[str]
    reason_text: str
    reasons: List[Tuple[str, str]] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)


def _slide_text_blob(slide: Dict[str, Any]) -> str:
    parts: List[str] = []
    for key in ("title", "extracted_text", "raw_text", "speaker_notes"):
        val = slide.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val)
    for sh in slide.get("shapes") or []:
        t = sh.get("text") if isinstance(sh, dict) else None
        if isinstance(t, str) and t.strip():
            parts.append(t)
    return "\n".join(parts)


def slide_has_secret(slide: Dict[str, Any]) -> bool:
    """Return True if raw text on a single slide looks like embedded login credentials."""
    blob = _slide_text_blob(slide)
    if not blob:
        return False
    if _PASSWORD_ASSIGN_RE.search(blob):
        return True
    if _EMAIL_RE.search(blob) and (_CRED_CONTEXT_RE.search(blob) or _CRED_LABEL_RE.search(blob)):
        return True
    if _CREDENTIALS_HEADER_RE.search(blob) and _LOGIN_WORD_RE.search(blob):
        return True
    return False


def _count_round_headers(slides: Sequence[Dict[str, Any]], analysis: Any = None) -> int:
    roles = getattr(analysis, "roles", None) if analysis is not None else None
    count = 0
    for slide in slides:
        stype = (slide.get("slide_type") or "").strip().upper()
        sn = slide.get("slide_number")
        role_name = None
        if roles is not None and sn is not None:
            try:
                role_obj = roles.get(int(sn))
                role_name = getattr(role_obj, "role", None)
            except (TypeError, ValueError):
                role_name = None
        if role_name == "ROUND_HEADER" or stype == "ROUND_HEADER":
            count += 1
        elif roles is None and stype == "SECTION_MARKER":
            count += 1
    return count


def compute_quiz_score(slides: Sequence[Dict[str, Any]], analysis: Any = None) -> float:
    """Compute 0.5*(QUESTION/total) + 0.3*(ANSWER/total) + 0.2*(1 if ROUND_HEADER >= 2 else 0)."""
    total = len(slides)
    if total == 0:
        return 0.0
    q_slides = sum(1 for s in slides if (s.get("slide_type") or "").strip().upper() == "QUESTION")
    a_slides = sum(1 for s in slides if (s.get("slide_type") or "").strip().upper() == "ANSWER")
    round_headers = _count_round_headers(slides, analysis=analysis)
    return (
        0.5 * (q_slides / total)
        + 0.3 * (a_slides / total)
        + (0.2 if round_headers >= 2 else 0.0)
    )


def evaluate_deck_gate(
    *,
    filename: str,
    slides: Sequence[Dict[str, Any]],
    extracted_questions: Sequence[Dict[str, Any]],
    deck_check: Optional[Dict[str, Any]] = None,
    analysis: Any = None,
) -> GateEvaluation:
    """Evaluate Phase 4 deck gate rules purely in memory.

    Rules evaluated:
      - SECRET_IN_DECK: credential pattern hit on any slide (1 hit enough).
      - NOT_A_QUIZ: PPTX only; quiz_score < 0.15.
      - NO_YIELD: extracted == 0 and slide_count >= 12.
      - BULK_FAULT: adopted directly from PR #114 `deck_check["whole_deck_held"]`.
      - YIELD_GAP: (extracted / QUESTION slides) <= 0.6 or >= 1.5 when QUESTION slides >= 10.

    NO_ANSWER_LAYER is intentionally excluded: it overlaps with PR #114's per-question
    `deck_check` (both can fire on the same deck) and PR #114 takes precedence.
    """
    ext = os.path.splitext(filename or "")[1].lower()
    slide_count = len(slides)
    extracted_count = len(extracted_questions)
    q_slides = sum(1 for s in slides if (s.get("slide_type") or "").strip().upper() == "QUESTION")
    a_slides = sum(1 for s in slides if (s.get("slide_type") or "").strip().upper() == "ANSWER")
    round_headers = _count_round_headers(slides, analysis=analysis)
    quiz_score = compute_quiz_score(slides, analysis=analysis)

    by_code: Dict[str, str] = {}

    secret_slides = [
        str(s.get("slide_number") if s.get("slide_number") is not None else idx + 1)
        for idx, s in enumerate(slides)
        if slide_has_secret(s)
    ]
    if secret_slides:
        # Never store or log matched credential strings or email addresses.
        by_code["SECRET_IN_DECK"] = (
            f"Credential pattern detected on slide(s): {', '.join(secret_slides[:10])}"
        )

    if ext in PPTX_EXTENSIONS and quiz_score < NOT_A_QUIZ_THRESHOLD:
        by_code["NOT_A_QUIZ"] = (
            f"Low quiz score {quiz_score:.3f} < {NOT_A_QUIZ_THRESHOLD:.2f} "
            f"(questions={q_slides}, answers={a_slides}, round_headers={round_headers}, slides={slide_count})"
        )

    if extracted_count == 0 and slide_count >= NO_YIELD_MIN_SLIDES:
        by_code["NO_YIELD"] = (
            f"Zero questions extracted across {slide_count} slides (>= {NO_YIELD_MIN_SLIDES})"
        )

    if isinstance(deck_check, dict) and deck_check.get("whole_deck_held"):
        by_code["BULK_FAULT"] = (
            f"{DECK_REASON} "
            f"(questions={deck_check.get('questions', 0)}, "
            f"without_answer={deck_check.get('questions_without_answer', 0)}, "
            f"unpaired_markers={len(deck_check.get('answer_slides_without_question') or [])}, "
            f"held={deck_check.get('held', 0)})"
        )

    yield_ratio: Optional[float] = (extracted_count / q_slides) if q_slides > 0 else None
    if q_slides >= YIELD_GAP_MIN_Q_SLIDES and yield_ratio is not None:
        if yield_ratio <= YIELD_GAP_LOW_RATIO or yield_ratio >= YIELD_GAP_HIGH_RATIO:
            by_code["YIELD_GAP"] = (
                f"Extraction yield ratio {yield_ratio:.2f} ({extracted_count}/{q_slides} QUESTION slides) "
                f"outside ({YIELD_GAP_LOW_RATIO:.1f}, {YIELD_GAP_HIGH_RATIO:.1f})"
            )

    ordered: List[Tuple[str, str]] = [
        (code, by_code[code]) for code in RULE_PRIORITY if code in by_code
    ]
    metrics = {
        "slide_count": slide_count,
        "extracted_count": extracted_count,
        "question_slides": q_slides,
        "answer_slides": a_slides,
        "round_header_slides": round_headers,
        "quiz_score": round(quiz_score, 4),
        "yield_ratio": round(yield_ratio, 4) if yield_ratio is not None else None,
        "triggered_codes": [code for code, _ in ordered],
    }

    if not ordered:
        return GateEvaluation(
            triggered=False,
            reason_code=None,
            reason_text="",
            reasons=[],
            metrics=metrics,
        )

    primary_code = ordered[0][0]
    reason_text = (
        ordered[0][1]
        if len(ordered) == 1
        else "; ".join(f"[{code}] {msg}" for code, msg in ordered)
    )
    return GateEvaluation(
        triggered=True,
        reason_code=primary_code,
        reason_text=reason_text,
        reasons=ordered,
        metrics=metrics,
    )


def _safe_candidate_payload(q: Dict[str, Any]) -> Dict[str, Any]:
    fmt = q.get("question_format") or q.get("question_type") or "STANDARD_QA"
    return {
        "question_format": fmt,
        "question_type": q.get("question_type") or "SLIDE_QA",
        "options": q.get("options"),
        "explanation": q.get("explanation"),
        "topic": q.get("primary_topic") or q.get("topic") or "General Knowledge",
        "subtopic": q.get("subtopic"),
        "topics": list(q.get("topics") or []),
        "tags": list(q.get("tags") or []),
        "format_payload": q.get("format_payload"),
        "play_mode": q.get("play_mode"),
        "round_type": q.get("round_type"),
        "slot": q.get("slot") or "LIVE",
        "topic_label": q.get("topic_label"),
        "question_images": list(q.get("question_images") or []),
        "answer_images": list(q.get("answer_images") or []),
        "audio_refs": list(q.get("audio_refs") or []),
        "question_audio": list(q.get("question_audio") or []),
        "answer_audio": list(q.get("answer_audio") or []),
        "video_refs": list(q.get("video_refs") or []),
        "question_videos": list(q.get("question_videos") or []),
        "answer_videos": list(q.get("answer_videos") or []),
        "visual_clues": q.get("visual_clues"),
        "audio_transcript": q.get("audio_transcript"),
        "video_transcript": q.get("video_transcript"),
        "raw_media_refs": list(q.get("raw_media_refs") or []),
        "anomalies": list(q.get("anomalies_json") or q.get("anomalies") or []),
    }


def _sha256_file(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            buf = f.read(chunk)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _resolve_sha256(doc: Any, source_path: Optional[str], explicit_sha: Optional[str]) -> str:
    cand = (explicit_sha or getattr(doc, "file_sha256", None) or "").strip()
    if cand:
        return cand[:64]
    if source_path and os.path.exists(source_path):
        try:
            return _sha256_file(source_path)[:64]
        except Exception:
            pass
    doc_id = str(getattr(doc, "id", "") or getattr(doc, "filename", "") or "unknown")
    return hashlib.sha256(doc_id.encode("utf-8")).hexdigest()[:64]


def record_shadow_hold(
    db: Session,
    *,
    doc: Any,
    slides: Sequence[Dict[str, Any]],
    extracted_questions: Sequence[Dict[str, Any]],
    evaluation: GateEvaluation,
    source_path: Optional[str] = None,
    source_sha256: Optional[str] = None,
    r2: Any = None,
) -> Optional[HeldDeck]:
    """Persist a `status='shadow'` row in `held_decks` + `held_deck_candidates`."""
    if not evaluation.triggered or not evaluation.reason_code:
        return None

    filename = str(getattr(doc, "filename", None) or "deck.pptx")[:255]
    sha = _resolve_sha256(doc, source_path, source_sha256)

    quarantine_key: Optional[str] = None
    if source_path and os.path.exists(source_path):
        try:
            from backend.app.services.held_decks_service import pin_deck_to_quarantine
            from backend.app.services.storage.r2_storage import get_r2_service

            svc = r2 if r2 is not None else get_r2_service()
            if svc is not None and getattr(svc, "is_configured", False):
                quarantine_key = pin_deck_to_quarantine(
                    sha,
                    filename,
                    file_path=source_path,
                    r2=svc,
                )
        except Exception as pin_err:
            logger.warning("shadow gate could not pin quarantine source for doc=%s: %s", getattr(doc, "id", None), type(pin_err).__name__)

    now = datetime.now(timezone.utc)
    held_deck = HeldDeck(
        filename=filename,
        source_sha256=sha,
        quarantine_r2_key=quarantine_key,
        parser_version=GUARD_VERSION,
        gate_version=GATE_VERSION,
        reason_code=evaluation.reason_code[:64],
        reason_text=evaluation.reason_text,
        slide_count=len(slides),
        candidate_count=len(extracted_questions),
        status="shadow",
        document_id=getattr(doc, "id", None),
        held_at=now,
    )
    db.add(held_deck)
    db.flush()

    for idx, q in enumerate(extracted_questions):
        ans = (q.get("answer") or "").strip()
        faults = [str(c) for c in (q.get("anomalies_json") or [])]
        db.add(
            HeldDeckCandidate(
                held_deck_id=held_deck.id,
                position=idx,
                slide_range=(q.get("source_slide_range") or None),
                question_text=q.get("question_text") or "",
                answer_text=ans,
                payload=_safe_candidate_payload(q),
                fault_codes=faults,
                salvageable=bool(ans),
            )
        )

    db.flush()
    return held_deck


def run_shadow_gate(
    db: Session,
    *,
    doc: Any,
    slides: Sequence[Dict[str, Any]],
    extracted_questions: Sequence[Dict[str, Any]],
    deck_check: Optional[Dict[str, Any]] = None,
    analysis: Any = None,
    source_path: Optional[str] = None,
    source_sha256: Optional[str] = None,
    r2: Any = None,
) -> None:
    """Evaluate and record a shadow hold without affecting or returning to the caller.

    Runs inside a nested savepoint so any storage or schema issue rolls back only
    the shadow write and never interferes with normal deck ingestion.
    """
    try:
        evaluation = evaluate_deck_gate(
            filename=str(getattr(doc, "filename", None) or ""),
            slides=slides,
            extracted_questions=extracted_questions,
            deck_check=deck_check,
            analysis=analysis,
        )
        if not evaluation.triggered:
            return None
        with db.begin_nested():
            record_shadow_hold(
                db,
                doc=doc,
                slides=slides,
                extracted_questions=extracted_questions,
                evaluation=evaluation,
                source_path=source_path,
                source_sha256=source_sha256,
                r2=r2,
            )
    except Exception as exc:
        logger.warning(
            "shadow deck gate skipped safely for doc=%s: %s",
            getattr(doc, "id", None),
            type(exc).__name__,
        )
    return None
