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
# Formats where the answer legitimately repeats words from the question, or is a sorted list.
_ANSWER_ECHO_SKIP = {"CONNECT", "CONNECT_4", "ARRANGE_ORDER", "STEPPED_CLUE", "IMAGE_REVEAL"}
GENERIC_TOPICS = {"general knowledge", "uncategorised", "uncategorized", "general trivia"}

_PLACEHOLDER_CLUE = "additional context clue"
_ANSWER_PLACEHOLDER = re.compile(r"^(?:slide|item|image|picture)\s*\d+$", re.IGNORECASE)
_BARE_SMALL_NUMBER = re.compile(r"^\d{1,2}$")
_ANSWER_LABEL = re.compile(r"(?im)(?:^|\s)(?:answer|ans)\s*[:\-]\s*\S")
# The answer is only a pointer to a picture or clip: nobody can read it out.
_ANSWER_SEE_MEDIA = re.compile(r"^(?:see|refer to)\s+(?:the\s+)?(?:image|picture|video|audio|clip)s?\s*[.!]?$", re.IGNORECASE)
# A divider, heading or credit line taken as the answer.
_ANSWER_FURNITURE = re.compile(
    r"^(?:answers?(?:\s+follows)?|follows|theme\s+answer|clues?|set\s*[–—-]?\s*\d+|thank\s*you|get\s+ready"
    r"|image\s+source\b.*|source\s*:.*|one\s+last\s+.*)[\s.!…:]*$",
    re.IGNORECASE,
)
# QShala's own intro, advert and sign-off slides.
_PROMO = re.compile(
    r"follow us|like our questions|your child will|sunday family quiz|we are a bangalore[- ]based"
    r"|what subscribers have been saying|hope you enjoyed|www\.qshala|@qshala",
    re.IGNORECASE,
)
# Contact details only count in the question: a real answer may legitimately quote an address.
_CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.[a-z]{2,}|\+91[\s-]?\d{4}", re.IGNORECASE)

# One question normally covers a few slides. These formats legitimately run long.
MERGED_SPAN = 9
_LONG_FORMATS = {"STEPPED_CLUE", "IMAGE_REVEAL", "LIST_IT", "ARRANGE_ORDER"}
_CONNECT_MAX_CHARS = 600

# Prompts that quiz masters really do reuse, so the same words twice in one deck mean nothing.
_STOCK_PROMPT = re.compile(r"overall theme|what (?:is the )?(?:common )?(?:thread|concept|link|connect)|identify what is shown",
                           re.IGNORECASE)
_REPEAT_MIN_WORDS = 8
_NO_ANSWER_CODES = {"ANSWER_EMPTY", "ANSWER_PLACEHOLDER", "ANSWER_SEE_MEDIA", "ANSWER_FURNITURE"}

# What a quiz master is told when a question is held. Only HIGH codes hold a question.
REASONS = {
    "ANSWER_EMPTY": "There is no answer.",
    "ANSWER_PLACEHOLDER": "The answer is a slide or item number, not a real answer.",
    "ANSWER_SEE_MEDIA": "The answer only says to look at a picture or clip. It needs the answer in words.",
    "ANSWER_FURNITURE": "The answer is a heading or divider from the slide, not an answer.",
    "ANSWER_TOO_SHORT": "The answer is too short to be right.",
    "ANSWER_EQUALS_QUESTION": "The answer is the same as the question.",
    "TEXT_EMPTY": "There is no question text.",
    "INSTRUCTION_SLIDE": "This looks like an instructions slide, not a question.",
    "PROMO_SLIDE": "Intro, advert or contact text got into this question.",
    "SLIDES_MERGED": "It covers many slides, so several questions are probably merged.",
    "REPEATED_IN_DECK": "The same question is stored more than once from this deck.",
    "ANSWER_LABEL_IN_QUESTION": "The question text contains the answer line.",
    "LEGACY_CONNECT_4": "Old Connect format that no longer displays properly.",
    "PAYLOAD_NO_EXTRACTION": "Read by the old method, so its format may display wrongly.",
    "STEPPED_PLACEHOLDER_CLUE": "A clue is filler text, not the real clue.",
    "IMAGE_FORMAT_NO_IMAGES": "A picture format with no pictures.",
    "TOPIC_IS_FORMAT_LABEL": "The topic is the name of a round or format.",
}


def slide_span(source_slide_range: Any) -> int:
    """How many slides ``"Slide 25-50"`` covers; 0 when unknown."""
    nums = [int(n) for n in re.findall(r"\d+", source_slide_range or "")] if isinstance(source_slide_range, str) else []
    return nums[-1] - nums[0] + 1 if nums else 0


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
        q_imgs or _get(row, "question_audio") or _get(row, "question_videos")
        or _payload_images(payload)
    )

    # ---- answer ----
    if not ans:
        add("ANSWER_EMPTY", HIGH)
    else:
        if _ANSWER_PLACEHOLDER.match(ans) or (fmt == "ARRANGE_ORDER" and _BARE_SMALL_NUMBER.match(ans)):
            add("ANSWER_PLACEHOLDER", HIGH, ans[:40])
        elif _ANSWER_SEE_MEDIA.match(ans):
            add("ANSWER_SEE_MEDIA", HIGH, ans[:40])
        elif _ANSWER_FURNITURE.match(ans):
            add("ANSWER_FURNITURE", HIGH, ans[:40])
        elif len(ans) < 2 and not ans.isdigit():
            add("ANSWER_TOO_SHORT", HIGH, ans)
        if qt and ans.lower() == qt.lower():
            add("ANSWER_EQUALS_QUESTION", HIGH, ans[:40])
        if fmt not in _ANSWER_ECHO_SKIP and len(ans) >= 6 and qt and "__" not in qt:
            if re.search(r"(?<!\w)" + re.escape(ans.lower()) + r"(?!\w)", qt.lower()):
                add("ANSWER_IN_QUESTION", MEDIUM, ans[:40])
        if normalize_answer(ans, fmt, _get(row, "options"), qt) != ans:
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

    if _PROMO.search(f"{qt}\n{ans}") or _CONTACT.search(qt):
        add("PROMO_SLIDE", HIGH)
    span = slide_span(_get(row, "source_slide_range"))
    has_items_list = isinstance(payload, dict) and isinstance(payload.get("items"), list)
    connect_items = len(payload.get("items") or []) if has_items_list else 0
    if (
        span >= MERGED_SPAN
        and fmt not in _LONG_FORMATS
        and (
            fmt not in ("CONNECT", "CONNECT_4")
            or len(qt) > _CONNECT_MAX_CHARS
            or connect_items > 10
            or (has_items_list and connect_items < 2)
        )
    ):
        add("SLIDES_MERGED", HIGH, f"{span} slides")
    elif fmt in ("CONNECT", "CONNECT_4") and (connect_items > 10 or (has_items_list and connect_items < 2)):
        add("SLIDES_MERGED", HIGH, f"{connect_items} connect items")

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


def repeated_in_deck(rows: List[Any]) -> List[int]:
    """Positions (in ``rows``, all from ONE deck) to hold because the deck gave the same question more than once.

    If only one copy has a real answer, that copy is kept (the others are already held for their answers). If the real
    answers are all the same, the first is kept. Otherwise an answer is mis-paired somewhere, so every copy is held.
    """
    groups: Dict[str, List[int]] = {}
    for i, row in enumerate(rows):
        qt = _text(_get(row, "question_text"))
        key = re.sub(r"\W+", " ", qt.lower()).strip()
        if len(key.split()) >= _REPEAT_MIN_WORDS and not _STOCK_PROMPT.search(qt):
            groups.setdefault(key, []).append(i)
    held: List[int] = []
    for idx in groups.values():
        if len(idx) < 2:
            continue
        good = [i for i in idx if not _NO_ANSWER_CODES & {a.code for a in detect_anomalies(rows[i])}]
        answers = {re.sub(r"\W+", " ", _text(_get(rows[i], "answer")).lower()).strip() for i in good}
        if len(good) == 1:
            held += [i for i in idx if i != good[0]]
        elif len(answers) == 1:
            held += [i for i in idx if i != good[0]]
        else:
            held += idx
    return sorted(held)


def apply_deck_guard(questions: List[Dict[str, Any]]) -> int:
    """Ingest-time guard for what one row cannot show: repeats within the deck being ingested. Never raises."""
    import logging

    try:
        held = repeated_in_deck(questions)
        for i in held:
            ingest = questions[i].setdefault("_ingest", {})
            ingest["needs_review"] = True
            reasons = ingest.setdefault("review_reasons", [])
            if "REPEATED_IN_DECK" not in reasons:
                reasons.append("REPEATED_IN_DECK")
        return len(held)
    except Exception:  # checking must never break ingestion
        logging.getLogger(__name__).warning("deck guard failed", exc_info=True)
        return 0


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
