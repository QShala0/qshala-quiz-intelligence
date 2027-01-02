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

from backend.app.models.held_deck import OPEN_HELD_DECK_STATUSES, HeldDeck, HeldDeckCandidate
from backend.app.services.ingestion.canonical_gate import GUARD_VERSION
from backend.app.services.ingestion.deck_check import DECK_REASON

logger = logging.getLogger(__name__)

GATE_VERSION = "gate-v1"

NEAR_ZERO_YIELD_MAX_QUESTIONS = 2
NEAR_ZERO_YIELD_MIN_SLIDES = 12
YIELD_GAP_MIN_Q_SLIDES = 10
YIELD_GAP_LOW_RATIO = 0.6
YIELD_GAP_HIGH_RATIO = 1.5

# Priority order when multiple rules trigger on the same deck.
RULE_PRIORITY = (
    "SECRET_IN_DECK",
    "ZERO_QUESTIONS",
    "NEAR_ZERO_YIELD",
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


class DeckGateError(RuntimeError):
    """Hold mode could not check the deck or save its hold, so the deck must not be ingested."""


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
    """Return True if raw text on a single slide looks like embedded login credentials, or did before redaction."""
    if slide.get("credentials_redacted"):
        return True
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


def redact_secret_slides(slides: Sequence[Dict[str, Any]], known: Sequence[Any] = ()) -> List[int]:
    """Blank every slide that carries login credentials, in place, and return their numbers.

    Runs in every gate mode, before anything is stored, logged or sent to an AI model: whether a deck is blocked must
    not decide whether its passwords are kept. The whole slide goes (text, notes, shapes, pictures), because a
    credential can sit in any of them. `known` adds slides found by the pre-parser. The flag left on the slide keeps
    SECRET_IN_DECK firing afterwards.
    """
    flagged = {str(n) for n in known}
    numbers: List[int] = []
    for idx, slide in enumerate(slides):
        number = slide.get("slide_number") if slide.get("slide_number") is not None else idx + 1
        if str(number) not in flagged and not slide_has_secret(slide):
            continue
        for key, value in list(slide.items()):
            if key in ("slide_number", "hidden", "metadata_json"):
                continue
            if isinstance(value, bool):
                slide[key] = False
            elif isinstance(value, str):
                slide[key] = ""
            elif isinstance(value, (list, tuple)):
                slide[key] = []
            elif isinstance(value, dict):
                slide[key] = {}
        slide["title"] = f"Slide {number}"
        slide["credentials_redacted"] = True
        slide["metadata_json"] = {**(slide.get("metadata_json") or {}), "image_count": 0, "credentials_redacted": True}
        numbers.append(number)
    return numbers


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
      - NEAR_ZERO_YIELD: extracted <= 2 and slide_count >= 12.
      - BULK_FAULT: adopted directly from PR #114 `deck_check["whole_deck_held"]`.
      - YIELD_GAP: (extracted / QUESTION slides) <= 0.6 or >= 1.5 when QUESTION slides >= 10.

    NO_ANSWER_LAYER is intentionally excluded (overlaps PR #114's per-question `deck_check`),
    and NOT_A_QUIZ (`quiz_score`) was dropped because its scores interleaved pitch decks and quizzes.
    """
    slide_count = len(slides)
    extracted_count = len(extracted_questions)
    q_slides = sum(1 for s in slides if (s.get("slide_type") or "").strip().upper() == "QUESTION")
    a_slides = sum(1 for s in slides if (s.get("slide_type") or "").strip().upper() == "ANSWER")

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

    if extracted_count == 0 and slide_count >= 1:
        if slide_count >= NEAR_ZERO_YIELD_MIN_SLIDES:
            by_code["NEAR_ZERO_YIELD"] = f"0 questions extracted from {slide_count} slides"
        else:
            by_code["ZERO_QUESTIONS"] = f"0 questions extracted from {slide_count} slides"
    elif extracted_count <= NEAR_ZERO_YIELD_MAX_QUESTIONS and slide_count >= NEAR_ZERO_YIELD_MIN_SLIDES:
        q_word = "question" if extracted_count == 1 else "questions"
        by_code["NEAR_ZERO_YIELD"] = (
            f"{extracted_count} {q_word} extracted from {slide_count} slides"
        )

    if isinstance(deck_check, dict) and deck_check.get("whole_deck_held"):
        by_code["BULK_FAULT"] = (
            f"{DECK_REASON} "
            f"(questions={deck_check.get('questions', 0)}, "
            f"without_answer={deck_check.get('questions_without_answer', 0)}, "
            f"unpaired_markers={len(deck_check.get('answer_slides_without_question') or [])}, "
            f"held={deck_check.get('held', 0)})"
        )
    elif extracted_count and not any((q.get("answer") or "").strip() for q in extracted_questions):
        # deck_check needs two questions before it judges a whole deck; a deck whose only question has no answer
        # has nothing usable in it either.
        by_code["BULK_FAULT"] = f"None of the {extracted_count} extracted question(s) has an answer"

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


_REASON_SPLIT_RE = re.compile(r"(?:^|; )\[([A-Z_]+)\] ")


def _hold_facts(code: str, text: str) -> Dict[str, Any]:
    """The numbers inside a stored reason text, plus the limits they were compared with. Reads the texts written by
    evaluate_deck_gate and the pre-parser, so decks held before this existed are explained too."""
    if code in ("NEAR_ZERO_YIELD", "ZERO_QUESTIONS"):
        m = re.search(r"(\d+) questions? extracted from (\d+) slides", text)
        return {"found": int(m[1]), "slides": int(m[2]),
                "minimum": NEAR_ZERO_YIELD_MAX_QUESTIONS + 1 if code == "NEAR_ZERO_YIELD" else 1,
                "from_slides": NEAR_ZERO_YIELD_MIN_SLIDES} if m else {}
    if code == "YIELD_GAP":
        m = re.search(r"\((\d+)/(\d+) QUESTION slides\)", text)
        if not m:
            return {}
        found, q_slides = int(m[1]), int(m[2])
        passing = [n for n in range(2 * q_slides + 1) if YIELD_GAP_LOW_RATIO < n / q_slides < YIELD_GAP_HIGH_RATIO]
        return {"found": found, "question_slides": q_slides, "minimum": passing[0], "maximum": passing[-1]} if passing else {}
    if code == "BULK_FAULT":
        counts = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", text)}
        if counts:
            return {"found": counts.get("questions", 0), "without_answer": counts.get("without_answer", 0),
                    "unpaired_answers": counts.get("unpaired_markers", 0), "flagged": counts.get("held", 0)}
        m = re.search(r"None of the (\d+) extracted", text)
        n = int(m[1]) if m else 0
        return {"found": n, "without_answer": n, "unpaired_answers": 0, "flagged": n} if m else {}
    if code == "SECRET_IN_DECK":
        return {"slides_with_login": re.findall(r"\d+", text.partition("slide(s):")[2])}
    if code in ("PREFLIGHT_NON_QUIZ_PDF", "CORRUPT_OR_EMPTY"):
        m = re.search(r"\(([^()]+)\)\s*$", text)
        return {"detail": m[1]} if m else {}
    return {}


def hold_reasons(reason_code: str, reason_text: str) -> List[Dict[str, Any]]:
    """Split a stored hold into its rules: [{code, text, facts}], the deciding rule first."""
    parts = _REASON_SPLIT_RE.split(reason_text or "")
    pairs = list(zip(parts[1::2], parts[2::2])) or [(reason_code or "", reason_text or "")]
    return [{"code": code, "text": text, "facts": _hold_facts(code, text)} for code, text in pairs]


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


def candidate_values(q: Dict[str, Any], position: int) -> Dict[str, Any]:
    """Column values of the candidate row for one extracted question (used when holding and when re-running)."""
    ans = (q.get("answer") or "").strip()
    return {
        "position": position,
        "slide_range": q.get("source_slide_range") or None,
        "question_text": q.get("question_text") or "",
        "answer_text": ans,
        "payload": _safe_candidate_payload(q),
        "fault_codes": [str(c) for c in (q.get("anomalies_json") or [])],
        "salvageable": bool(ans),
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


def record_held_deck(
    db: Session,
    *,
    doc: Any,
    slides: Sequence[Dict[str, Any]],
    extracted_questions: Sequence[Dict[str, Any]],
    evaluation: GateEvaluation,
    status: str = "held",
    source_path: Optional[str] = None,
    source_sha256: Optional[str] = None,
    r2: Any = None,
) -> Optional[HeldDeck]:
    """Persist a `held_decks` + `held_deck_candidates` record with `status` (`'held'` or `'shadow'`)."""
    if not evaluation.triggered or not evaluation.reason_code:
        return None

    clean_status = "shadow" if status == "shadow" else "held"
    if any(code == "SECRET_IN_DECK" for code, _ in evaluation.reasons) or evaluation.reason_code == "SECRET_IN_DECK":
        # A candidate can carry the credential in any text field, so a deck with a secret stores none of them
        # (the pre-parser path has none either). The pinned source deck stays available for review.
        extracted_questions = []
    filename = str(getattr(doc, "filename", None) or "deck.pptx")[:255]
    sha = _resolve_sha256(doc, source_path, source_sha256)

    quarantine_key: Optional[str] = None
    doc_id = getattr(doc, "id", None)
    has_local_file = bool(source_path and os.path.exists(source_path))
    if has_local_file or doc_id:
        try:
            from backend.app.services.held_decks_service import pin_deck_to_quarantine
            from backend.app.services.storage.r2_storage import get_r2_service

            svc = r2 if r2 is not None else get_r2_service()
            if svc is not None and getattr(svc, "is_configured", False):
                if has_local_file:
                    quarantine_key = pin_deck_to_quarantine(
                        sha,
                        filename,
                        file_path=source_path,
                        r2=svc,
                    )
                elif doc_id:
                    ext = os.path.splitext(filename or "")[1].lower() or ".pptx"
                    fallback_raw_key = f"raw-uploads/{doc_id}{ext}"
                    if svc.object_exists(fallback_raw_key):
                        quarantine_key = pin_deck_to_quarantine(
                            sha,
                            filename,
                            source_r2_key=fallback_raw_key,
                            r2=svc,
                        )
        except Exception as pin_err:
            logger.warning("deck gate could not pin quarantine source for doc=%s: %s", doc_id, type(pin_err).__name__)

    now = datetime.now(timezone.utc)
    if clean_status == "held":
        prior_holds = (
            db.query(HeldDeck)
            .filter(HeldDeck.source_sha256 == sha, HeldDeck.status.in_(OPEN_HELD_DECK_STATUSES))
            .all()
        )
        for prior in prior_holds:
            prior.status = "resolved_deleted"
            prior.resolved_at = now
            prior.resolution = "Superseded by newer upload of same file"

    elif doc_id:
        # Shadow mode carries on after the pre-parser, so the deck gate can record the same deck again: keep the latest.
        for earlier in db.query(HeldDeck).filter(HeldDeck.document_id == doc_id, HeldDeck.status == "shadow").all():
            db.delete(earlier)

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
        status=clean_status,
        document_id=getattr(doc, "id", None),
        held_at=now,
    )
    db.add(held_deck)
    db.flush()

    for idx, q in enumerate(extracted_questions):
        db.add(HeldDeckCandidate(held_deck_id=held_deck.id, **candidate_values(q, idx)))

    db.flush()
    return held_deck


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
    """Backwards-compatible wrapper that records a `status='shadow'` held deck row."""
    return record_held_deck(
        db,
        doc=doc,
        slides=slides,
        extracted_questions=extracted_questions,
        evaluation=evaluation,
        status="shadow",
        source_path=source_path,
        source_sha256=source_sha256,
        r2=r2,
    )


def run_deck_gate(
    db: Session,
    *,
    doc: Any,
    slides: Sequence[Dict[str, Any]],
    extracted_questions: Sequence[Dict[str, Any]],
    deck_check: Optional[Dict[str, Any]] = None,
    analysis: Any = None,
    evaluation: Optional[GateEvaluation] = None,
    source_path: Optional[str] = None,
    source_sha256: Optional[str] = None,
    r2: Any = None,
    mode: Optional[str] = None,
) -> Optional[HeldDeck]:
    """Evaluate and apply the deck gate (`hold` | `shadow` | `off`).

    Returns the persisted `HeldDeck` when `mode == 'hold'` and triggered; returns `None` when
    clean, in `'shadow'` mode (recorded in a savepoint), or when `'off'`.

    Raises `DeckGateError` in hold mode when the check or the save fails: ingesting a deck that should have been
    held (possibly with credentials in it) is worse than a failed upload, which can be retried.
    """
    from backend.app.config import settings

    effective_mode = (mode or getattr(settings, "DECK_GATE_MODE", "hold") or "hold").strip().lower()
    if effective_mode == "off":
        return None
    if effective_mode not in ("hold", "shadow"):
        effective_mode = "hold"

    try:
        ev = evaluation or evaluate_deck_gate(
            filename=str(getattr(doc, "filename", None) or ""),
            slides=slides,
            extracted_questions=extracted_questions,
            deck_check=deck_check,
            analysis=analysis,
        )
        if not ev.triggered:
            return None
        with db.begin_nested():
            held = record_held_deck(
                db,
                doc=doc,
                slides=slides,
                extracted_questions=extracted_questions,
                evaluation=ev,
                status=effective_mode,
                source_path=source_path,
                source_sha256=source_sha256,
                r2=r2,
            )
        return held if effective_mode == "hold" else None
    except Exception as exc:
        if effective_mode == "hold":
            logger.error("deck gate failed for doc=%s, deck not ingested: %s", getattr(doc, "id", None), type(exc).__name__)
            # `from None`: a database error quotes its parameters, which can hold slide text.
            raise DeckGateError("The deck safety check could not be completed, so nothing was imported. Please retry.") from None
        logger.warning(
            "deck gate skipped safely for doc=%s mode=%s: %s",
            getattr(doc, "id", None),
            effective_mode,
            type(exc).__name__,
        )
        return None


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
    """Explicit shadow-mode entry point (records `status='shadow'`, always returns None)."""
    run_deck_gate(
        db,
        doc=doc,
        slides=slides,
        extracted_questions=extracted_questions,
        deck_check=deck_check,
        analysis=analysis,
        source_path=source_path,
        source_sha256=source_sha256,
        r2=r2,
        mode="shadow",
    )
    return None
