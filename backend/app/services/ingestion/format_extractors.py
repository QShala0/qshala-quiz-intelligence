"""Format-aware extraction: one question dict (and its format_payload) per question unit.

`slide_roles.analyze_deck` finds the units; this module decides each unit's format from the slide STRUCTURE (text
roles, group shapes, animations, pictures) and extracts the payload. The result is the ONE source of truth for
`question_format`: tagging/format_classifier reads it instead of classifying again.

Formats: LIST_IT, IMAGE_REVEAL, CONNECT, THREE_CLUE, ARRANGE_ORDER, MCQ, STANDARD_QA.
Every result carries a confidence (>= 0.9 accept, 0.7-0.9 optional vision check, < 0.7 needs review).
"""
from __future__ import annotations

import difflib
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

LF = chr(10)

from backend.app.services.connect_text import is_connect_clue_text
from backend.app.services.ingestion.pptx_structure import absolute_box, absolute_centre
from backend.app.services.ingestion.answer_finder import CLASS_WORDING_RE
from backend.app.services.ingestion.numbered_slides import part_view
from backend.app.services.ingestion.slide_roles import (
    _CLEAR_ASK_RE,
    DeckAnalysis, RoundInfo, Unit, SLOT_EXAMPLE, SECTION_MAIN, is_timer_shape, is_export_shape, parse_rules)

ACCEPT_AT = 0.9
VISION_AT = 0.7

FMT_STANDARD_QA = "STANDARD_QA"
FMT_LIST_IT = "LIST_IT"
FMT_IMAGE_REVEAL = "IMAGE_REVEAL"
FMT_CONNECT = "CONNECT"
FMT_THREE_CLUE = "THREE_CLUE"
FMT_ARRANGE_ORDER = "ARRANGE_ORDER"
FMT_MCQ = "MCQ"
FMT_LVC = "LVC"

DEFAULT_LADDER = [(20, 15), (15, 10), (10, 5)]
LIST_IT_OPTIONS, LIST_IT_TICKS, LIST_IT_CROSSES = 9, 6, 3

_BADGE_RE = re.compile(r"^(\d)\s*(?:\||\n)\s*\+?\s*(\d+)\s*/\s*[-–]?\s*(\d+)$")
# "Clue 1: +20/-15", "Clue -2 (+15/-10 points)", "Q.2 Clue – 3 +5/-0", "3. Clue 1"
_CLUE_LABEL_RE = re.compile(r"^(?:Q?\s*\.?\s*\d+\s*\.?\s*)?Clue\s*[–—:#-]*\s*(\d)\b\s*(?:[:(\s]\s*([+\-]?\d+)\s*/\s*([+\-–]?\d+))?", re.I)
_NUMBER_BADGE_RE = re.compile(r"^\W*(\d{1,3})[^\w*]*(\*?)\W*$")
_PUNCT_BADGE_RE = re.compile(r"^\W*\d{1,3}[.*)]+\W*$")
_CONNECT_TITLE_RE = re.compile(r"^\W*(?:(?:\d+|x)\s*[.)]\s*)?connect\b", re.I)      # "3. Connect", "x. Connect", "*13. Connect"
_LARGER_IMAGE_RE = re.compile(r"^\W*\[?\s*(?:larger|bigger) image (?:on|in|coming)\b.{0,20}$", re.I)
_TOPIC_LABEL_RE = re.compile(r"^([A-Z][A-Z &]*[A-Z])\s*-\s*(\d)$")
_ANSWER_LETTER_RE = re.compile(r"^\s*([A-D])\s*[.)]\s*(.*)$", re.S)
_LOOSE_OPTION_RE = re.compile(r"^\s*\(?([A-F])\s*[-–:]?\s+(\S.*)$")     # "A Assam": only for a full run A, B, C...
_OPTION_LETTER_RE = re.compile(r"^\s*\(?([A-D])[.)]\s+(.*)$")
_ARRANGE_WORDS_RE = re.compile(r"\b(arrange|rearrange|order|sequence|sort|rank)\b|\bfrom\s+\w+\s+to\s+\w+\b|\b\w+est\s+to\s+\w+est\b",
                               re.I)
_ENDS = (r"(?:north|south|east|west|first|last|most|least|high|low|early|late|old|new|small|large|cheap|costly|"
         r"top|bottom|\w+est)")
_ARRANGE_RANGE_RE = re.compile(rf"\b{_ENDS}\b.{{0,25}}?\bto\s+(?:the\s+)?{_ENDS}\b", re.I | re.S)
_ARRANGE_ROUND_RE = re.compile(r"ticker\s*tangle|arrange", re.I)
_CONNECT_ASK_RE = re.compile(r"\bwhat(?:.s|\s+is)?\s+(?:the\s+)?(?:connects?|connection|common\s+(?:link|thread|concept))",
                             re.I)
_CONNECT_ROUND_RE = re.compile(r"\bconnect", re.I)
_THREE_CLUE_ROUND_RE = re.compile(r"three\s*clues?|3\s*clues?|portfolio\s*builder|stepped", re.I)
_MCQ_ROUND_RE = re.compile(r"\bmcq\b|multiple\s*choice", re.I)

_ASC_WORDS = {"lowest", "earliest", "oldest", "first", "weakest", "slowest", "north", "smallest", "shortest", "least",
              "youngest", "cheapest", "fewest", "lightest", "nearest", "ascending", "west"}
_DESC_WORDS = {"highest", "latest", "newest", "last", "largest", "strongest", "fastest", "south", "longest", "most",
               "oldest_last", "biggest", "heaviest", "farthest", "descending", "greatest", "east"}

_ONGOING_RE = re.compile(r"^(?:incumbent|present|current(?:ly)?|ongoing|till\s+date|to\s+date|now|continuing)\W*$", re.I)
_ONGOING_VALUE = 9999.0

_UNIT_MULT = {"thousand": 1e3, "k": 1e3, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "million": 1e6, "mn": 1e6,
              "crore": 1e7, "crores": 1e7, "cr": 1e7, "billion": 1e9, "bn": 1e9, "trillion": 1e12, "tn": 1e12}

# ------------------------------------------------------------------------------------------------ small helpers


def media_only_enabled() -> bool:
    """MEDIA_ONLY_QUESTIONS_ENABLED=0 restores the old behaviour: audio is not read and audio-only slides get no placeholder."""
    return os.getenv("MEDIA_ONLY_QUESTIONS_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}


def _lines(text: str) -> List[str]:
    return [l.strip() for l in (text or "").replace("\r", "").split("\n") if l.strip()]


def _has_text(shape: Dict[str, Any]) -> bool:
    """A shape carries text. A TABLE whose cells are all empty is joined as "|  | |  |" and carries none: that grid
    (a List It layout, a scoreboard) must not leak pipes into the prompt."""
    text = shape.get("text") or ""
    if shape.get("type") == "TABLE":
        return bool(re.sub(r"[|\s]", "", text))
    return bool(text.strip())


def _text_shapes(slide: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [s for s in slide.get("shapes") or []
            if s.get("type") in ("TEXT_BOX", "TABLE") and _has_text(s) and not is_timer_shape(s)]


def _reading_order(shapes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Top-to-bottom rows, left-to-right inside a row (positions after applying group transforms)."""
    if not shapes:
        return []
    boxed = [(absolute_centre(s), absolute_box(s)[3], s) for s in shapes]
    boxed.sort(key=lambda b: b[0][1])
    rows: List[List[Tuple[Tuple[float, float], float, Dict[str, Any]]]] = []
    for b in boxed:
        if rows:
            row = rows[-1]
            avg_cy = sum(r[0][1] for r in row) / len(row)
            avg_h = sum(r[1] for r in row) / len(row)
            if abs(b[0][1] - avg_cy) <= max(avg_h * 0.5, 1.0):
                row.append(b)
                continue
        rows.append([b])
    out: List[Dict[str, Any]] = []
    for row in rows:
        out.extend(r[2] for r in sorted(row, key=lambda b: b[0][0]))
    return out


def _is_squeezed(shape: Dict[str, Any]) -> bool:
    """A picture less than a tenth of an inch wide or high. Slides without real measurements are left alone."""
    x, y, w, h = absolute_box(shape)
    return bool(shape.get("w") and shape.get("h")) and min(w, h) < 0.1 * 914400 and x + y + w + h > 914400


def _is_narration(shape: Dict[str, Any]) -> bool:
    """The presenter's own voice, recorded slide by slide in PowerPoint: "Audio 12", a tiny icon in the corner."""
    small = 0.7 * 914400
    return bool(re.fullmatch(r"Audio \d+", (shape.get("name") or "").strip())) and 0 < shape.get("w", 0) < small \
        and 0 < shape.get("h", 0) < small


def _clue_media(slide: Dict[str, Any], noise: set, kind: str) -> List[Dict[str, Any]]:
    """Pictures (kind='image') or videos (kind='video') that belong to the question: servable, not deck furniture."""
    want = ("PICTURE",) if kind == "image" else ("MEDIA",)      # kind: image | video | audio
    out = []
    for s in slide.get("shapes") or []:
        if s.get("type") not in want or is_timer_shape(s) or not s.get("media_url"):
            continue
        if kind == "image" and s.get("media_kind") not in (None, "image"):
            continue
        if kind == "video" and s.get("media_kind") != "video":
            continue
        if kind == "audio" and (s.get("media_kind") != "audio" or _is_narration(s)):
            continue
        if s.get("media_md5") in noise and not is_export_shape(s):
            continue
        if kind == "image" and _is_squeezed(s):
            continue                                  # squeezed to nothing on the slide: nobody sees it
        out.append(s)
    return _reading_order(out)


def _urls(shapes: List[Dict[str, Any]]) -> List[str]:
    return list(dict.fromkeys(s["media_url"] for s in shapes if s.get("media_url")))


def topic_label(slide: Dict[str, Any]) -> Optional[str]:
    for c in [slide.get("title") or ""] + [s["text"] for s in _text_shapes(slide)]:
        for line in _lines(c):
            m = _TOPIC_LABEL_RE.match(re.sub(r"\s+", " ", line))
            if m:
                return f"{m.group(1).title()} {m.group(2)}"
    return None


def _answer_of(ans: Optional[Dict[str, Any]], extractor) -> Tuple[str, str]:
    """(answer, explanation) from the answer slide, using the text shapes in reading order (title first)."""
    if not ans:
        return "", ""
    lines: List[str] = []
    for s in _text_shapes(ans):
        t = s["text"].strip()
        if _NUMBER_BADGE_RE.match(t):
            continue
        lines.append(t)
    text = "\n".join(lines) if lines else (ans.get("extracted_text") or "")
    if not lines:
        text = ans.get("extracted_text") or ""
    return extractor._parse_answer_and_explanation(text)


# ------------------------------------------------------------------------------------------------ value parsing


def parse_value(text: str) -> Optional[float]:
    """Numeric value of an Arrange item's reveal text: years, %, lakh/crore/million/billion, ranges. None if unsure."""
    t = (text or "").replace("\u20b9", " ").replace("$", " ").replace("\u20ac", " ").replace("\u00a3", " ")
    t = t.replace(",", "").strip()
    if not t:
        return None
    if _ONGOING_RE.match(t):
        return _ONGOING_VALUE           # "Incumbent", "Present": the latest point on a timeline
    t = re.sub(r"\b\d+(?:st|nd|rd|th)\b", " ", t, flags=re.I)         # "1st time in 2006" -> the year is the value
    nums = list(re.finditer(r"\d+(?:\.\d+)?", t))
    if not nums or len(nums) > 2:
        return None
    if len(nums) == 2:       # a range ("1990-1995", "20 to 30", "2021-26"): the midpoint, but only when nothing else is going on
        between = t[nums[0].end():nums[1].start()].strip().lower()
        if between not in ("-", "\u2013", "\u2014", "to", "and"):
            return None
        lo, hi = float(nums[0].group()), float(nums[1].group())
        if lo >= 1000 and hi < 100 and nums[1].group().isdigit():       # "2021-26" means 2021 to 2026, not 2021 to 26
            hi += lo - (lo % 100)
        return (lo + hi) / 2.0
    val = float(nums[0].group())
    tail = re.match(r"\s*(%|[A-Za-z]+)", t[nums[0].end():])
    unit = (tail.group(1) if tail else "").lower()
    if unit in _UNIT_MULT:
        val *= _UNIT_MULT[unit]
    elif unit and unit not in ("%", "ad", "bc", "ce", "bce", "st", "nd", "rd", "th", "km", "kms", "m", "kg", "cm", "yrs",
                               "years", "year", "mph", "kmph", "c", "f", "crs"):
        return None
    return val


def direction_from_title(title: str) -> Optional[str]:
    low = (title or "").lower()
    # "(Highest to Lowest)" even after "contribution to GDP"; an arrow ("Lowest → Highest") means the same
    for m in re.finditer(r"\b([a-z]+)\s*(?:\s+to\s+|→|->|–>)\s*([a-z]+)\b", low):
        a = m.group(1)
        if a in _ASC_WORDS:
            return "asc"
        if a in _DESC_WORDS:
            return "desc"
    words = re.findall(r"[a-z]+", low)
    asc = [w for w in words if w in _ASC_WORDS and w not in ("first", "last")]
    desc = [w for w in words if w in _DESC_WORDS and w not in ("first", "last")]
    if asc and not desc:
        return "asc"
    if desc and not asc:
        return "desc"
    return None


# ------------------------------------------------------------------------------------------------ result container


class Ctx:
    """Everything one unit's extractor needs."""

    def __init__(self, unit: Unit, by_no: Dict[int, Dict[str, Any]], analysis: DeckAnalysis, extractor):
        self.unit = unit
        self.by_no = by_no
        self.slides = [by_no[n] for n in unit.content_slides]
        self.ans = by_no.get(unit.answer_slide) if unit.answer_slide else None
        if getattr(unit, "part", None) is not None:       # one number of a slide that asks several questions
            self.slides = [part_view(s, unit.part) for s in self.slides]
            self.ans = part_view(self.ans, unit.part) if self.ans else None
        self.first = self.slides[0]
        self.extras = [by_no[n] for n in unit.extra_answer_slides]
        self.noise = analysis.noise
        self.furniture: set = getattr(analysis, "furniture", None) or set()
        self.used_slides: set = {n for u in analysis.units for n in (*u.content_slides, u.answer_slide)}
        self.round: Optional[RoundInfo] = analysis.rounds[unit.round_key] if unit.round_key is not None else None
        self.round_name = unit.round_name or ""
        self.rules = self.round.rules if self.round else parse_rules("")
        self.extractor = extractor
        self.reasons: List[str] = []

    def all_text_shapes(self) -> List[Dict[str, Any]]:
        out = []
        for s in self.slides:
            out.extend(_text_shapes(s))
        return out

    def question_images(self) -> List[Dict[str, Any]]:
        out = []
        for s in self.slides:
            out.extend(_clue_media(s, self.noise, "image"))
        return out

    def question_videos(self) -> List[Dict[str, Any]]:
        out = []
        for s in self.slides:
            out.extend(_clue_media(s, self.noise, "video"))
        return out

    def question_audio(self) -> List[Dict[str, Any]]:
        out = []
        for s in self.slides:
            out.extend(_clue_media(s, self.noise, "audio"))
        return out

    def answer_audio(self) -> List[Dict[str, Any]]:
        out = []
        for s in ([self.ans] if self.ans else []) + self.extras:
            out.extend(_clue_media(s, self.noise, "audio"))
        return out

    def answer_images(self) -> List[Dict[str, Any]]:
        out = []
        for s in ([self.ans] if self.ans else []) + self.extras:
            out.extend(_clue_media(s, self.noise, "image"))
        return out

    def answer_videos(self) -> List[Dict[str, Any]]:
        out = []
        for s in ([self.ans] if self.ans else []) + self.extras:
            out.extend(_clue_media(s, self.noise, "video"))
        return out

    def timer_seconds(self) -> Optional[int]:
        if self.rules.timer_seconds:
            return self.rules.timer_seconds
        for s in self.slides:
            if any(is_timer_shape(sh) for sh in s.get("shapes") or []):
                return 60
        return None

    def answer(self) -> Tuple[str, str]:
        if getattr(self.unit, "summary_answer", None):
            return str(self.unit.summary_answer).strip(), ""
        return _answer_of(self.ans, self.extractor)


def _result(ctx: Ctx, fmt: str, payload: Dict[str, Any], confidence: float, question_text: str, answer: str,
            explanation: str = "", options: Optional[List[str]] = None, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    u = ctx.unit
    reasons = list(ctx.reasons)
    unreadable = [s for s in ctx.slides if any(sh.get("unreadable_picture") for sh in s.get("shapes") or [])]
    if unreadable and not u.needs_review:
        u.needs_review, u.review_reason = True, "a picture is saved in a form the import cannot read (svg): add it by hand"
    if u.needs_review and u.review_reason and u.review_reason not in reasons:
        reasons.append(u.review_reason)
        confidence = min(confidence, 0.6)
    needs_review = confidence < VISION_AT or u.needs_review
    route = "review" if needs_review else ("accept" if confidence >= ACCEPT_AT else "vision")
    payload.setdefault("type", fmt)
    payload["round_name"] = u.round_name
    payload["round_number"] = u.round_number
    payload["team"] = u.team
    payload["extraction"] = {"confidence": round(confidence, 3), "needs_review": needs_review, "route": route,
                             "reasons": reasons}
    qimgs, qvids = ctx.question_images(), ctx.question_videos()
    aimgs, avids = ctx.answer_images(), ctx.answer_videos()
    qaud, aaud = (ctx.question_audio(), ctx.answer_audio()) if media_only_enabled() else ([], [])
    q_urls, a_urls = _urls(qimgs), _urls(aimgs)
    first_no = u.first_slide
    lo, hi = min(first_no, u.last_slide), max(first_no, u.last_slide)        # the answer slide may stand in front
    raw_notes = "\n".join(s.get("speaker_notes") or "" for s in ctx.slides + ([ctx.ans] if ctx.ans else []) if s.get("speaker_notes")).strip()
    notes = ctx.extractor._strip_data_uris(raw_notes) if raw_notes and hasattr(ctx.extractor, "_strip_data_uris") else raw_notes
    d = {
        "slide_id": ctx.first.get("id"),
        "answer_slide_id": ctx.ans.get("id") if ctx.ans else None,
        "question_text": question_text,
        "answer": answer,
        "options": options,
        "explanation": explanation,
        "subtopic": u.round_name,
        "round_number": u.round_number,
        "question_type": fmt,
        "question_format": fmt,
        "format_payload": payload,
        "slide_number": first_no,
        "answer_slide_number": u.answer_slide,
        "source_slide_range": f"Slide {lo}-{hi}" if hi != lo else f"Slide {first_no}",
        "image_refs": list(dict.fromkeys(q_urls + a_urls)),
        "question_images": q_urls,
        "answer_images": a_urls,
        "audio_refs": list(dict.fromkeys(_urls(qaud) + _urls(aaud))),
        "question_audio": _urls(qaud), "answer_audio": _urls(aaud),
        "video_refs": list(dict.fromkeys(_urls(qvids) + _urls(avids))),
        "question_videos": _urls(qvids),
        "answer_videos": _urls(avids),
        "media_items": [],
        "raw_media_refs": list(dict.fromkeys(q_urls + a_urls + _urls(qvids) + _urls(avids) + _urls(qaud) + _urls(aaud))),
        "speaker_notes": notes,
        "play_mode": u.play_mode,
        "slot": u.slot,
        "topic_label": u.topic_label or (topic_label(ctx.first) if re.search("topicator", u.round_name or "", re.I) else None),
        "_ingest": {"question_format": fmt, "confidence": round(confidence, 3), "needs_review": needs_review,
                    "route": route, "reasons": reasons, "play_mode": u.play_mode, "slot": u.slot,
                    "round_name": u.round_name, "round_number": u.round_number, "team": u.team,
                    "section": u.section, "unit": u.index, "part": getattr(u, "part", None)},
    }
    if extra:
        d.update(extra)
    return d


# ------------------------------------------------------------------------------------------------ LIST IT


def _overlays_by_place(shapes: List[Dict[str, Any]], options: List[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    """{option id: the tick or cross lying on it}. A deck sometimes has two clicks crossed; what the audience sees on an
    option is right. {} unless every option has exactly one mark of its own."""
    marks = [s for s in shapes if s.get("overlay_class") in ("tick", "cross")]
    if len(marks) != len(options) or not options:
        return {}
    out: Dict[int, Dict[str, Any]] = {}
    for m in marks:
        mx, my = absolute_centre(m)
        near = min(options, key=lambda o: (absolute_centre(o)[0] - mx) ** 2 + (absolute_centre(o)[1] - my) ** 2)
        if near["id"] in out:
            return {}
        out[near["id"]] = m
    return out


def extract_list_it(ctx: Ctx) -> Dict[str, Any]:
    slide = ctx.first
    shapes = slide.get("shapes") or []
    by_id = {s["id"]: s for s in shapes}
    pairs: Dict[int, int] = {}          # option id -> overlay id (click an option, its overlay appears)
    for a in slide.get("interactive_animations") or []:
        if a.get("cls") == "entr" and a.get("trigger_id") in by_id and a.get("target_id") in by_id:
            pairs[a["trigger_id"]] = a["target_id"]
    option_shapes = [by_id[t] for t in pairs if by_id[t].get("type") == "TEXT_BOX" and by_id[t].get("text", "").strip()]
    option_shapes = _reading_order(option_shapes)
    placed = _overlays_by_place(shapes, option_shapes)
    if placed and any(placed[o["id"]] is not by_id[pairs[o["id"]]] for o in option_shapes):
        ctx.reasons.append("two clicks are crossed in the deck: ticks read from their place on the slide")
    options = []
    for o in option_shapes:
        cls = (placed[o["id"]] if placed else by_id[pairs[o["id"]]]).get("overlay_class")
        options.append({"text": " ".join(_lines(o["text"])), "correct": True if cls == "tick" else (False if cls == "cross" else None)})
    if not option_shapes:
        # No click animations (old upload or an unusual deck): fall back to nearest overlay by centre
        overlays = [s for s in shapes if s.get("overlay_class") in ("tick", "cross")]
        opts = _reading_order([s for s in _text_shapes(slide) if len(s["text"]) < 60][1:])
        for o in opts:
            if not overlays:
                break
            ox, oy = absolute_centre(o)
            best = min(overlays, key=lambda p: (absolute_centre(p)[0] - ox) ** 2 + (absolute_centre(p)[1] - oy) ** 2)
            options.append({"text": " ".join(_lines(o["text"])), "correct": best["overlay_class"] == "tick"})
        if options:
            ctx.reasons.append("no click animations: options matched to overlays by position")
    texts = [o["text"] for o in options]
    ticks = sum(1 for o in options if o["correct"] is True)
    crosses = sum(1 for o in options if o["correct"] is False)
    conf = 0.97
    if len(options) != LIST_IT_OPTIONS:
        ctx.reasons.append(f"{len(options)} options found, expected {LIST_IT_OPTIONS}")
        conf = 0.5
    if len(set(texts)) != len(texts):
        ctx.reasons.append("duplicate option text")
        conf = min(conf, 0.5)
    if ticks != LIST_IT_TICKS or crosses != LIST_IT_CROSSES:
        ctx.reasons.append(f"{ticks} ticks / {crosses} crosses, expected {LIST_IT_TICKS} / {LIST_IT_CROSSES}")
        conf = min(conf, 0.5)
    option_ids = {o["id"] for o in option_shapes}
    prompt_parts = [s["text"] for s in _text_shapes(slide) if s["id"] not in option_ids and not re.match(r"^\W*team\s*\d+\W*$", s["text"], re.I)
                    and not _NUMBER_BADGE_RE.match(s["text"].strip())]
    prompt = " ".join(" ".join(_lines(p)) for p in prompt_parts).strip()
    correct = [o["text"] for o in options if o["correct"]]
    per_correct = None
    m = re.search(r"\+\s*(\d+)\s*(?:points?\s*)?(?:for|per)\s+each", ctx.rules.scoring_text or "", re.I)
    if m:
        per_correct = int(m.group(1))
    elif ctx.rules.ladder:
        per_correct = ctx.rules.ladder[0][0]
    payload = {"type": FMT_LIST_IT, "prompt": prompt, "timer_seconds": ctx.timer_seconds(), "max_picks": len(correct) or LIST_IT_TICKS,
               "scoring": {"per_correct": per_correct}, "options": options}
    # Never append correct answers onto question_text (prevents answer leakage in search & slides).
    q_text = prompt or "List all matching options."
    res = _result(ctx, FMT_LIST_IT, payload, conf, q_text, ", ".join(correct))
    # The ticks and crosses give the answers away. In a deck with one or two List It slides they are not used often enough to
    # count as decoration, so they are taken out by what they are.
    marks = {s["media_url"] for s in shapes if s.get("overlay_class") in ("tick", "cross") and s.get("media_url")}
    for k in ("question_images", "image_refs", "raw_media_refs"):
        res[k] = [u for u in res[k] if u not in marks]
    return res


# ------------------------------------------------------------------------------------------------ IMAGE REVEAL


def _reveal_groups(slide: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Top-level groups holding a badge ("1" + "+20/-15"): [{id, group, number, correct, wrong, cover}]."""
    shapes = slide.get("shapes") or []
    out = []
    for g in shapes:
        if g.get("type") != "GROUP" or g.get("path"):
            continue
        kids = [s for s in shapes if g["id"] in (s.get("path_ids") or [])]
        badge = None
        for k in kids:
            m = _BADGE_RE.match((k.get("text") or "").strip())
            if m:
                badge = (int(m.group(1)), int(m.group(2)), -int(m.group(3)))
                break
        if badge:
            cover = next((k for k in kids if k.get("type") == "PICTURE" and k.get("media_url")), None)
            out.append({"id": g["id"], "group": g, "number": badge[0], "correct": badge[1], "wrong": badge[2],
                        "cover": cover["media_url"] if cover else None})
    return out


def _numbered_box_covers(slide: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Numbered-box covers: 4 top-level numbered rectangles ("1".."4") covering a single picture."""
    shapes = slide.get("shapes") or []
    by_num: Dict[int, Dict[str, Any]] = {}
    for s in shapes:
        if s.get("path") or is_timer_shape(s):
            continue
        t = (s.get("text") or "").strip()
        if t in ("1", "2", "3", "4") and int(t) not in by_num:
            by_num[int(t)] = s
    if len(by_num) != 4:
        return []
    return [{"id": s["id"], "group": s, "number": n, "correct": None, "wrong": None, "cover": None}
            for n, s in sorted(by_num.items())]


# "+20/-15", "+15", "+5/0", and with the order printed in front: "1: +20"
_POINTS_BOX_RE = re.compile(r"^(?:(\d)\s*[:.)\-–]\s*)?\+\s*(\d{1,3})\s*(?:/\s*[-–]?\s*(\d{1,3}))?$")
COVER_SHARE = 0.25       # part of a cover that must lie on the picture: covers are often wider than the picture


def _points_box_covers(slide: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Covers that say their points ("+20/-15", "+15", "1: +20"), lying on a picture. Without a printed number they are
    numbered from the most points down, the order in which they are opened."""
    shapes = slide.get("shapes") or []
    pics = [absolute_box(s) for s in shapes if s.get("type") == "PICTURE" and s.get("media_url") and not is_timer_shape(s)]
    found = []
    for s in shapes:
        m = _POINTS_BOX_RE.match((s.get("text") or "").strip()) if not is_timer_shape(s) else None
        if not m:
            continue
        x, y, w, h = absolute_box(s)
        on_picture = max((max(0.0, min(x + w, px + pw) - max(x, px)) * max(0.0, min(y + h, py + ph) - max(y, py))
                          for px, py, pw, ph in pics), default=0.0)
        if w * h and on_picture >= COVER_SHARE * w * h:
            found.append((int(m.group(2)), -int(m.group(3)) if m.group(3) else None, s, int(m.group(1) or 0)))
    if not 3 <= len(found) <= 4 or len({f[0] for f in found}) != len(found):
        return []
    printed = sorted(f[3] for f in found) == list(range(1, len(found) + 1))
    found.sort(key=lambda f: f[3] if printed else -f[0])
    return [{"id": s["id"], "group": s, "number": n, "correct": c, "wrong": w, "cover": None}
            for n, (c, w, s, _) in enumerate(found, start=1)]


def _reveal_covers(slide: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], str]:
    """Return (covers, layout_kind) for grouped-badge ('grouped'), points-only ('points') or numbered-box ('numbered')
    Image Reveal slides."""
    grouped = _reveal_groups(slide)
    if len(grouped) >= 3:
        return grouped, "grouped"
    points = _points_box_covers(slide)
    if points:
        return points, "points"
    numbered = _numbered_box_covers(slide)
    if len(numbered) == 4:
        # Confirm it's an Image Reveal slide: has exit animations OR at least one non-timer picture
        anims = list(slide.get("animations") or []) + list(slide.get("interactive_animations") or [])
        cids = {c["id"] for c in numbered}
        has_exits = any(a.get("cls") == "exit" and a.get("target_id") in cids for a in anims)
        has_pic = any(s.get("type") == "PICTURE" and not is_timer_shape(s) and s.get("media_url")
                      for s in slide.get("shapes") or [])
        if has_exits or has_pic:
            return numbered, "numbered"
    return [], ""


def is_image_reveal(slide: Dict[str, Any]) -> bool:
    covers, _ = _reveal_covers(slide)
    return len(covers) >= 3


_REVEAL_SCORE_PAIR_RE = re.compile(r"([+\-]\s*\d+)\s*/\s*([+\-\u2013]?\s*\d+)")


def _parse_reveal_scores_from_title(text: str) -> Tuple[str, List[Tuple[int, int]]]:
    """Extract scoring pairs like '+5/-0 +20/-15 +15/-10 +10/-5' from title text and strip them."""
    matches = list(_REVEAL_SCORE_PAIR_RE.finditer(text or ""))
    if len(matches) < 3:
        return (text or "").strip(), []
    scores = []
    for m in matches:
        c = int(m.group(1).replace(" ", ""))
        w_raw = m.group(2).replace(" ", "").replace("\u2013", "-")
        w = -abs(int(w_raw))
        scores.append((c, w))
    cleaned = _REVEAL_SCORE_PAIR_RE.sub(" ", text or "")
    cleaned = re.sub(r"[\[\]()|,;]+(?=\s*$)", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -|:,;")
    return cleaned.strip(), scores


def extract_image_reveal(ctx: Ctx) -> Dict[str, Any]:
    slide = next(s for s in ctx.slides if is_image_reveal(s))
    groups, layout_kind = _reveal_covers(slide)
    by_gid = {g["id"]: g for g in groups}
    gids = {g["id"] for g in groups}
    # Full picture: prefer top-level non-timer PICTURE not inside a cover group; fall back to any non-cover PICTURE
    # (handles slides where the full picture is inside a separate non-cover group)
    all_pics = [s for s in slide.get("shapes") or [] if s.get("type") == "PICTURE" and s.get("media_url")
                and not is_timer_shape(s) and not (gids & set(s.get("path_ids") or [])) and s["id"] not in gids]
    top_pics = [s for s in all_pics if not s.get("path")]
    pics = top_pics or all_pics
    full = max(pics, key=lambda s: absolute_box(s)[2] * absolute_box(s)[3]) if pics else None
    if full is not None:
        fx, fy, fw, fh = absolute_box(full)
    else:
        boxes = [absolute_box(g["group"]) for g in groups]
        if boxes:
            fx = min(b[0] for b in boxes)
            fy = min(b[1] for b in boxes)
            fw = max(b[0] + b[2] for b in boxes) - fx
            fh = max(b[1] + b[3] for b in boxes) - fy
        else:
            fx = fy = fw = fh = 0.0
    # reveal order = exit effects of MAIN sequence; for interactive-seq numbered-box covers, use numbered 1..4 order
    main_exits = [a for a in slide.get("animations") or [] if a.get("cls") == "exit"      # any exit effect opens the block
                  and a.get("target_id") in by_gid]
    inter_exits = [a for a in slide.get("interactive_animations") or [] if a.get("cls") == "exit"
                   and a.get("target_id") in by_gid]
    conf = 0.97
    if main_exits:
        ordered = [by_gid[a["target_id"]] for a in sorted(main_exits, key=lambda a: a["order"])]
        if len(ordered) != len(groups):
            ctx.reasons.append(f"{len(ordered)} exit effects for {len(groups)} covers")
            conf = 0.6
    elif inter_exits and layout_kind == "numbered":
        # Numbered-box covers may trigger each quarter independently via interactiveSeq; click 1..4 in numbered order
        ordered = sorted(groups, key=lambda g: g["number"])
        if len(inter_exits) != len(groups):
            ctx.reasons.append(f"{len(inter_exits)} interactive exit effects for {len(groups)} covers")
            conf = 0.75
    else:
        ordered = sorted(groups, key=lambda g: g["number"])
        ctx.reasons.append("no animation data in this upload (re-upload the deck); reveal order taken from the badge numbers")
        conf = 0.8
    if [g["number"] for g in ordered] != list(range(1, len(ordered) + 1)):
        ctx.reasons.append("animation order does not match the badge numbers 1..4")
        conf = min(conf, 0.6)
    prompt_lines = []
    for s in _text_shapes(slide):
        if s["id"] in gids or (gids & set(s.get("path_ids") or [])) or _NUMBER_BADGE_RE.match(s["text"].strip()):
            continue
        prompt_lines.append(" ".join(_lines(s["text"])))
    raw_prompt = " ".join(prompt_lines).strip()
    raw_prompt = re.sub(r"^\s*(?:Q\.?\s*)?\d+\s*[.):]\s*", "", raw_prompt).strip()
    prompt, title_scores = _parse_reveal_scores_from_title(raw_prompt)
    prompt = prompt or "What is hidden in this picture?"      # many reveal slides carry only their number
    steps = []
    for k, g in enumerate(ordered, start=1):
        gx, gy, gw, gh = absolute_box(g["group"])
        cx, cy = gx + gw / 2.0, gy + gh / 2.0
        pos = ("top" if cy < fy + fh / 2.0 else "bottom") + "-" + ("left" if cx < fx + fw / 2.0 else "right")
        c_val, w_val = g["correct"], g["wrong"]
        if c_val is None and k - 1 < len(title_scores):
            c_val, w_val = title_scores[k - 1]
        step_dict: Dict[str, Any] = {"step": k, "cover": g["cover"], "position": pos}
        if c_val is not None:
            step_dict["correct"] = c_val
        if w_val is not None:
            step_dict["wrong"] = w_val
        steps.append(step_dict)
    if len({s["position"] for s in steps}) != len(steps):
        ctx.reasons.append("two covers share a position")
        conf = min(conf, 0.6)
    answer, expl = ctx.answer()
    if not answer:
        ctx.reasons.append("no answer found")
        conf = min(conf, 0.5)
    full_url = full.get("media_url") if full else None
    payload = {"type": FMT_IMAGE_REVEAL, "prompt": prompt, "full_image": full_url,
               "timer_seconds": ctx.timer_seconds(), "reveal_steps": steps, "answer": answer}
    if full is None or not full_url:
        ctx.reasons.append("no full image found")
        conf = min(conf, 0.6)
    q_urls = [full_url] if full_url else []
    a_urls = _urls(ctx.answer_images())
    all_imgs = list(dict.fromkeys(q_urls + a_urls))
    res = _result(ctx, FMT_IMAGE_REVEAL, payload, conf, prompt, answer, expl)
    # Exclude cover artwork and timer poster from question_images / image_refs (only full picture belongs to question)
    res["question_images"] = q_urls
    res["image_refs"] = all_imgs
    res["raw_media_refs"] = list(dict.fromkeys(all_imgs + res.get("video_refs", []) + res.get("audio_refs", [])))
    return res


# ------------------------------------------------------------------------------------------------ CONNECT


def is_connect(ctx: Ctx) -> bool:
    for s in ctx.slides:
        for sh in _text_shapes(s):
            if any(_CONNECT_TITLE_RE.match(l) for l in _lines(sh["text"])[:1]):
                return True
    if ctx.unit.section == "AUDIENCE" and len(ctx.question_images()) < 3:
        return False
    if ctx.question_videos() and len(ctx.question_images()) < 2:
        return False                    # a clip question that comes after a Connect round
    text = " ".join(s["text"] for s in ctx.all_text_shapes())
    if len(ctx.question_images()) >= 3 and _CONNECT_ASK_RE.search(text) and len(text.split()) <= 15:
        return True
    return bool(_CONNECT_ROUND_RE.search(ctx.round_name))


_CLUE_BOX_MIN = 0.9 * 914400


def _is_clue_box(shape: Dict[str, Any]) -> bool:
    """A box drawn on the Connect line that holds only a number or one word ("10", "6453"): a clue. A question number stands
    in the title or a small text box, or has a full stop."""
    t = (shape.get("text") or "").strip()
    _, _, w, h = absolute_box(shape)
    return bool(re.fullmatch(r"\d[\d,.]*\d|\d", t)) and w >= _CLUE_BOX_MIN and h >= _CLUE_BOX_MIN \
        and bool(re.match(r"(?:rounded )?rectangle|oval|flowchart", (shape.get("name") or "").strip(), re.I))


def _drawn_clues(slide: Dict[str, Any]) -> int:
    """Shapes without text drawn beside the pictures (two ovals, coloured stripes): clues the import cannot store. The big
    frame that joins the clues, lines, and patches that hide part of a picture do not count."""
    shapes = [s for s in slide.get("shapes") or [] if not s.get("path_ids")]
    others = [absolute_box(s) for s in shapes if s.get("type") in ("PICTURE", "MEDIA", "GROUP") or (s.get("text") or "").strip()]
    out = 0
    for s in shapes:
        if s.get("type") not in ("TEXT_BOX", "AUTO_SHAPE") or (s.get("text") or "").strip() or not re.match(
                r"(?:rounded )?rectangle|oval", (s.get("name") or "").strip(), re.I):
            continue
        x, y, w, h = absolute_box(s)
        if min(w, h) < 0.4 * 914400 or max(w, h) < 1.2 * 914400 or max(w, h) > 4.5 * 914400:
            continue
        if any(x < ox + ow and ox < x + w and y < oy + oh and oy < y + h for ox, oy, ow, oh in others):
            continue
        out += 1
    return out


def extract_connect(ctx: Ctx) -> Dict[str, Any]:
    pics = ctx.question_images()
    vids = ctx.question_videos()
    items = [{"order": i, "image": p["media_url"]} for i, p in enumerate(pics, start=1)]
    hint_parts = []
    for s in ctx.all_text_shapes():
        t = " ".join(_lines(s["text"]))
        if _is_clue_box(s):
            hint_parts.append(t)
            continue
        if re.match(r"^\W*\d{1,2}\s*[.)]\s*connect\b", t, re.I):
            t = re.sub(r"^\W*\d{1,2}\s*[.)]\s*", "", t)            # "*13. Connect to a bank"
        if not t or _CONNECT_TITLE_RE.match(t) and len(t.split()) <= 2 or _NUMBER_BADGE_RE.match(t) or _LARGER_IMAGE_RE.match(t):
            continue
        if len(t.split()) < 2:
            continue                      # "MIX" style tags
        if not is_connect_clue_text(t):
            continue                      # the title block, the instruction, "Question for our Audience"
        hint_parts.append(t)
    hint = " / ".join(h for h in hint_parts if h) or None
    answer, expl = ctx.answer()
    raw_notes_1 = ctx.first.get("speaker_notes") or ""
    if raw_notes_1 and hasattr(ctx.extractor, "_strip_data_uris"):
        raw_notes_1 = ctx.extractor._strip_data_uris(raw_notes_1)
    # The presenter's notes name the pictures, so they give the answer away: they belong to the explanation, never to the
    # question or to `item_labels` (the stage shows those on the pictures).
    known = re.sub(r"\W+", " ", expl or "").lower()
    notes = [ln for ln in _lines(raw_notes_1) if re.sub(r"\W+", " ", ln).strip().lower() not in known]
    if notes:
        expl = "\n".join([expl, *notes] if expl else notes)
    conf = 0.95
    if not answer:
        ctx.reasons.append("no answer found")
        conf = 0.5
    n = len(items)
    written = ""
    if len(items) < 2 and not vids:      # a question asked in words inside a Connect round
        long_text = [" ".join(_lines(s["text"])) for s in ctx.all_text_shapes()
                     if len(s["text"]) > 25 and "?" in s["text"] and not re.search(r"\bconnects?\b", s["text"], re.I)]
        written = ctx.extractor._parse_question_and_options(" ".join(long_text))[0] if long_text else ""
    if written:
        title = next((" ".join(_lines(s["text"])) for s in ctx.all_text_shapes()
                      if _CONNECT_TITLE_RE.match(s["text"]) and len(s["text"].split()) > 2), "")
        written = f"{title} {written}".strip() if title and title not in written else written
        conf = min(conf, 0.9)
    elif n > 9:
        ctx.reasons.append(f"{n} pictures found, more than 9")
        conf = min(conf, 0.7)
    elif n < 4:
        if vids or n >= 2:
            # a Connect with two or three clues (or a clip) is legitimate; only a single or missing clue is suspicious
            conf = min(conf, 0.9)
        else:
            ctx.reasons.append(f"only {n} picture and no video")
            conf = 0.5
    scoring = {"correct": None, "wrong": None}
    m = re.search(r"\+\s*(\d+)", ctx.rules.scoring_text or "")
    w = re.search(r"[-–]\s*(\d+)", ctx.rules.scoring_text or "")
    if m:
        scoring["correct"] = int(m.group(1))
    if w:
        scoring["wrong"] = -int(w.group(1))
    if any(_drawn_clues(s) for s in ctx.slides):
        ctx.unit.needs_review = True
        ctx.unit.review_reason = ctx.unit.review_reason or "a clue is drawn on the slide with shapes, not a picture: add it by hand"
    payload = {"type": FMT_CONNECT, "items": items, "text_hint": hint, "item_labels": [], "scoring": scoring, "answer": answer}
    q_text = written or hint or "What connects these?"
    if len(q_text) < 10:                  # "10" alone says nothing in a list or a search, and would be held as too short
        q_text = f"What connects these? {q_text}"
    return _result(ctx, FMT_CONNECT, payload, conf, q_text, answer, expl)


# ------------------------------------------------------------------------------------------------ 3 CLUE


def _clue_label(slide: Dict[str, Any]) -> Optional[Tuple[Dict[str, Any], re.Match]]:
    for s in _text_shapes(slide):
        for line in _lines(s["text"]):
            m = _CLUE_LABEL_RE.match(line)
            if m and len(line) <= 40:
                return s, m
    return None


def is_three_clue(ctx: Ctx) -> bool:
    labelled = sum(1 for s in ctx.slides if _clue_label(s))
    if len(ctx.slides) >= 2 and labelled >= 2:
        return True
    # a Three Clues round whose clue slides lost their labels is still one slide per clue
    return len(ctx.slides) >= 2 and bool(_THREE_CLUE_ROUND_RE.search(ctx.round_name))


def _keep_labelled_clues(ctx: Ctx) -> None:
    """Drop the slides in front of "Clue 1" (a number, a game instruction): they are not clues."""
    at = [i for i, s in enumerate(ctx.slides) if (_clue_label(s) or (None, None))[1] and _clue_label(s)[1].group(1) == "1"]
    if at and at[-1] > 0 and len(ctx.slides) - at[-1] >= 2:
        ctx.slides = ctx.slides[at[-1]:]
        ctx.first = ctx.slides[0]


def extract_three_clue(ctx: Ctx) -> Dict[str, Any]:
    _keep_labelled_clues(ctx)
    ladder = ctx.rules.ladder[:len(ctx.slides)] if len(ctx.rules.ladder) >= 3 else DEFAULT_LADDER
    clues: List[Dict[str, Any]] = []
    ok = True
    missing = False
    label_nos = []
    for i, s in enumerate(ctx.slides):
        found = _clue_label(s)
        label_shape = found[0] if found else None
        pts = None
        if found:
            m = found[1]
            label_nos.append(int(m.group(1)))
            if m.group(2) is not None:
                pts = (abs(int(m.group(2))), abs(int(m.group(3).replace("–", "-"))))
        text_parts = []
        for sh in _text_shapes(s):
            if label_shape is not None and sh["id"] == label_shape["id"]:
                continue
            if _NUMBER_BADGE_RE.match(sh["text"].strip()):
                continue
            text_parts.append(" ".join(_lines(sh["text"])))
        expected = ladder[i] if i < len(ladder) else None
        if pts is None:
            missing = True
            use = expected
        else:
            use = pts
            if expected is not None and pts != expected:
                ok = False
        imgs = _urls(_clue_media(s, ctx.noise, "image"))
        clues.append({"step": i + 1, "text": " ".join(text_parts).strip(),
                      "correct": use[0] if use else None, "wrong": -use[1] if use else None, "images": imgs})
    if label_nos and label_nos != list(range(1, len(label_nos) + 1)):
        ok = False
    answer, expl = ctx.answer()
    conf = 0.95
    if not ok:
        ctx.reasons.append("clue points or numbering differ from the round's ladder (typo in the deck?)")
        conf = 0.92
    if missing:
        ctx.reasons.append("some clue labels carry no points; the round's ladder was used")
    if not answer:
        ctx.reasons.append("no answer found")
        conf = 0.5
    if not label_nos:
        ctx.reasons.append("no clue labels on the slides; clues taken from the slide order")
        conf = min(conf, 0.85)
    if not all(c["text"] for c in clues):
        ctx.reasons.append("a clue slide has no text")
        conf = min(conf, 0.85)
    payload = {"type": FMT_THREE_CLUE, "clues": clues, "scoring_ladder_ok": ok, "answer": answer}
    if missing:
        payload["points_missing"] = True
    if len(clues) != 3:
        ctx.reasons.append(f"{len(clues)} clue slides, expected 3")
        conf = min(conf, 0.6)
    q_text = " ".join(f"Clue {c['step']}: {c['text'] or ('see the picture' if c['images'] else '')}" for c in clues)
    return _result(ctx, FMT_THREE_CLUE, payload, conf, q_text, answer, expl)


# ------------------------------------------------------------------------------------------------ ARRANGE ORDER


_INLINE_ARRANGE_RE = re.compile(r"^\s*([1-4A-D])[.)\]:\-]\s+(.+)$", re.S)


def _label_no(label: str) -> int:
    """Items are labelled 1-4 or A-D: both count as 1-4."""
    return int(label) if label.isdigit() else ord(label) - 64


def _label_style(slide: Dict[str, Any]) -> str:
    """"1234" or "ABCD": the one set that is printed exactly once each. Digits win when both are (items may be called A, B, C)."""
    texts = [(s.get("text") or "").strip() for s in slide.get("shapes") or [] if not is_timer_shape(s)]
    for style in ("1234", "ABCD"):
        if all(texts.count(c) == 1 for c in style):
            return style
    return "ABCD" if sum(c in texts for c in "ABCD") > sum(c in texts for c in "1234") else "1234"


def _is_label(shape: Dict[str, Any], style: str) -> bool:
    t = (shape.get("text") or "").strip()
    return len(t) == 1 and t in style


def _item_from_parts(label: int, ordered_texts: List[str], pic: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    all_lines: List[str] = []
    for txt in ordered_texts:
        all_lines.extend(_lines(txt))
    first_lines = _lines(ordered_texts[0])
    name = first_lines[0] if first_lines else ""
    value_parts = first_lines[1:]
    for extra in ordered_texts[1:]:
        value_parts.extend(_lines(extra))
    return {
        "text": name,
        "value": " ".join(value_parts).strip() or None,
        "image": pic["media_url"] if pic else None,
        "all_lines": all_lines,
        "n_shapes": len(ordered_texts),
    }


def _nearest_pic(
    anchor: Dict[str, Any], pics: List[Dict[str, Any]], used_pic_ids: set[int]
) -> Optional[Dict[str, Any]]:
    ax, ay = absolute_centre(anchor)
    best: Optional[Tuple[float, Dict[str, Any]]] = None
    for p in pics:
        if id(p) in used_pic_ids:
            continue
        px, py = absolute_centre(p)
        dist = (px - ax) ** 2 + (py - ay) ** 2
        if best is None or dist < best[0]:
            best = (dist, p)
    return best[1] if best else None


def _arrange_items_with_claimed(slide: Dict[str, Any]) -> Tuple[Dict[int, Dict[str, Any]], int, set[int]]:
    """Extract {label: {text, value, image, ...}} from grouped shapes, falling back to ungrouped spatial labels."""
    shapes = slide.get("shapes") or []
    style = _label_style(slide)
    groups: Dict[int, List[Dict[str, Any]]] = {}
    for s in shapes:
        pid = (s.get("path_ids") or [None])[0]
        if pid is not None and s.get("type") != "GROUP":
            groups.setdefault(pid, []).append(s)

    items: Dict[int, Dict[str, Any]] = {}
    claimed_shape_ids: set[int] = set()
    used_pic_ids: set[int] = set()

    for _pid, members in groups.items():
        texts = [m for m in members if m.get("type") == "TEXT_BOX" and (m.get("text") or "").strip() and not is_timer_shape(m)]
        label_shapes = [t for t in texts if _is_label(t, style)]
        if len(label_shapes) != 1:
            continue
        label = _label_no(label_shapes[0]["text"].strip())
        others = _reading_order([t for t in texts if t is not label_shapes[0]])
        if not others:
            continue
        pic = next((m for m in members if m.get("type") == "PICTURE" and m.get("media_url") and not is_timer_shape(m)), None)
        items[label] = _item_from_parts(label, [o["text"] for o in others], pic)
        for m in members:
            claimed_shape_ids.add(id(m))
        if pic is not None:
            used_pic_ids.add(id(pic))

    if len(items) < 4:
        # Spatial fallback for decks where 1-4 badges, labels, or pictures were left ungrouped.
        ungrouped_pics = [
            s for s in shapes
            if s.get("type") == "PICTURE" and s.get("media_url") and not is_timer_shape(s)
            and id(s) not in used_pic_ids and not s.get("path_ids")
        ]
        ungrouped_texts = [s for s in _text_shapes(slide) if id(s) not in claimed_shape_ids and not s.get("path_ids")]

        # Pass A: inline "1. Name" / "2) Name" text shapes.
        for t in _reading_order(ungrouped_texts):
            m = _INLINE_ARRANGE_RE.match((t.get("text") or "").strip())
            if not m:
                continue
            label = _label_no(m.group(1))
            if label in items:
                continue
            body = m.group(2).strip()
            if not body:
                continue
            pic = _nearest_pic(t, ungrouped_pics, used_pic_ids)
            items[label] = _item_from_parts(label, [body], pic)
            claimed_shape_ids.add(id(t))
            if pic is not None:
                used_pic_ids.add(id(pic))

        # Pass B: standalone "1".."4" ungrouped badge shapes paired with closest ungrouped item text + picture.
        if len(items) < 4:
            badges = [t for t in ungrouped_texts if id(t) not in claimed_shape_ids and _is_label(t, style)]
            badge_labels = {_label_no(b["text"].strip()): b for b in badges}
            badge_ids = {id(b) for b in badges}
            candidates = [
                t for t in _reading_order(ungrouped_texts)
                if id(t) not in claimed_shape_ids and id(t) not in badge_ids
                and not _NUMBER_BADGE_RE.match((t.get("text") or "").strip())
            ]
            # Exclude top title stem when there are >= 5 candidate text boxes (prompt + 4 items).
            if len(candidates) >= len(badge_labels) + 1 and candidates:
                candidates = candidates[1:]
            used_cand_ids: set[int] = set()
            for label in sorted(badge_labels):
                if label in items or not candidates:
                    continue
                badge = badge_labels[label]
                bx, by = absolute_centre(badge)
                avail_cands = [c for c in candidates if id(c) not in used_cand_ids]
                if not avail_cands:
                    continue
                best_txt = min(avail_cands, key=lambda c: (absolute_centre(c)[0] - bx) ** 2 + (absolute_centre(c)[1] - by) ** 2)
                pic = _nearest_pic(best_txt, ungrouped_pics, used_pic_ids)
                items[label] = _item_from_parts(label, [best_txt["text"]], pic)
                claimed_shape_ids.update({id(badge), id(best_txt)})
                used_cand_ids.add(id(best_txt))
                if pic is not None:
                    used_pic_ids.add(id(pic))

    inline_labels = sum(
        1 for s in _text_shapes(slide)
        if _INLINE_ARRANGE_RE.match((s.get("text") or "").strip())
    )
    n_labels = sum(1 for s in _text_shapes(slide) if _is_label(s, style)) + inline_labels
    return items, n_labels, claimed_shape_ids


def _arrange_items(slide: Dict[str, Any]) -> Tuple[Dict[int, Dict[str, Any]], int]:
    """Items bound by GROUP membership (with ungrouped spatial fallback): {label: {text, value, image}}, label count."""
    items, n_labels, _ = _arrange_items_with_claimed(slide)
    return items, n_labels


def _norm_words(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip().lower()


def _arrange_name_and_value(q: Dict[str, Any], a: Dict[str, Any]) -> Tuple[str, Optional[str]]:
    """The item's full name (from the question slide, where the name is alone, so a name wrapped over two lines such as
    'T M' / 'Thomas Isaac' stays whole) and its reveal value (the answer slide's lines after that name)."""
    q_lines = q.get("all_lines") or [q["text"]]
    # on the question slide the name sits alone in its shape (one shape = the whole name); otherwise only its first line
    name = " ".join(q_lines) if q.get("n_shapes", 1) == 1 else q["text"]
    name = re.sub(r"\s+", " ", name).strip()
    value = a.get("value") or q.get("value")
    a_lines = a.get("all_lines") or []
    acc = ""
    for i, line in enumerate(a_lines):
        acc = (acc + " " + line).strip()
        if _norm_words(acc) == _norm_words(name):
            value = " ".join(a_lines[i + 1:]).strip() or None
            break
    return name, value


def is_arrange(ctx: Ctx) -> bool:
    shapes = ctx.all_text_shapes()
    first_text = " ".join(s["text"] for s in shapes)
    style = _label_style(ctx.first)
    labels = sum(
        1 for s in shapes
        if _is_label(s, style) or _INLINE_ARRANGE_RE.match((s["text"] or "").strip())
    )
    if _ARRANGE_ROUND_RE.search(ctx.round_name):
        return True
    return labels >= 4 and bool(_ARRANGE_WORDS_RE.search(first_text) or _ARRANGE_RANGE_RE.search(first_text))


def _order_by_place(slide: Optional[Dict[str, Any]]) -> List[int]:
    """The four labels in the order they stand on the answer slide (left to right, or top to bottom). [] when unclear."""
    if not slide:
        return []
    labels: Dict[int, Tuple[float, float]] = {}
    style = _label_style(slide)
    for s in _text_shapes(slide):
        if _is_label(s, style):
            n = _label_no(s["text"].strip())
            if n in labels:
                return []
            labels[n] = absolute_centre(s)
    if sorted(labels) != [1, 2, 3, 4]:
        return []
    spread = [max(p[ax] for p in labels.values()) - min(p[ax] for p in labels.values()) for ax in (0, 1)]
    ax = 0 if spread[0] >= spread[1] else 1
    if spread[1 - ax] > spread[ax] * 0.35:                 # a two by two block has no single direction
        return []
    return sorted(labels, key=lambda n: labels[n][ax])


def _names_moved(items_q: Dict[int, Dict[str, Any]], items_a: Dict[int, Dict[str, Any]]) -> bool:
    """True when a label carries another item on the answer slide than on the question slide."""
    norm = lambda t: re.sub(r"\W+", "", (t or "").lower())
    names = {n: norm(" ".join(it.get("all_lines") or [it.get("text") or ""])) for n, it in items_q.items()}
    for n, it in items_a.items():
        own, there = names.get(n) or "", norm(" ".join(it.get("all_lines") or [it.get("text") or ""]))
        if not own or not there or own[:10] in there or there[:10] in own:
            continue
        if any(o != n and nm and (nm[:10] in there or there[:10] in nm) for o, nm in names.items()):
            return True
    return False


def extract_arrange(ctx: Ctx) -> Dict[str, Any]:
    slide = next((s for s in ctx.slides if _arrange_items_with_claimed(s)[1] >= 3), ctx.first)
    items_q, n_labels, claimed_q = _arrange_items_with_claimed(slide)
    items_a, _, _ = _arrange_items_with_claimed(ctx.ans) if ctx.ans else ({}, 0, set())
    conf = 0.95
    if sorted(items_q) != [1, 2, 3, 4]:
        ctx.reasons.append(f"{len(items_q)} complete label/name groups found (of {n_labels} labels); items must be grouped")
        conf = 0.4
    title_parts = []
    for s in _text_shapes(slide):
        if s.get("path_ids") or id(s) in claimed_q:
            continue
        t = " ".join(_lines(s["text"]))
        if _NUMBER_BADGE_RE.match(t) or _is_label(s, _label_style(slide)):
            continue
        title_parts.append(t)
    title = re.sub(r"^\s*\d{1,2}\s*[.)]\s+", "", " ".join(title_parts).strip())
    direction = direction_from_title(title)
    items = []
    for label in sorted(items_q):
        q = items_q[label]
        a = items_a.get(label, {})
        name, value = _arrange_name_and_value(q, a)
        items.append({"label": label, "text": name, "value": value, "value_num": parse_value(value) if value else None,
                      "image": q.get("image") or a.get("image")})
    nums = [it["value_num"] for it in items]
    correct_order: List[int] = []
    order_source = "none"
    by_value: List[int] = []
    if len(items) == 4 and all(n is not None for n in nums) and len(set(nums)) == 4 and direction:
        by_value = [it["label"] for it in sorted(items, key=lambda it: it["value_num"], reverse=(direction == "desc"))]
    by_place = _order_by_place(ctx.ans) if len(items) == 4 else []
    if by_place and by_place != [1, 2, 3, 4] and by_place == _order_by_place(slide):
        by_place = []                                       # the labels stood like this on the question slide already
    if by_place and _names_moved(items_q, items_a):
        ctx.reasons.append("a label stands for another item on the answer slide: check the order")
        conf = min(conf, 0.6)
    if by_place and (by_place == by_value or not by_value):
        correct_order, order_source = by_place, "computed"
        if not by_value and by_place == [1, 2, 3, 4]:
            ctx.reasons.append("the answer slide shows the items in the same order as the question")
            conf = min(conf, 0.9)
    elif by_place and by_place != [1, 2, 3, 4]:
        correct_order, order_source = by_place, "computed"
        ctx.reasons.append("the order on the answer slide does not follow the printed values: please check")
        conf = min(conf, 0.6)
    elif by_value:
        correct_order, order_source = by_value, "computed"
    elif len(items) == 4 and ctx.ans:
        # Infer sequence from answer slide text when item values are non-numeric
        ans_blob = (ctx.ans.get("extracted_text") or "").lower()
        positions: List[Tuple[int, int]] = []
        for it in items:
            name_low = (it["text"] or "").strip().lower()
            pos = ans_blob.find(name_low) if name_low else -1
            if pos >= 0:
                positions.append((pos, it["label"]))
        if len(positions) == 4 and len({p for p, _ in positions}) == 4:
            inferred = [lbl for _, lbl in sorted(positions)]
            if inferred != [1, 2, 3, 4] or "->" in ans_blob or "→" in ans_blob or "order:" in ans_blob:
                correct_order = inferred
                order_source = "computed"
    if len(items) == 4 and order_source == "none":
        why = []
        if any(n is None for n in nums):
            why.append("a reveal value could not be read as a number")
        elif len(set(nums)) != 4:
            why.append("two reveal values are equal")
        if not direction:
            why.append("sort direction not stated in the title")
        ctx.reasons.append("correct order not stated and not computable: " + "; ".join(why) + " (enter it by hand)")
        conf = min(conf, 0.65)
    scoring = {"all_correct": 20, "two_correct": 10, "one_correct": 5}
    names_by_label = {it["label"]: it["text"] for it in items}
    ordered = [names_by_label[l] for l in correct_order] if correct_order else []
    answer = " → ".join(ordered) if correct_order else "Correct order not recorded"
    payload = {"type": FMT_ARRANGE_ORDER, "prompt": title, "direction": direction, "timer_seconds": ctx.timer_seconds(),
               "scoring": scoring, "items": items, "correct_order": correct_order, "order_source": order_source,
               "answer": answer}
    # the question lists the items as the slide shows them (1, 2, 3, 4); the correct order is the ANSWER only
    q_text = (title + " " + ", ".join(names_by_label[l] for l in sorted(names_by_label))).strip()
    return _result(ctx, FMT_ARRANGE_ORDER, payload, conf, q_text, answer, extra={"order_source": order_source})


# ------------------------------------------------------------------------------------------------ MCQ


def _strip_option_letters(lines: List[str]) -> Optional[List[str]]:
    """["A. dry", "B. sweet", ...] -> ["dry", "sweet", ...] when every line carries the next letter A, B, C...; else None."""
    out = []
    for i, l in enumerate(lines):
        m = _OPTION_LETTER_RE.match(l) or _LOOSE_OPTION_RE.match(l)
        if not m or m.group(1).upper() != chr(65 + i):
            return None
        out.append(m.group(2).strip())
    return out if len(out) >= 2 else None


def _mcq_split(ctx: Ctx) -> Tuple[str, List[str], bool]:
    """(stem, option texts, letters_were_printed) from the question slides' text, or ('', [], False)."""
    shapes = []
    for s in ctx.slides:
        shapes.extend(_text_shapes(s))
    texts = []
    for sh in shapes:
        t = sh["text"].strip()
        if _PUNCT_BADGE_RE.match(t) or _LARGER_IMAGE_RE.match(t):          # '3.', '14.*'; a bare '100' may be an option
            continue
        texts.append(t)
    # options in their own shape: all lines short, 3-6 lines, not the first (stem) shape
    for t in texts[1:]:
        ls = _lines(t)
        if 3 <= len(ls) <= 6 and all(len(l) <= 80 and not l.endswith("?") for l in ls):
            stem = " ".join(" ".join(_lines(x)) for x in texts if x is not t)
            stripped = _strip_option_letters(ls)
            return stem.strip(), stripped or ls, stripped is not None
    # options as separate one-line shapes after the stem shape
    if len(texts) >= 3 and len(_lines(texts[0])) >= 1:
        tail = texts[1:]
        if 2 <= len(tail) <= 6 and all(len(_lines(x)) == 1 and len(x) <= 80 and not x.endswith('?') for x in tail):
            tail = [x.strip() for x in tail]
            stripped = _strip_option_letters(tail)
            return _lines(texts[0])[0] if len(_lines(texts[0])) == 1 else ' '.join(_lines(texts[0])), stripped or tail, \
                stripped is not None
    flat = [l for t in texts for l in _lines(t)]
    lettered = [i for i, l in enumerate(flat) if _OPTION_LETTER_RE.match(l)]
    if len(lettered) >= 2:
        opts = [_OPTION_LETTER_RE.match(flat[i]).group(2).strip() for i in lettered]
        stem = " ".join(flat[:lettered[0]])
        return stem.strip(), opts, True
    qi = max((i for i, l in enumerate(flat) if l.endswith("?") or l.endswith(":")), default=None)
    if qi is not None and 2 <= len(flat) - qi - 1 <= 6:
        return " ".join(flat[:qi + 1]), flat[qi + 1:], False
    # a question that ends in a full stop: "... Identify the hospital chain." and then three short lines
    if 4 <= len(flat) <= 7 and len(flat[0]) >= 40 and _CLEAR_ASK_RE.search(flat[0]) and flat[0].endswith(".") \
            and all(len(l.split()) <= 6 and not re.search(r"[.?!:]$", l) for l in flat[1:]):
        return flat[0], flat[1:], False
    return "", [], False


# A deck that marks the right option in its own text: "Erin Brockovich (Correct)", "1930 (Correct)".
_CORRECT_MARK_RE = re.compile(r"\s*\(\s*correct(?:\s+answer)?\s*\)\s*", re.I)


def _marked_option(opts: List[str]) -> Optional[int]:
    """Index of the one option carrying a "(Correct)" marker, or None (no marker, or more than one)."""
    marked = [i for i, o in enumerate(opts) if _CORRECT_MARK_RE.search(o)]
    return marked[0] if len(marked) == 1 else None


_opt_norm = lambda x: re.sub(r"\W+", "", (x or "").lower())


def _lettered_answer(ctx: Ctx, opts: List[str]) -> Optional[Tuple[str, str]]:
    """(letter, text) when some answer-slide shape reads "C. goods transported in bulk" and that text is option C.

    For decks whose answer slide repeats the question word first ("FREIGHT", then "C. ..."), so the letter is not
    in the first shape. The text must match the option with that letter: a lettered sub-answer ("A. Pay parity" for
    a three-part question) is not an option and does not count."""
    if not ctx.ans:
        return None
    for sh in _text_shapes(ctx.ans):
        m = _ANSWER_LETTER_RE.match(" ".join(_lines(sh["text"])))
        if not m:
            continue
        idx, body = ord(m.group(1).upper()) - 65, _opt_norm(m.group(2))
        if body and idx < len(opts) and (body == _opt_norm(opts[idx]) or body in _opt_norm(opts[idx])
                                         or _opt_norm(opts[idx]) in body):
            return m.group(1).upper(), m.group(2).strip()
    return None


def _option_named(opts: List[str], answer: str) -> Optional[int]:
    """Index of the one option the answer names: the same words, or a small spelling difference."""
    a = _opt_norm(re.sub(r"^\s*[A-F]\s*[.)]\s+", "", answer or ""))
    if not a:
        return None
    same = [i for i, o in enumerate(opts) if _opt_norm(o) == a]
    if same:
        return same[0] if len(same) == 1 else None
    if len(a) < 6:
        return None
    digits = lambda t: re.findall(r"\d+", t)
    close = [(difflib.SequenceMatcher(None, _opt_norm(o), a, autojunk=False).ratio(), i) for i, o in enumerate(opts)
             if digits(o) == digits(answer)]
    close.sort(reverse=True)
    if close and close[0][0] >= 0.85 and (len(close) == 1 or close[0][0] - close[1][0] > 0.05):
        return close[0][1]
    return None


def _bold_option(ctx: Ctx, stem: str, opts: List[str]) -> Optional[int]:
    """Index of the choice the answer slide marks only by making it bold: that slide repeats the question and every choice, and
    exactly one choice is bold there that was not bold on the question slide."""
    if not ctx.ans or not 2 <= len(opts) <= 6:
        return None
    boxes = _text_shapes(ctx.ans)
    said = _opt_norm(" ".join(b["text"] for b in boxes))
    if len(_opt_norm(stem)) < 20 or _opt_norm(stem) not in said:
        return None
    key = lambda t: _opt_norm(re.sub(r"^\s*\(?[A-F][.)]\s*", "", t))
    lines = {key(ln) for b in boxes for ln in _lines(b["text"])}
    if not all(key(o) in lines for o in opts):
        return None
    bold = {key(ln) for b in boxes for ln in b.get("bold_lines") or []}
    before = {key(ln) for s in ctx.slides for b in _text_shapes(s) for ln in b.get("bold_lines") or []}
    hit = [i for i, o in enumerate(opts) if key(o) in bold - before]
    return hit[0] if len(hit) == 1 else None


def is_mcq(ctx: Ctx) -> bool:
    _stem, _opts, _printed = _mcq_split(ctx)
    if _bold_option(ctx, _stem, _opts) is not None:
        return True
    if 2 <= len(_opts) <= 6 and _marked_option(_opts) is not None:
        return True            # options + "(Correct)" marker: an MCQ even without a letter on the answer slide
    if _printed and 2 <= len(_opts) <= 6 and _lettered_answer(ctx, _opts) is not None:
        return True            # "A. ... B. ..." options and "C. <option C>" somewhere on the answer slide
    if not ctx.ans:
        return False
    first = " ".join(_lines(" ".join(s["text"] for s in _text_shapes(ctx.ans))))[:200]
    if _ANSWER_LETTER_RE.match(first):
        stem, opts, _ = _mcq_split(ctx)
        lettered = sum(bool(_ANSWER_LETTER_RE.match(ln)) for s in _text_shapes(ctx.ans) for ln in _lines(s["text"]))
        # "A. Handshake B. Phishing" on the answer slide answers a question in parts, it does not name one choice
        return len(opts) >= 2 and lettered < 2 and not any(o.rstrip().endswith("?") or len(o.strip()) < 2 for o in opts)
    if 3 <= len(_opts) <= 6 and _CLEAR_ASK_RE.search(_stem) and not any("?" in o for o in _opts):
        # choices without printed letters (PowerPoint adds A, B, C itself, so they are not in the text): the answer must be
        # one of them, and only one
        if _option_named(_opts, ctx.answer()[0]) is not None:
            return True
    return bool(_MCQ_ROUND_RE.search(ctx.round_name)) and bool(_mcq_split(ctx)[1])


def extract_mcq(ctx: Ctx) -> Dict[str, Any]:
    stem, opts, printed = _mcq_split(ctx)
    marked = _marked_option(opts)
    opts = [_CORRECT_MARK_RE.sub(" ", o).strip() for o in opts]
    stem = _CORRECT_MARK_RE.sub(" ", stem).strip()
    ans_text = " ".join(" ".join(_lines(s["text"])) for s in _text_shapes(ctx.ans)) if ctx.ans else ""
    bold = _bold_option(ctx, stem, opts)
    if bold is not None:
        ans_text = opts[bold]              # the slide repeats the whole question; only the bold choice is the answer
    m = _ANSWER_LETTER_RE.match(ans_text) if bold is None else None
    letter = m.group(1).upper() if m else (chr(65 + bold) if bold is not None else None)
    ans_body = (m.group(2) if m else ans_text).strip()
    if letter is None and printed:
        la = _lettered_answer(ctx, opts)
        if la:
            letter, ans_body = la
            ans_text = ans_body          # the answer is the option, not the repeated question word ("FREIGHT")
    stem = re.sub(r"^\s*(?:Q\s*)?\d{1,2}\s*[.)]\s+", "", stem)
    options = [{"letter": chr(65 + i), "text": o} for i, o in enumerate(opts)]
    named = _option_named(opts, ans_body)
    if named is not None and (letter is None or ord(letter) - 65 == named):
        letter = letter or options[named]["letter"]
        if _opt_norm(ans_body).startswith(_opt_norm(options[named]["text"])):
            options[named]["text"] = ans_body               # the choice was cut at a line break
        ans_body = options[named]["text"]
        ans_text = f"{letter}. {ans_body}" if m else ans_body       # a printed "A. Joint Accounts" keeps its letter
    conf = 0.95
    norm = lambda x: re.sub(r"\W+", "", x.lower())
    if letter:
        idx = ord(letter) - 65
        if idx >= len(options):
            ctx.reasons.append(f"answer letter {letter} but only {len(options)} options")
            conf = 0.5
        elif ans_body and norm(ans_body) != norm(options[idx]["text"]) and norm(ans_body) not in norm(options[idx]["text"]) \
                and norm(options[idx]["text"]) not in norm(ans_body):
            ctx.reasons.append("answer text does not match the option for that letter")
            conf = 0.6
    elif marked is not None and marked < len(options):
        letter = options[marked]["letter"]
        if ans_body and norm(ans_body) != norm(options[marked]["text"]) and norm(ans_body) not in norm(options[marked]["text"]) \
                and norm(options[marked]["text"]) not in norm(ans_body):
            ctx.reasons.append("the option marked (Correct) does not match the answer slide")
            conf = 0.6
    else:
        match = [o["letter"] for o in options if norm(o["text"]) == norm(ans_body) and ans_body]
        if len(match) == 1:
            letter = match[0]
            conf = 0.85
            ctx.reasons.append("correct letter found by matching the answer text")
        else:
            ctx.reasons.append("could not tell which option is correct")
            conf = 0.5
    star = False
    for s in ctx.slides:
        for sh in _text_shapes(s):
            mm = _NUMBER_BADGE_RE.match(sh["text"].strip())
            if mm and mm.group(2) == "*":
                star = True
        if (s.get("metadata_json") or {}).get("has_star_shape"):
            star = True
    if len(options) < 2:
        ctx.reasons.append("fewer than 2 options")
        conf = 0.4
    payload = {"type": FMT_MCQ, "prompt": stem, "options": options, "correct_letter": letter, "letters_inferred": not printed,
               "star": star}
    answer = ans_text.strip() or (f"{letter}. {options[ord(letter) - 65]['text']}" if letter and ord(letter) - 65 < len(options) else "")
    opt_list = [f"{o['letter']}) {o['text']}" for o in options]
    return _result(ctx, FMT_MCQ, payload, conf, stem, answer, options=opt_list or None)


# ------------------------------------------------------------------------------------------------ LONG VISUAL CONNECT


def is_lvc(ctx: Ctx) -> bool:
    """The unit is a whole LVC round (slide_roles found it with lvc.find_lvc_rounds before the question walk)."""
    return getattr(ctx.unit, "lvc", None) is not None


def _slide_text_without_number(slide: Optional[Dict[str, Any]]) -> str:
    """The text of a clue / reveal slide without its "N." label (the label repeats on some decks' reveal slides)."""
    if not slide:
        return ""
    lines = []
    for sh in _text_shapes(slide):
        for line in _lines(sh["text"]):
            if _NUMBER_BADGE_RE.match(line) or _PUNCT_BADGE_RE.match(line):
                continue
            lines.append(re.sub(r"^\s*\d{1,2}\s*[.)]\s+", "", line).strip())
    return " ".join(l for l in lines if l).strip()


def _lvc_clue_text(slide: Optional[Dict[str, Any]]) -> str:
    """Clue / reveal text for one LVC slide: strips 'N.' labels and glitching 'SET n' headers, tidies tabs, and keeps
    separate text boxes separated by newlines so headings do not smash into body paragraphs."""
    if not slide:
        return ""
    from backend.app.services.ingestion.lvc import clean_clue_line

    shape_blocks: List[str] = []
    for sh in _text_shapes(slide):
        parts: List[str] = []
        for line in _lines(sh["text"]):
            if _NUMBER_BADGE_RE.match(line) or _PUNCT_BADGE_RE.match(line):
                continue
            without_num = re.sub(r"^\s*\d{1,2}\s*[.)]\s+", "", line).strip()
            cleaned = clean_clue_line(without_num)
            if cleaned:
                parts.append(cleaned)
        if parts:
            shape_blocks.append(" ".join(parts))
    return "\n".join(shape_blocks).strip()


def extract_lvc(ctx: Ctx) -> Dict[str, Any]:
    """One row for the round: sets of numbered clues (pictures and/or text, each with its own reveal answer when the
    deck reveals them) and the theme answer. Clue count, set count and set sizes come from the slides."""
    r = ctx.unit.lvc
    by_no = ctx.by_no
    ctx.reasons.extend(r.reasons)
    sets_out: List[Dict[str, Any]] = []
    by_set: Dict[Optional[int], List[Dict[str, Any]]] = {}
    missing_answer = 0
    # a picture on 3+ clue slides of the round is the round's own furniture (logo, frame), not a clue
    per_clue = {}
    for c in r.clues:
        for u in _urls(_clue_media(by_no[c.slide], ctx.noise, "image")) if by_no.get(c.slide) else []:
            per_clue.setdefault(u, set()).add(c.n)
    round_art = {u for u, ns in per_clue.items() if len(ns) >= 3}
    for c in r.clues:
        s = by_no.get(c.slide)
        a = by_no.get(c.answer_slide) if c.answer_slide is not None else None
        clue = {"n": c.n, "images": [u for u in (_urls(_clue_media(s, ctx.noise, "image")) if s else []) if u not in round_art],
                "text": _lvc_clue_text(s),
                "answer": _lvc_clue_text(a),
                "answer_images": _urls(_clue_media(a, ctx.noise, "image")) if a else []}
        if a is not None and not clue["answer"]:
            # a picture-only reveal answer: keep its alt text (usually an image-search caption) as evidence for a
            # person or the vision step; it is never copied into `answer`
            alts = [sh.get("alt_text") for sh in _clue_media(a, ctx.noise, "image") if sh.get("alt_text")]
            if alts:
                clue["answer_alt_text"] = alts[0]
        if not clue["images"] and not clue["text"]:
            ctx.reasons.append(f"clue {c.n} has no picture or text")
        if a is None:
            missing_answer += 1
        by_set.setdefault(c.set_no, []).append(clue)
    if r.sets:
        for st in r.sets:
            sets_out.append({"set_no": st.set_no, "points": st.points, "wrong": st.wrong, "clues": by_set.get(st.set_no, [])})
        stray = by_set.get(None)
        if stray:                    # clues before the first set header: their own set, so nothing is dropped
            sets_out.insert(0, {"set_no": 0, "points": None, "wrong": None, "clues": stray})
    else:
        sets_out.append({"set_no": 1, "points": None, "wrong": None, "clues": by_set.get(None, [])})
    theme = _slide_text_without_number(ctx.ans)       # the whole theme slide ("Word | in | three lines!"), not line 1
    expl = ""
    if not theme:
        ctx.reasons.append("no theme answer")
    from backend.app.services.ingestion.lvc import SET_RE
    rules_text = " ".join(t for t in (_slide_text_without_number(by_no.get(n)) for n in r.preamble_slides if by_no.get(n))
                          if t and not SET_RE.match(t)).strip()          # set headers are not rules
    n_clues = len(r.clues)
    clue_texts = [c["text"].replace("\n", " ") for st in sets_out for c in st["clues"] if c["text"]]
    q_text = f"Long Visual Connect: what connects these {n_clues} clues?"
    if clue_texts:
        q_text += " " + " / ".join(clue_texts)
    conf = 0.92
    if r.reasons or not theme:
        conf = 0.75 if theme else 0.5
    if missing_answer and missing_answer < n_clues:
        ctx.reasons.append(f"{missing_answer} of {n_clues} clues have no reveal answer")
    payload = {"type": FMT_LVC, "theme_answer": theme, "sets": sets_out, "rules_text": rules_text[:600] or None,
               "clue_count": n_clues, "set_count": len([st for st in sets_out if st["clues"]]),
               "stated_clue_count": r.stated_count, "signals": list(r.signals)}
    from backend.app.services.ingestion.lvc import per_clue_answers
    payload["per_clue_answers"] = per_clue_answers(payload)   # NONE = theme only: still served, the UI/export say so
    if r.reveal_answers:
        payload["reveal_answers"] = list(r.reveal_answers)     # shown in order, not tied to a clue (see reasons)
    return _result(ctx, FMT_LVC, payload, conf, q_text, theme, expl)


# ------------------------------------------------------------------------------------------------ STANDARD QA


_LEAD_IN_RE = re.compile(
    r"^\W*(?:ready\b|let.?s\b|are you ready|for example\W*$|example\b|audience question|"
    r"(?:question )?for (?:our|the) audience|jump to|prelim|get set|here we go|next\b|trend \d+\W*$|set \d+|written quiz)", re.I)
_CHOICE_START_RE = re.compile(r"^\W*[A-Fa-f1-6][.)]")


def _question_boxes(slide: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [s for s in _text_shapes(slide) if not _NUMBER_BADGE_RE.match(s["text"].strip())]


def drop_headings(ctx: Ctx) -> None:
    """Take headings and lead-ins off a plain question ("Let's spin", "Audience Question", a round name, a menu).

    Slides before the last one that only carry a short heading lose their text; when an earlier slide has real text of its
    own the question is held, because its words come from more than one slide. On the question slide itself, short boxes above
    the main box and texts repeated all over the deck are left out. A heading slide's picture goes too when the question
    has media of its own."""
    written = [s for s in ctx.slides if _question_boxes(s)]
    blank: set = set()
    if len(written) > 1:
        body = {id(s): " ".join(b["text"] for b in _question_boxes(s)) for s in written}
        if len(body[id(written[-1])]) >= 40:
            for s in written[:-1]:
                t, words = body[id(s)], len(body[id(s)].split())
                if ("?" not in t and words <= 12) or (_LEAD_IN_RE.match(t) and words <= 25) or (
                        CLASS_WORDING_RE.search(t) and _CLEAR_ASK_RE.search(body[id(written[-1])])):
                    blank.add(id(s))
                else:
                    ctx.unit.needs_review = True
                    ctx.unit.review_reason = ctx.unit.review_reason or "the text comes from more than one slide"
    # a heading slide's own picture is not the question's, as long as the question slides have media themselves
    asked = [s for s in ctx.slides if id(s) not in blank]
    own_media = any(_clue_media(s, ctx.noise, k) for s in asked for k in ("image", "video", "audio"))
    out = []
    for s in ctx.slides:
        boxes = _question_boxes(s)
        drop = {id(b) for b in boxes} if id(s) in blank else set()
        if id(s) in blank and own_media:
            drop |= {id(x) for x in s.get("shapes") or [] if x.get("type") in ("PICTURE", "MEDIA")}
        if not drop and len(boxes) > 1:
            big = max(boxes, key=lambda b: len(b["text"]))
            top = absolute_centre(big)[1]
            headings = []
            for b in boxes:
                t = b["text"].strip()
                words = len(t.split())
                if b is big or _CLEAR_ASK_RE.search(t) or _CHOICE_START_RE.match(t):
                    continue
                heading = (len(big["text"]) >= 60 and words <= 5 and absolute_centre(b)[1] < top
                           and not re.search(r"[.!:_,]\s*$", t))
                lead_in = len(big["text"]) >= 12 and words <= 20 and bool(_LEAD_IN_RE.match(t))
                if lead_in or (words <= 4 and _furniture_key(t) in ctx.furniture):
                    drop.add(id(b))
                elif heading:
                    headings.append(id(b))
            if len(headings) <= 2:          # three or more short boxes are the question's own list, not headings
                drop.update(headings)
        out.append({**s, "shapes": [x for x in s.get("shapes") or [] if id(x) not in drop]} if drop else s)
    ctx.slides = out
    ctx.first = out[0]


_PROMPT_RE = re.compile(
    r"(?:^|(?<=[.!?\n]))\s*[-•]?\s*((?:please\s+)?(?:identify|guess|name|spot|find|which|what|who|whose|where)\b[^.!?\n]{8,110}[.!?]?)", re.I)


_IMAGE_NOTE_RE = re.compile(r"[(\[]\s*(?:see\s+)?(?:a\s+)?(?:larger|bigger)\s+(?:image|picture)[^)\]]{0,40}[)\]]", re.I)
_TWO_PARTS_RE = re.compile(r"\?.*\?|\b(?:which|what|name|identify)\b.{0,30}\b(?:two|both|three)\b", re.I | re.S)


def _answer_lines_for(question: str, ctx: Ctx) -> str:
    """All lines of the answer slide when the question asks for two or three things and the slide lists as many short lines.
    Otherwise "", and the usual reading (first line = answer, rest = explanation) stays."""
    if not ctx.ans or getattr(ctx.unit, "summary_answer", None) or not _TWO_PARTS_RE.search(question or ""):
        return ""
    lines = [ln for s in _text_shapes(ctx.ans) for ln in _lines(s["text"]) if not _NUMBER_BADGE_RE.match(ln)]
    asked = max(question.count("?"), 2)
    if 2 <= len(lines) <= max(asked, 3) and all(len(ln.split()) <= 8 and "?" not in ln and "http" not in ln for ln in lines):
        return ", ".join(ln.rstrip(" ,;") for ln in lines)
    return ""


def _round_prompt(ctx: Ctx) -> str:
    """What a picture-only question asks, from the instructions of its round ("Identify the brand in each ad.")."""
    used = ctx.used_slides
    first = ctx.unit.first_slide
    for n in sorted((x for x in ctx.by_no if first - 40 <= x < first and x not in used), reverse=True):
        text = "\n".join(s["text"] for s in _text_shapes(ctx.by_no[n]))
        m = _PROMPT_RE.search(text)
        if m and not re.search(r"went well|improve|do you|your\b|wish", m.group(1), re.I):
            return " ".join(m.group(1).split())
        if re.search(r"\bround\b", text, re.I) and len(text.split()) <= 9:
            break
    return ""


def _furniture_key(text: str) -> str:
    return re.sub(r"\W+", "", (text or "").lower())


def furniture_texts(slides: List[Dict[str, Any]], min_slides: int = 4) -> set:
    """Short texts repeated on many slides: menus, round names, footers."""
    seen: Dict[str, int] = {}
    for s in slides:
        for k in {_furniture_key(b["text"]) for b in _question_boxes(s) if len(b["text"].split()) <= 8}:
            seen[k] = seen.get(k, 0) + 1
    return {k for k, n in seen.items() if k and n >= min_slides}


def _labels_left_to_right(shapes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Short labels standing in one row ("O-1", "B+3", "M+2" under four pictures) are read left to right, like the pictures
    above them; the file may list them in the order they were drawn. All other texts keep their place."""
    row = [i for i, s in enumerate(shapes) if len(s["text"].split()) <= 2 and re.fullmatch(r"\s*[A-Za-z]\s*[-+\u2013]\s*\d\s*", s["text"])]
    if len(row) < 3:
        return shapes
    ys = [absolute_centre(shapes[i])[1] for i in row]
    if max(ys) - min(ys) > 0.5 * 914400:
        return shapes
    out = list(shapes)
    for i, s in zip(row, sorted((shapes[i] for i in row), key=lambda s: absolute_centre(s)[0])):
        out[i] = s
    return out


def extract_standard(ctx: Ctx) -> Dict[str, Any]:
    drop_headings(ctx)
    parts = []
    star = False
    for s in ctx.slides:
        for sh in _labels_left_to_right(_text_shapes(s)):
            t = sh["text"].strip()
            nb = _NUMBER_BADGE_RE.match(t)
            if nb:
                star = star or nb.group(2) == "*"
                continue
            if _TOPIC_LABEL_RE.match(re.sub(r"\s+", " ", t)) or _LARGER_IMAGE_RE.match(t):
                continue
            parts.append(" ".join(_lines(t)))
    q_text = _IMAGE_NOTE_RE.sub(" ", " ".join(parts)).strip()
    q_text = re.sub(r"[ \t]{2,}", " ", q_text)
    if q_text:
        cleaned = ctx.extractor._parse_question_and_options(q_text)[0]
        q_text = cleaned.strip() or q_text
    if q_text and len(q_text) < 40 and not _CLEAR_ASK_RE.search(q_text) and not ctx.unit.needs_review:
        # "Red Fort, New Delhi" alone does not say what to answer; the round's instructions do
        prompt = _round_prompt(ctx)
        if prompt and "__" not in q_text and "_ _" not in q_text:
            q_text = f"{prompt.rstrip('.: ')}: {q_text}" if not prompt.endswith("?") else f"{prompt} {q_text}"
            ctx.unit.needs_review = True
            ctx.unit.review_reason = "the slide does not ask anything: the round's instructions were added, please check"
    answer, expl = ctx.answer()
    several = _answer_lines_for(q_text, ctx)
    if several:
        answer, expl = several, ""
    vids, imgs = ctx.question_videos(), ctx.question_images()
    auds = ctx.question_audio() if media_only_enabled() else []
    media_kind = "VIDEO" if vids else ("AUDIO" if auds else ("IMAGE" if imgs else None))
    conf = 0.9
    if not q_text:
        if imgs or vids or auds:
            prompt = _round_prompt(ctx)
            q_text = prompt or ("(see the picture)" if imgs else ("(see the clip)" if vids else "(listen to the clip)"))
            conf = 0.8
            ctx.reasons.append("question is carried by media only")
            # "(see the picture)" is no question to search or tag: a person confirms or writes the wording.
            ctx.unit.needs_review = True
            ctx.unit.review_reason = ctx.unit.review_reason or (
                "the question is only a picture or clip: wording taken from the round's instructions, please check" if prompt
                else "the question is only a picture or clip: please write the question")
            if auds and not imgs and not vids:
                # An audio-only question has nothing for the reader or the tagger but the answer: send it to review
                # so a person confirms the placeholder text and the tags.
                ctx.unit.needs_review = True
                ctx.unit.review_reason = ctx.unit.review_reason or "audio-only question: question text is a placeholder"
        else:
            ctx.reasons.append("no question text found")
            conf = 0.4
    if not answer:
        ctx.reasons.append("no answer found")
        conf = min(conf, 0.4)
    if not ctx.unit.needs_review and conf == 0.9:
        conf = 0.93
    payload = {"type": FMT_STANDARD_QA, "media_kind": media_kind}
    if star:
        payload["star"] = True
    return _result(ctx, FMT_STANDARD_QA, payload, conf, q_text, answer, expl, extra={"media_kind": media_kind})


# ------------------------------------------------------------------------------------------------ driver


def restore_from_export(ctx: Ctx) -> Optional[Dict[str, Any]]:
    """A deck exported by QShala (export/format_slides.py) carries the question's payload in the speaker notes of its first
    slide. Restore exactly that, with the picture URLs of THIS upload: the {"$img": n} tokens index the distinct pictures
    the question's slides show, in order. None when the unit is not such an export, or its pictures do not line up (then
    the structural readers below take over)."""
    from backend.app.services.export.format_slides import parse_blob, detokenize_payload
    all_candidate_slides = ctx.slides + ([ctx.ans] if ctx.ans else []) + ctx.extras
    blob_slide = next((s for s in all_candidate_slides if parse_blob(s.get("speaker_notes"))), None)
    if blob_slide is None:
        return None
    blob = parse_blob(blob_slide.get("speaker_notes"))
    start = next((i for i, s in enumerate(ctx.slides) if parse_blob(s.get("speaker_notes"))), 0)
    slides = ctx.slides[start:]
    urls: List[str] = []
    for s in slides + ([ctx.ans] if ctx.ans else []) + ctx.extras:   # extras last: an LVC's reveal answers live there
        for sh in s.get("shapes") or []:
            if sh.get("type") == "PICTURE" and sh.get("media_url") and not is_timer_shape(sh):
                if sh["media_url"] not in urls:
                    urls.append(sh["media_url"])
    try:
        payload = detokenize_payload(blob["payload"], urls)
    except IndexError:
        return None
    ctx.slides = slides
    ctx.first = slides[0]
    meta = blob.get("meta") or {}
    saved = {k: payload.get(k) for k in ("round_name", "round_number", "team")}
    ctx.reasons.append("restored from a QShala export")
    d = _result(ctx, blob["format"], payload, 1.0, blob.get("question_text") or "", blob.get("answer") or "",
                blob.get("explanation") or "", options=blob.get("options"))
    if blob["format"] == FMT_IMAGE_REVEAL:
        full_url = payload.get("full_image")
        q_urls = [full_url] if full_url else []
        a_urls = d.get("answer_images") or []
        all_imgs = list(dict.fromkeys(q_urls + a_urls))
        d["question_images"] = q_urls
        d["image_refs"] = all_imgs
        d["raw_media_refs"] = list(dict.fromkeys(all_imgs + d.get("video_refs", []) + d.get("audio_refs", [])))
    d["format_payload"].update(saved)                    # the deck being re-read has no rounds of its own
    d["format_payload"]["extraction"]["source"] = "qshala_export"
    for k in ("play_mode", "slot", "topic_label"):
        if meta.get(k):
            d[k] = meta[k]
    return d


def detect_format(ctx: Ctx) -> str:
    if is_lvc(ctx):                 # above everything, CONNECT included: "Long Visual Connect" matches _CONNECT_ROUND_RE
        return FMT_LVC
    if ctx.unit.self_contained:
        return FMT_LIST_IT
    if any(is_image_reveal(s) for s in ctx.slides):
        # an Arrange slide also has four numbered boxes over pictures; its title says what to sort by
        numbered_only = not any(len(_reveal_groups(s)) >= 3 for s in ctx.slides)
        return FMT_ARRANGE_ORDER if numbered_only and is_arrange(ctx) else FMT_IMAGE_REVEAL
    if is_three_clue(ctx):
        return FMT_THREE_CLUE
    if is_arrange(ctx):
        return FMT_ARRANGE_ORDER
    if is_connect(ctx):
        return FMT_CONNECT
    if is_mcq(ctx):
        return FMT_MCQ
    return FMT_STANDARD_QA


_EXTRACTORS = {
    FMT_LIST_IT: extract_list_it, FMT_IMAGE_REVEAL: extract_image_reveal, FMT_CONNECT: extract_connect,
    FMT_THREE_CLUE: extract_three_clue, FMT_ARRANGE_ORDER: extract_arrange, FMT_MCQ: extract_mcq,
    FMT_STANDARD_QA: extract_standard, FMT_LVC: extract_lvc,
}


def extract_unit(unit: Unit, by_no: Dict[int, Dict[str, Any]], analysis: DeckAnalysis, extractor) -> Dict[str, Any]:
    """The question dict for one unit. Never raises: an extractor crash becomes a low-confidence STANDARD_QA."""
    ctx = Ctx(unit, by_no, analysis, extractor)
    try:
        restored = restore_from_export(ctx)
        if restored is not None:
            return restored
    except Exception as e:
        logger.warning('export restore skipped: %s', type(e).__name__)
    fmt = detect_format(ctx)
    try:
        return _EXTRACTORS[fmt](ctx)
    except Exception as e:                        # a malformed slide must not take the deck down
        ctx.reasons.append(f"{fmt} extraction failed ({type(e).__name__}); kept as a plain question")
        ctx.unit.needs_review = True
        try:
            return extract_standard(ctx)
        except Exception:
            return _result(ctx, FMT_STANDARD_QA, {"type": FMT_STANDARD_QA}, 0.2, "", "")


def with_shapes(slide: Dict[str, Any]) -> Dict[str, Any]:
    """Slides that carry no shape list (older uploads, PDFs, hand-built dicts) get one made from their text and
    picture paths, so the extractors have a single code path. Real shape data is never replaced."""
    if slide.get("shapes"):
        return slide
    shapes: List[Dict[str, Any]] = []
    sid = 1
    for chunk in (slide.get("extracted_text") or "").split(LF * 2):
        chunk = chunk.strip()
        if chunk:
            shapes.append({"id": sid, "name": "Text", "type": "TEXT_BOX", "text": chunk, "x": 0, "y": sid * 100, "w": 100, "h": 50,
                           "groups": [], "path": [], "path_ids": [], "media_md5": None, "media_kind": None,
                           "overlay_class": None, "zip_name": None, "media_url": None})
            sid += 1
    for path in slide.get("image_paths") or []:
        shapes.append({"id": sid, "name": "Picture", "type": "PICTURE", "text": "", "x": 0, "y": sid * 100, "w": 100, "h": 100,
                       "groups": [], "path": [], "path_ids": [], "media_md5": None, "media_kind": "image",
                       "overlay_class": None, "zip_name": None, "media_url": path})
        sid += 1
    for path in slide.get("video_paths") or []:
        if "timer" in path.lower():
            continue
        shapes.append({"id": sid, "name": "Video", "type": "MEDIA", "text": "", "x": 0, "y": sid * 100, "w": 100, "h": 100,
                       "groups": [], "path": [], "path_ids": [], "media_md5": None, "media_kind": "video",
                       "overlay_class": None, "zip_name": None, "media_url": path})
        sid += 1
    out = dict(slide)
    out["shapes"] = shapes
    return out


def skipped_media_slides(slides: List[Dict[str, Any]], analysis: DeckAnalysis) -> List[int]:
    """Slides that carry a real audio or video clue (not a timer, not furniture used on 3+ slides) but belong to no
    question: listed in the upload report so a clip is never lost silently. Short title/section/scoreboard slides
    (round music) are left out; only slides that look like question material are reported."""
    used = set()
    for u in analysis.units:
        used.update(u.content_slides)
        used.update(u.extra_answer_slides)
        for n in (u.marker_slide, u.answer_slide):
            if n is not None:
                used.add(n)
    out: List[int] = []
    for s in slides:
        n = s.get("slide_number")
        if n is None or int(n) in used:
            continue
        s = with_shapes(s)
        if not any(_clue_media(s, analysis.noise, k) for k in ("video", "audio")):
            continue
        words = len((s.get("extracted_text") or "").split())
        if s.get("slide_type") == "QUESTION" or words > 6:
            out.append(int(n))
    return sorted(out)


def extract_deck(slides: List[Dict[str, Any]], analysis: DeckAnalysis, extractor) -> List[Dict[str, Any]]:
    by_no = {int(s["slide_number"]): with_shapes(s) for s in slides if s.get("slide_number") is not None}
    analysis.furniture = furniture_texts(list(by_no.values()))
    return [extract_unit(u, by_no, analysis, extractor) for u in analysis.units]
