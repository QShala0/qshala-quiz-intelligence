"""Rounds a question can be played in. A round is not a format.

"Buzzer" and "Potpourri" say which round a question belongs to; the format says what the question looks like (picture,
video, 3 clue, multiple choice...). They used to share `question_format`, which hid the real format of every question in
those rounds. The round now lives in `questions.round_type`. This module is the one place that knows the round names.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional

ROUND_BUZZER = "BUZZER"
ROUND_POTPOURRI = "POTPOURRI"
ROUND_TYPES = (ROUND_BUZZER, ROUND_POTPOURRI)
ROUND_LABELS: Dict[str, str] = {ROUND_BUZZER: "Buzzer", ROUND_POTPOURRI: "Potpourri"}

_ALIASES = {"CLOSING_BELL": ROUND_BUZZER, "RAPID_FIRE": ROUND_BUZZER, "BUZZER_ROUND": ROUND_BUZZER}
_NAME_PATTERNS = (
    (ROUND_POTPOURRI, re.compile(r"\bpotpourri\b", re.I)),
    (ROUND_BUZZER, re.compile(r"\b(?:closing\s*bell|rapid[\s\-]*fire|buzzers?|buzz(?!\s+aldrin))\b", re.I)),
)


def normalize_round_type(raw: Any) -> Optional[str]:
    """'buzzer' / 'Closing Bell' / 'POTPOURRI' -> the stored value; None when it is not a round we track."""
    key = re.sub(r"[\s\-]+", "_", str(raw or "").strip()).upper()
    key = _ALIASES.get(key, key)
    return key if key in ROUND_TYPES else None


def round_type_from_name(name: Any) -> Optional[str]:
    """The round type a deck's own round heading names ("Closing Bell", "Potpourri (Topic)"), else None."""
    text = str(name or "")
    return next((rt for rt, pat in _NAME_PATTERNS if pat.search(text)), None)


def format_from_media(q: Any) -> str:
    """The real format of a question whose stored "format" was only a round name."""
    def get(key: str) -> list:
        v = q.get(key) if isinstance(q, dict) else getattr(q, key, None)
        return [u for u in v if u and "timer" not in str(u).lower()] if isinstance(v, list) else []

    if len(get("options")) >= 2:
        return "MCQ"
    if get("question_videos"):
        return "VIDEO_CLUE"
    if get("question_audio"):
        return "AUDIO"
    return "VISUAL_CLUE" if get("question_images") else "STANDARD_QA"


def split_round_from_format(q: Dict[str, Any]) -> None:
    """Move a round name out of `question_format` / `format_payload.type` into `round_type` (in place, idempotent)."""
    payload = q.get("format_payload") if isinstance(q.get("format_payload"), dict) else None
    fmt_round = normalize_round_type(q.get("question_format"))
    payload_round = normalize_round_type(payload.get("type")) if payload else None
    round_type = normalize_round_type(q.get("round_type")) or fmt_round or payload_round
    if round_type is None and "round_type" not in q:      # a stored row keeps a person's "no round": only new rows are guessed
        round_type = round_type_from_name((payload or {}).get("round_name"))
    q["round_type"] = round_type
    if fmt_round:
        q["question_format"] = format_from_media(q)
    if payload_round:
        kept = {k: v for k, v in payload.items() if k not in ("badge", "scoring")}
        q["format_payload"] = {**kept, "type": q["question_format"]}
    if normalize_round_type(q.get("question_type")):
        q["question_type"] = q["question_format"]
