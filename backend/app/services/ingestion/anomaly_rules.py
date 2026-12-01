"""Question anomaly rules: one pure function, ``detect_anomalies(row)``, shared by the ingest guard, the read-only
report (``backend/scripts/anomaly_report.py``) and ``GET /questions/anomalies/summary``.

A row is a dict or any object with the question attributes (question_text, answer, question_format, options,
format_payload, question_images, answer_images, image_refs, topic, subtopic). Missing attributes count as empty.
``has_embedding`` is passed separately so callers never have to load the vector.

Severity: HIGH = wrong content would reach a quiz or slide; MEDIUM = degrades search, tags or review;
LOW = cosmetic. The rules only report, they never change a row and never raise.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

from backend.app.services.ingestion.question_normalizer import (
    CANONICAL_FORMATS,
    FORMAT_ALIASES,
    MIN_QUESTION_LEN,
    _ROUND_HEADER_LINE,
    _SCORING_LINE,
    normalize_answer,
)

HIGH, MEDIUM, LOW = "HIGH", "MEDIUM", "LOW"
SEVERITY_ORDER = {HIGH: 0, MEDIUM: 1, LOW: 2}

# Formats whose canonical payload must carry an ``extraction`` dict (see CLAUDE.md domain rules).
PAYLOAD_FORMATS = {"STEPPED_CLUE", "CONNECT", "CONNECT_4", "LIST_IT", "ARRANGE_ORDER", "IMAGE_REVEAL"}
IMAGE_FORMATS = {"IMAGE_REVEAL", "CONNECT", "CONNECT_4"}
# Formats where the answer legitimately repeats words from the question, or is a list.
_ANSWER_ECHO_SKIP = {"LIST_IT", "CONNECT", "CONNECT_4", "ARRANGE_ORDER", "STEPPED_CLUE", "IMAGE_REVEAL"}
GENERIC_TOPICS = {"general knowledge", "uncategorised", "uncategorized", "general trivia"}

_PLACEHOLDER_CLUE = "additional context clue"
_ANSWER_PLACEHOLDER = re.compile(r"^(?:slide|item|image|picture)\s*\d+$", re.IGNORECASE)
_BARE_SMALL_NUMBER = re.compile(r"^\d{1,2}$")
_ANSWER_LABEL = re.compile(r"(?im)(?:^|\s)(?:answer|ans)\s*[:\-]\s*\S")


# Deck intro / rules / scoring slides that were stored as if they were questions.
_INSTRUCTION_SLIDE = re.compile(
    r"^\s*(?:instructions?\b|introduction\b|scoring\b|varieties of questions\b|example\s*:"
    r"|round\s*\d+\s*:[^\n]{0,80}\b\d+\s+questions?\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Anomaly:
    code: str
    severity: str
    detail: str = ""


def _get(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _urls(value: Any) -> List[str]:
    """Image lists hold strings or {url|src: ...} dicts; return the comparable strings."""
    out: List[str] = []
    for item in value or []:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, dict):
            u = item.get("url") or item.get("src") or item.get("image")
            if isinstance(u, str) and u.strip():
                out.append(u.strip())
    return out


def _payload_images(payload: Any) -> bool:
    """True when a CONNECT / IMAGE_REVEAL payload itself carries pictures."""
    if not isinstance(payload, dict):
        return False
    for key in ("items", "images", "question_images"):
        for item in payload.get(key) or []:
            if isinstance(item, str) and item.strip():
                return True
            if isinstance(item, dict) and (item.get("image") or item.get("url") or item.get("src")):
                return True
    return False


def detect_anomalies(row: Any, has_embedding: Optional[bool] = None) -> List[Anomaly]:
    """Return every anomaly found on one question row, most severe first."""
    found: List[Anomaly] = []
    add = lambda code, sev, detail="": found.append(Anomaly(code, sev, detail))  # noqa: E731

    fmt = _text(_get(row, "question_format")) or "STANDARD_QA"
    qt = _text(_get(row, "question_text"))
    ans = _text(_get(row, "answer"))
    payload = _get(row, "format_payload")
    q_imgs = _urls(_get(row, "question_images"))
    a_imgs = _urls(_get(row, "answer_images"))
    has_media = bool(
        q_imgs or _urls(_get(row, "image_refs")) or _get(row, "question_audio") or _get(row, "question_videos")
        or _payload_images(payload)
    )

    # ---- answer ----
    if not ans:
        add("ANSWER_EMPTY", HIGH)
    else:
        if _ANSWER_PLACEHOLDER.match(ans) or (fmt == "ARRANGE_ORDER" and _BARE_SMALL_NUMBER.match(ans)):
            add("ANSWER_PLACEHOLDER", HIGH, ans[:40])
        elif len(ans) < 2 and not ans.isdigit():
            add("ANSWER_TOO_SHORT", HIGH, ans)
        if qt and ans.lower() == qt.lower():
            add("ANSWER_EQUALS_QUESTION", HIGH, ans[:40])
        if fmt not in _ANSWER_ECHO_SKIP and len(ans) >= 6 and qt and "__" not in qt:
            if re.search(r"(?<!\w)" + re.escape(ans.lower()) + r"(?!\w)", qt.lower()):
                add("ANSWER_IN_QUESTION", MEDIUM, ans[:40])
        # Only meaningful on MCQ rows: elsewhere "C. Krishniah ..." is a person's initial, not an option letter.
        if (fmt == "MCQ" or _get(row, "options")) and normalize_answer(ans, fmt) != ans:
            add("ANSWER_MCQ_PREFIX", LOW, ans[:40])

    # ---- question text ----
    if not qt:
        add("TEXT_EMPTY", HIGH)
    else:
        if _INSTRUCTION_SLIDE.match(qt):
            add("INSTRUCTION_SLIDE", HIGH, qt[:40])
        if _ANSWER_LABEL.search(qt):
            add("ANSWER_LABEL_IN_QUESTION", HIGH)
        if len(qt) < MIN_QUESTION_LEN + 5 and not has_media:
            add("TEXT_TOO_SHORT", MEDIUM, qt[:40])
        if any(_SCORING_LINE.match(ln.strip()) or _ROUND_HEADER_LINE.match(ln.strip()) for ln in qt.splitlines()):
            add("TEXT_SCORING_LINE", LOW)

    # ---- format and payload ----
    if fmt == "CONNECT_4":
        add("LEGACY_CONNECT_4", HIGH, "type must be CONNECT")
    elif fmt in FORMAT_ALIASES or fmt not in CANONICAL_FORMATS:
        add("NONCANONICAL_FORMAT", MEDIUM, fmt)
    if fmt in PAYLOAD_FORMATS and not (isinstance(payload, dict) and isinstance(payload.get("extraction"), dict)):
        add("PAYLOAD_NO_EXTRACTION", HIGH, fmt)
    if isinstance(payload, dict):
        clues = payload.get("clues")
        if isinstance(clues, list) and any(
            isinstance(c, dict) and _PLACEHOLDER_CLUE in _text(c.get("text")).lower() for c in clues
        ):
            add("STEPPED_PLACEHOLDER_CLUE", HIGH)
    opts = _get(row, "options")
    if fmt != "MCQ" and isinstance(opts, list) and not opts:
        add("OPTIONS_EMPTY_NON_MCQ", LOW)
    if fmt == "MCQ" and not opts:
        add("MCQ_NO_OPTIONS", MEDIUM)

    # ---- media ----
    if fmt in IMAGE_FORMATS and not has_media:
        add("IMAGE_FORMAT_NO_IMAGES", HIGH, fmt)
    overlap = set(q_imgs) & set(a_imgs)
    if overlap:
        add("PICTURE_OVERLAP", MEDIUM, f"{len(overlap)} shared")

    # ---- topic ----
    from backend.app.services.tagging.qshala_rules import is_format_or_round_label

    topic, sub = _text(_get(row, "topic")), _text(_get(row, "subtopic"))
    if not topic:
        add("TOPIC_MISSING", MEDIUM)
    elif is_format_or_round_label(topic) or (sub and is_format_or_round_label(sub)):
        add("TOPIC_IS_FORMAT_LABEL", HIGH, f"{topic} / {sub}"[:60])
    elif topic.lower() in GENERIC_TOPICS:
        add("TOPIC_GENERIC", MEDIUM, topic)

    # ---- embedding ----
    if has_embedding is False:
        add("NO_EMBEDDING", MEDIUM)

    found.sort(key=lambda a: (SEVERITY_ORDER[a.severity], a.code))
    return found


def worst_severity(anomalies: Iterable[Anomaly]) -> Optional[str]:
    sevs = [a.severity for a in anomalies]
    return min(sevs, key=lambda s: SEVERITY_ORDER[s]) if sevs else None


def should_flag_for_review(anomalies: Iterable[Anomaly]) -> bool:
    """Ingest guard: only HIGH anomalies send a row to the review queue (MEDIUM/LOW are reported, not queued)."""
    return any(a.severity == HIGH for a in anomalies)


def apply_ingest_guard(
    q_data: Dict[str, Any], topic: Optional[str] = None, subtopic: Optional[str] = None,
    has_embedding: Optional[bool] = None,
) -> List[Anomaly]:
    """Ingest-time guard, called right before a Question row is built. Never blocks and never raises.

    Records every anomaly code in ``_ingest.anomalies`` (and in ``format_payload.extraction.anomalies`` when the
    payload already has an extraction block). HIGH anomalies also set ``_ingest.needs_review`` so the row lands in
    the review queue (``format_needs_review``) and stays out of generated quizzes.
    """
    import logging

    try:
        found = detect_anomalies({**q_data, "topic": topic or q_data.get("topic"),
                                  "subtopic": subtopic if subtopic is not None else q_data.get("subtopic")},
                                 has_embedding)
        if not found:
            return []
        codes = [a.code for a in found]
        ingest = q_data.setdefault("_ingest", {})
        ingest["anomalies"] = codes
        if should_flag_for_review(found):
            ingest["needs_review"] = True
            reasons = ingest.setdefault("review_reasons", [])
            reasons.extend(a.code for a in found if a.severity == HIGH and a.code not in reasons)
        payload = q_data.get("format_payload")
        if isinstance(payload, dict) and isinstance(payload.get("extraction"), dict):
            payload["extraction"]["anomalies"] = codes
        return found
    except Exception:  # tracking must never break ingestion
        logging.getLogger(__name__).warning("anomaly guard failed", exc_info=True)
        return []


def anomaly_codes(row: Any, has_embedding: Optional[bool] = None) -> Dict[str, str]:
    return {a.code: a.severity for a in detect_anomalies(row, has_embedding)}
