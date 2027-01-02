"""A slide that asks several numbered questions at once, answered by one slide with the same numbers (Rapid Fire).

    1. Which made-up town ...?          1. Avon
    2. Who wrote ...?                   2. A. Writer
    3. What is ...?                     3. Tin

Each number is a question of its own. `split_numbers` says whether two slides follow that pattern, and `part_view` makes a copy
of a slide that holds one number only, so that the usual reading works on it unchanged.

Pure Python on slide dicts: no database, no network, no AI.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

_NUMBER_LINE_RE = re.compile(r"^\s*(?:Q\s*)?(\d{1,2})\s*[.):](?!\d)\s*(\S.*)$", re.I)
_ASK_RE = re.compile(r"\?|_{2,}|\b(?:identify|name|which|what|who|whose|whom|where|when|how|why|complete|fill in)\b", re.I)
_HEADING_WORDS = 6          # a longer text in front of "1." belongs to the question: one question in parts, not several
MAX_PARTS = 10

Part = Tuple[str, Dict[str, Any]]           # (text without its number, the box it stands in)


def _numbered(slide: Optional[Dict[str, Any]]) -> Tuple[Dict[int, Part], List[str]]:
    """({number: part}, texts that stand under no number). ({}, ...) unless the numbers are exactly 1, 2, ... n."""
    parts: Dict[int, List[Any]] = {}
    loose: List[str] = []
    order: List[int] = []
    for box in (slide or {}).get("shapes") or []:
        if box.get("type") != "TEXT_BOX" or not (box.get("text") or "").strip():
            continue
        current: Optional[int] = None
        for line in (ln.strip() for ln in box["text"].split("\n")):
            m = _NUMBER_LINE_RE.match(line)
            if m:
                current = int(m.group(1))
                if current in parts:
                    return {}, loose
                parts[current] = [m.group(2).strip(), box]
                order.append(current)
            elif line and current is not None:
                parts[current][0] += " " + line
            elif line:
                loose.append(line)
    if not 2 <= len(parts) <= MAX_PARTS or sorted(order) != list(range(1, len(parts) + 1)):
        return {}, loose
    return {n: (t, b) for n, (t, b) in parts.items()}, loose


def split_numbers(question: Optional[Dict[str, Any]], answer: Optional[Dict[str, Any]]) -> List[int]:
    """[1, 2, 3] when the slide asks that many separate questions and the answer slide answers the same numbers, else []."""
    asked, heading = _numbered(question)
    if not asked or len(" ".join(heading).split()) > _HEADING_WORDS or _ASK_RE.search(" ".join(heading)):
        return []
    if not all(len(t.split()) >= 4 and _ASK_RE.search(t) for t, _ in asked.values()):
        return []                                   # a numbered list of choices or clues
    given, _ = _numbered(answer)
    return sorted(asked) if sorted(given) == sorted(asked) else []


def _pictures_of(slide: Dict[str, Any], parts: Dict[int, Part], n: int) -> List[Dict[str, Any]]:
    """Pictures that belong to one number: each picture goes with the box nearest to it. When all numbers stand in one box
    the pictures cannot be told apart, so every number keeps them."""
    from backend.app.services.ingestion.pptx_structure import absolute_centre
    pics = [s for s in slide.get("shapes") or [] if s.get("type") in ("PICTURE", "MEDIA")]
    if len({id(b) for _, b in parts.values()}) < len(parts):
        return pics
    def nearest(p: Dict[str, Any]) -> int:
        x, y = absolute_centre(p)
        return min(parts, key=lambda k: (absolute_centre(parts[k][1])[0] - x) ** 2 + (absolute_centre(parts[k][1])[1] - y) ** 2)
    return [p for p in pics if nearest(p) == n]


def shares_pictures(slide: Dict[str, Any]) -> bool:
    """The slide has pictures that cannot be given to one number."""
    from backend.app.services.ingestion.slide_roles import is_timer_shape
    parts, _ = _numbered(slide)
    return len({id(b) for _, b in parts.values()}) < len(parts) and any(
        s.get("type") in ("PICTURE", "MEDIA") and s.get("media_url") and not is_timer_shape(s) for s in slide.get("shapes") or [])


def part_view(slide: Dict[str, Any], n: int) -> Dict[str, Any]:
    """A copy of the slide with number `n` only: its text (without the number) and its pictures."""
    parts, _ = _numbered(slide)
    text, box = parts[n]
    shapes = [{**box, "text": text}, *_pictures_of(slide, parts, n)]
    return {**slide, "shapes": shapes, "extracted_text": text, "title": text}
