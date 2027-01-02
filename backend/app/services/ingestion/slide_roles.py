"""Slide roles, question units and the section state machine for tournament decks.

Layout names differ from deck to deck, so roles come from TEXT and shape structure, never from layout names.
Question numbers printed on slides restart or skip, so units are NEVER grouped by number:

    unit = the content slides up to an ANSWER marker slide ("ANSWER" / "Answer!")  +  the one answer slide after it

List It has no ANSWER slide (the question slide reveals its own answers), so a slide carrying the List-It
signature (>= 6 entrance-animated overlay pictures) is a complete unit by itself.

Everything here is pure Python on slide dicts (as produced by the parser): no database, no network.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple

from backend.app.services.ingestion.numbered_slides import shares_pictures, split_numbers

# ----------------------------------------------------------------------------------------------- vocab

ROUND_HEADER = "ROUND_HEADER"
RULES = "RULES"
DIVIDER = "DIVIDER"
ANSWER_MARKER = "ANSWER_MARKER"
DECOR = "DECOR"
CONTENT = "CONTENT"
# section markers are roles of their own so the state machine can see them
SECTION_EXAMPLE = "SECTION_EXAMPLE"
SECTION_AUDIENCE = "SECTION_AUDIENCE"
SECTION_TIEBREAK = "SECTION_TIEBREAK"
SECTION_BUFFER = "SECTION_BUFFER"

SECTION_MAIN, SECTION_EXAMPLE_NAME, SECTION_AUDIENCE_NAME, SECTION_TIEBREAK_NAME, SECTION_BUFFER_NAME = (
    "MAIN", "EXAMPLE", "AUDIENCE", "TIEBREAK", "BUFFER")

SLOT_LIVE, SLOT_RESERVE, SLOT_EXAMPLE = "LIVE", "RESERVE", "EXAMPLE"

# An answer divider says only "Answer", in English, Kannada or Hindi, or one of each on the same line ("ಉತ್ತರ! Answer!").
_ANSWER_EN = r"(?:(?:the\s+)?(?:answers?|ans))"
_ANSWER_INDIC = r"(?:ಉತ್ತರ|उत्तर)"
_ANSWER_RE = re.compile(
    rf"^\W*(?:{_ANSWER_EN}(?:\W*{_ANSWER_INDIC})?|{_ANSWER_INDIC}(?:\W*{_ANSWER_EN})?)\W*$", re.I)
_DIVIDER_RE = re.compile(r"^\W*(?:(?:questions?\s+for\s+)?(question|team|q)\s*\.?\s*(\d+)|(ready)(?:\s+for\s+q\.?\s*(\d+))?)\W*$", re.I)
_EXAMPLE_RE = re.compile(r"^\W*(?:examples?|sample(?:\s+question)?|ಉದಾಹರಣೆ)\W*$", re.I)
_AUDIENCE_RE = re.compile(r"^\W*(?:(?:example\s+)?questions?\s+for\s+(?:the\s+)?audience|audience\s+questions?)\W*(?:\d+\W*)?$", re.I)
_TIEBREAK_RE = re.compile(r"^\W*tie[\s\-]*breaker?s?(?:\s+questions?)?\W*(?:\d+\W*)?$", re.I)
_BUFFER_RE = re.compile(r"^\W*buffer(?:\s+questions?)?\W*$", re.I)
_DECOR_LINE_RE = re.compile(
    r"^\W*(?:scores?|scoreboard|leaderboard|thank\s*you|the\s+finalists|break|intermission|"
    r"winners?|all\s+the\s+best|round\s+of\s+introductions|welcome|ಸುಸ್ವಾಗತ|ಅಂಕಗಳು|"
    r"(?:[\w\s]+\s+)?preliminary\s+round\s+answers?|answers?\s+follow)\W*$",
    re.I,
)
_DECOR_TEXT_RE = re.compile(
    r"^\W*(?:scores?|scoreboard|leaderboard|thank\s*you|the\s+finalists|break|intermission|"
    r"winners?|all\s+the\s+best|round\s+of\s+introductions)\W*$",
    re.I,
)
_PROMO_OR_INTRO_RE = re.compile(
    r"follow\s+us|follow\s+@|share\s+your\s+experience|use\s+#varsity|like\s+our\s+questions|"
    r"your\s+child\s+will|sunday\s+family\s+quiz|we\s+are\s+a\s+bangalore[- ]based|"
    r"what\s+subscribers\s+have\s+been\s+saying|hope\s+you\s+enjoyed|www\.qshala|@qshala|"
    r"presented\s+by|zonal\s+partner|^\s*quizmaster\s+\w+",
    re.I,
)
_DISTINCT_Q_STEM_RE = re.compile(
    r"^(?:\s*(?:Q\s*\d+|#?\d{1,2}[\.\):])\s+\S|.*\?\s*$)",
    re.I | re.S,
)
_ROUND_LINE_RE = re.compile(r"^\W*round\s*(\d+)\W*(?:[-–—:]+\s*(.+))?$", re.I)
_ROUND_ANYWHERE_RE = re.compile(r"\bround\s*(\d+)\b", re.I)
_TOPIC_BOARD_RE = re.compile(r"^\W*topics?\b", re.I)

_LADDER_PAIR_RE = re.compile(r"([+\-–]?\s*\d+)\s*/\s*([+\-–]?\s*\d+)")
_CLUE_LABEL_RE = re.compile(r"(?:Q?\s*\.?\s*\d+\s*\.?\s*)?\bClue\s*[–—:#-]*\s*(\d)\b", re.I)
# "Ready for the 2nd question?", "Let's get started!", "Any guesses?": said between questions, never a question.
_BUMPER_RE = re.compile(
    r"^\W*(?:let(?:.?s|\s+us)\s+(?:test|check|try)\b.*\bbuzzers?|buzzer\s+check|let.?s\s+look\s+at\s+an?\s+example|"
    r"(?:are\s+(?:you|we)\s+)?ready\b.*|(?:any|your)\s+guesses|let.?s\s+(?:begin|get\s+started|start|go|get\s+into)\b.*|"
    r"(?:one|time\s+for\s+(?:a|another|one))\s+more\s+question|here\s+we\s+go|for\s+example|exchange\s+sheets)\W*$", re.I | re.S)
_CLEAR_ASK_RE = re.compile(r"\?|_{3,}|\b(?:identify|who am i|name (?:this|the|these)|fill in|connect)\b", re.I)
_BADGE_RE = re.compile(r"^\d\s*\|\s*\+\d+/-?\d+$")
_RULE_WORDS_RE = re.compile(
    r"\b(\d+\s*questions?|\d+\s*topics?|on\s+the\s+buzzer|on\s+buzzer|directed|each\s+team|rules?|"
    r"correct\s*answer|for\s+a\s+pass|for\s+a\s+correct|for\s+direct|\d+\s*correct\b)", re.I)

# Minimum entrance-animated overlay pictures that make a slide a List-It slide.
LISTIT_MIN_OVERLAYS = 6
# A picture reused in this many questions is deck furniture (divider art, timer, music), not clue media.
NOISE_MIN_SLIDES = 3
USE_SPAN = 3            # slides one question can spread over: question, larger picture, "Answer", answer


def _norm(text: Optional[str]) -> str:
    return re.sub(r"[ \t]+", " ", (text or "").replace("\r", "")).strip()


def _lines(text: str) -> List[str]:
    return [l.strip() for l in text.split("\n") if l.strip()]


def is_timer_shape(shape: Dict[str, Any]) -> bool:
    """A countdown clip or picture. The word can stand anywhere: "Timer 1min", "QT 2 mins timer", "COUNTDOWN TIMER"."""
    return bool(re.search(r"\btimer|countdown", (shape.get("name") or "").strip(), re.I))


# Pictures on slides exported by QShala (export/format_slides.py) are named "QSHALA ...". A progressive Image Reveal shows
# the same picture on several consecutive slides; that is one question's picture, not timer / divider art.
EXPORT_SHAPE_PREFIX = "QSHALA "


def is_export_shape(shape: Dict[str, Any]) -> bool:
    return (shape.get("name") or "").startswith(EXPORT_SHAPE_PREFIX)


def noise_media(slides: List[Dict[str, Any]]) -> set:
    """Media that is deck furniture: timer video, round music, divider and scoreboard art.

    Uses are counted per QUESTION, not per slide. One question often shows its picture three times (the question, a larger
    view, the answer), and a written round shows every question twice; that is still one or two uses. A file is furniture
    when it turns up in NOISE_MIN_SLIDES different questions, or on the "Answer" slides themselves."""
    from backend.app.services.ingestion.lvc import round_key_of_slides
    in_lvc = round_key_of_slides(slides)
    ordered = sorted((s for s in slides if s.get("slide_number") is not None), key=lambda s: int(s["slide_number"]))
    marker = {int(s["slide_number"]) for s in ordered if _is_answer_marker(s)}
    part: Dict[int, int] = {}            # slide -> the question it belongs to: everything up to the slide after "Answer"
    k = 0
    for s in ordered:
        n = int(s["slide_number"])
        part[n] = k
        if n - 1 in marker and n not in marker:
            k += 1

    seen: Dict[str, set] = {}
    for s in ordered:
        for sh in s.get("shapes") or []:
            if sh.get("media_md5") and not is_export_shape(sh):
                seen.setdefault(sh["media_md5"], set()).add(int(s["slide_number"]))
    out = set()
    for key, on in seen.items():
        if len(on) < NOISE_MIN_SLIDES:
            continue
        uses = len({in_lvc[n] for n in on if n in in_lvc})
        start = before = None
        for n in sorted(on - set(in_lvc)):
            # the next question, unless it follows directly (question, answer) or the stretch gets too long for one question
            if start is None or n - start > USE_SPAN or (part[n] != part[before] and n - before > 1):
                start = n
                uses += 1
            before = n
        if uses >= NOISE_MIN_SLIDES or len(on & marker) >= 2:
            out.add(key)
    return out


def _is_answer_marker(slide: Dict[str, Any]) -> bool:
    lines = _lines(_norm(slide.get("extracted_text")))
    return bool(lines) and (bool(_ANSWER_RE.match(" ".join(lines))) or (len(lines) <= 2 and all(_ANSWER_RE.match(ln) for ln in lines)))


def listit_overlays(slide: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Overlay pictures of a List-It slide: pictures given an entrance effect, normally played when their option is
    clicked (interactive sequence), occasionally in the main sequence."""
    effects = list(slide.get("interactive_animations") or []) + list(slide.get("animations") or [])
    entering = {a.get("target_id") for a in effects if a.get("cls") == "entr"}
    return [sh for sh in slide.get("shapes") or [] if sh.get("id") in entering and sh.get("type") == "PICTURE"]


def is_listit_slide(slide: Dict[str, Any]) -> bool:
    ov = listit_overlays(slide)
    classed = [o for o in ov if o.get("overlay_class") in ("tick", "cross")]
    return len(ov) >= LISTIT_MIN_OVERLAYS or len(classed) >= LISTIT_MIN_OVERLAYS


# ----------------------------------------------------------------------------------------------- rules

@dataclass
class Rules:
    n_questions: Optional[int] = None
    ladder: List[Tuple[int, int]] = field(default_factory=list)      # [(+correct, -wrong), ...]
    timer_seconds: Optional[int] = None
    play_mode: Optional[str] = None
    scoring_text: str = ""

    def merge(self, other: "Rules") -> None:
        if other.n_questions is not None and self.n_questions is None:
            self.n_questions = other.n_questions
        if other.ladder and not self.ladder:
            self.ladder = other.ladder
        if other.timer_seconds is not None and self.timer_seconds is None:
            self.timer_seconds = other.timer_seconds
        if other.play_mode and not self.play_mode:
            self.play_mode = other.play_mode
        if other.scoring_text and other.scoring_text not in self.scoring_text:
            self.scoring_text = (self.scoring_text + "\n" + other.scoring_text).strip()


def _int(s: str) -> int:
    return int(s.replace("–", "-").replace(" ", ""))


def parse_rules(text: str) -> Rules:
    """n_questions, points ladder, timer and play mode from a rules slide's text."""
    r = Rules(scoring_text=_norm(text))
    t = text or ""
    m = re.search(r"(\d+)\s*topics?\D{0,12}(\d+)\s*questions?\s*in\s*each", t, re.I)
    if m:
        r.n_questions = int(m.group(1)) * int(m.group(2))
    else:
        m = re.search(r"(\d+)\s*questions?\b", t, re.I)
        if m:
            r.n_questions = int(m.group(1))
    for a, b in _LADDER_PAIR_RE.findall(t):
        try:
            r.ladder.append((abs(_int(a)), abs(_int(b))))
        except ValueError:
            pass
    m = re.search(r"(\d+)\s*(?:s\b|secs?\b|seconds?\b)", t, re.I)
    if m:
        r.timer_seconds = int(m.group(1))
    else:
        m = re.search(r"(\d+)\s*(?:mins?\b|minutes?\b)", t, re.I)
        if m:
            r.timer_seconds = int(m.group(1)) * 60
    low = t.lower()
    if "directed" in low:
        r.play_mode = "DIRECTED"
    elif "buzzer" in low:
        r.play_mode = "BUZZER"
    elif re.search(r"\bpass\b", low):
        r.play_mode = "PASS"
    return r


_ROUND_NAME_MODE = [
    (re.compile(r"topicator", re.I), "PASS"),
    (re.compile(r"list[\s\-]*it", re.I), "DIRECTED"),
    (re.compile(r"image\s*reveal|connect|rapid\s*fire|hotspot|three\s*clues?|3\s*clues?|portfolio|closing\s*bell", re.I), "BUZZER"),
    (re.compile(r"ticker\s*tangle|arrange|mcq|multiple", re.I), "ALL_ON_SCREEN"),
]


def default_play_mode(round_name: Optional[str], rules: Optional[Rules]) -> Optional[str]:
    if rules and rules.play_mode:
        return rules.play_mode
    for pat, mode in _ROUND_NAME_MODE:
        if round_name and pat.search(round_name):
            return mode
    return None


# ----------------------------------------------------------------------------------------------- dataclasses

@dataclass
class SlideRole:
    slide_number: int
    role: str
    detail: Dict[str, Any] = field(default_factory=dict)


@dataclass
class RoundInfo:
    key: int                                   # position of the round in the deck (0-based)
    number: Optional[int]
    name: Optional[str]
    header_slide: int
    rules: Rules = field(default_factory=Rules)
    rules_slides: List[int] = field(default_factory=list)
    play_mode: Optional[str] = None
    live_units: int = 0
    n_questions: Optional[int] = None
    needs_review: bool = False
    review_reason: Optional[str] = None


@dataclass
class Unit:
    index: int
    content_slides: List[int]
    marker_slide: Optional[int]
    answer_slide: Optional[int]
    extra_answer_slides: List[int]
    self_contained: bool
    round_key: Optional[int]
    round_number: Optional[int]
    round_name: Optional[str]
    section: str
    slot: str
    play_mode: Optional[str]
    team: Optional[int]
    hidden: bool
    needs_review: bool = False
    review_reason: Optional[str] = None
    topic_label: Optional[str] = None
    summary_answer: Optional[str] = None
    part: Optional[int] = None                # the slide asks several numbered questions; this unit is that number
    lvc: Optional[Any] = None                 # lvc.LvcRound when the unit is a whole Long Visual Connect round

    @property
    def first_slide(self) -> int:
        return self.content_slides[0]

    @property
    def last_slide(self) -> int:
        return self.extra_answer_slides[-1] if self.extra_answer_slides else (
            self.answer_slide or self.marker_slide or self.content_slides[-1])


@dataclass
class DeckAnalysis:
    roles: Dict[int, SlideRole]
    units: List[Unit]
    rounds: List[RoundInfo]
    noise: set
    furniture: set = field(default_factory=set)      # short texts repeated on many slides (format_extractors)
    spare_slides: set = field(default_factory=set)   # hidden spare versions of a question that is shown

    def live_counts(self) -> Dict[Optional[str], int]:
        c: Counter = Counter()
        for u in self.units:
            if u.section == SECTION_MAIN and u.slot == SLOT_LIVE:
                c[u.round_name] += 1
        return dict(c)

    def as_dict(self) -> Dict[str, Any]:
        return {"units": [asdict(u) for u in self.units], "rounds": [asdict(r) for r in self.rounds]}


# ----------------------------------------------------------------------------------------------- roles

def _shape_text_list(slide: Dict[str, Any]) -> List[str]:
    return [sh["text"] for sh in slide.get("shapes") or [] if sh.get("type") == "TEXT_BOX" and sh.get("text")]


def _is_picture_only(slide: Dict[str, Any]) -> bool:
    """No text, and every non-timer shape is a picture/media or group."""
    if _norm(slide.get("extracted_text")):
        return False
    shapes = [s for s in slide.get("shapes") or [] if not is_timer_shape(s)]
    return bool(shapes) and all(s.get("type") in ("PICTURE", "MEDIA", "GROUP") for s in shapes)


def classify_slide(slide: Dict[str, Any], noise: set, divider_art: set) -> SlideRole:
    """Role of one slide from its own text and structure (context-free part of the classification)."""
    n = int(slide["slide_number"])
    text = _norm(slide.get("extracted_text"))
    lines = _lines(text)
    one_line = " ".join(lines)

    if not text:
        shapes = [s for s in slide.get("shapes") or [] if not is_timer_shape(s)]
        pics = [s for s in shapes if s.get("media_md5")]
        if pics and all(p["media_md5"] in divider_art for p in pics) and _is_picture_only(slide):
            return SlideRole(n, DIVIDER, {"art": True})
        return SlideRole(n, CONTENT, {"empty": True})

    if _ANSWER_RE.match(one_line) or (lines and len(lines) <= 2 and all(_ANSWER_RE.match(l) for l in lines)):
        return SlideRole(n, ANSWER_MARKER)
    m = _DIVIDER_RE.match(one_line)
    if m:
        if m.group(1):
            kind = m.group(1).lower()
            return SlideRole(n, DIVIDER, {"kind": "team" if kind == "team" else "question", "number": int(m.group(2))})
        return SlideRole(n, DIVIDER, {"kind": "ready", "number": int(m.group(4)) if m.group(4) else None})
    if len(lines) == 2 and _BUMPER_RE.match(lines[0]) and _AUDIENCE_RE.match(lines[1]):      # "Let's look at an example! / Audience question"
        return SlideRole(n, SECTION_AUDIENCE)
    if len(one_line.split()) <= 12 and _BUMPER_RE.match(one_line):
        return SlideRole(n, DECOR, {"bumper": True})
    if _EXAMPLE_RE.match(one_line):
        return SlideRole(n, SECTION_EXAMPLE)
    if _AUDIENCE_RE.match(one_line):
        return SlideRole(n, SECTION_AUDIENCE)
    if _TIEBREAK_RE.match(one_line):
        return SlideRole(n, SECTION_TIEBREAK)
    if _BUFFER_RE.match(one_line):
        return SlideRole(n, SECTION_BUFFER)
    if _DECOR_TEXT_RE.match(one_line):
        return SlideRole(n, DECOR)
    # QShala promotional, social media, sponsor, and quizmaster credit slides (never real questions).
    if _PROMO_OR_INTRO_RE.search(one_line) and len(one_line.split()) <= 65 and "?" not in one_line:
        return SlideRole(n, DECOR)
    # Bilingual bumper/welcome/winners/scores slides ("ಅಂಕಗಳು \n SCORES", "‘The Sci-Tech Quiz’\nWINNERS!", "Regional Round Prelims - 2\nWelcome!")
    if (
        len(one_line.split()) <= 20
        and "?" not in one_line
        and not re.match(r"^\s*\d+[\.\)]", one_line)
        and lines
        and (_DECOR_LINE_RE.match(lines[-1]) or any(_DECOR_LINE_RE.match(l) for l in lines))
    ):
        return SlideRole(n, DECOR)

    # Round header: "TOPICATOR\nROUND 1", "THREE CLUES\nROUND 3", "ROUND 5 - HOTSPOT", "Round 2 - Ticker Tangle".
    # A header is short; a longer slide that merely mentions a round is a rules slide for it.
    if len(lines) <= 3 and len(one_line.split()) <= 9:
        number = name = None
        for i, ln in enumerate(lines):
            mm = _ROUND_LINE_RE.match(ln)
            if mm:
                number = int(mm.group(1))
                tail = (mm.group(2) or "").strip()
                before = " ".join(lines[:i]).strip()
                after = " ".join(lines[i + 1:]).strip()      # "ROUND 1 / Connect questions"
                if not any(p.search(after) for p, _ in _ROUND_NAME_MODE):
                    after = ""
                name = before or tail or after or None
                if before and tail:
                    name = f"{before} {tail}".strip()
                break
        if number is not None:
            return SlideRole(n, ROUND_HEADER, {"number": number, "name": _clean_round_name(name)})

    return SlideRole(n, CONTENT)


def _clean_round_name(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    name = re.sub(r"\s+", " ", name).strip(" -–—:")
    return name or None


def rule_signals(text: str) -> int:
    """How many independent kinds of rule wording a slide has: question count, play mode, timer, points, 'rules'."""
    n = 0
    if re.search(r"\d+\s*(?:questions?|topics?|rounds?|ಪ್ರಶ್ನೆಗಳು)\b", text, re.I):
        n += 1
    if re.search(r"\b(?:buzzer|directed|each\s+team|one\s+question\s+per\s+team|for\s+a\s+pass|block\s+letters|switch\s+off|negative\s+marking)\b|ನೆಗೇಟಿವ್", text, re.I):
        n += 1
    if re.search(r"\d+\s*(?:secs?|seconds?|mins?|minutes?)\b", text, re.I):
        n += 1
    if (len(_LADDER_PAIR_RE.findall(text)) >= 2 or re.search(r"\bcorrect\b[^\n]{0,20}[+]\s*\d+", text, re.I)
            or re.search(r"[+]\s*\d+\s*(?:points?\s*)?(?:for|if)\b", text, re.I)):
        n += 1
    first_ln = (_lines(text) or [""])[0]
    if re.search(r"^\W*rules?\b", text, re.I) or re.search(r"\b(?:rules?|about\s+the\s+finals)\b|ನಿಯಮಗಳು", first_ln, re.I):
        n += 1
    return n


def looks_like_rules(slide: Dict[str, Any], min_signals: int = 1) -> bool:
    text = _norm(slide.get("extracted_text"))
    if not text or len(text) > 700 or any(_BADGE_RE.match(l) for l in _lines(text)):
        return False
    sig = rule_signals(text)
    if "?" in text and sig < 3:
        return False
    return sig >= min_signals


def _round_from_rules_slide(slide: Dict[str, Any]) -> Tuple[Optional[int], Optional[str]]:
    """'Round 3: Image Reveal / 4 questions...' or 'TOPICATOR / 6 Topics...' -> (number, name)."""
    lines = _lines(_norm(slide.get("extracted_text")))
    if not lines:
        return None, None
    m = _ROUND_ANYWHERE_RE.search(lines[0])
    if m:
        tail = re.sub(r"(?i)\bround\s*\d+\s*[-–—:]*", "", lines[0]).strip(" -–—:")
        return int(m.group(1)), _clean_round_name(tail)
    first = lines[0]
    if len(first.split()) <= 4 and not _RULE_WORDS_RE.search(first):
        return None, _clean_round_name(first)
    return None, None


# ----------------------------------------------------------------------------------------------- analysis

def analyze_deck(slides: List[Dict[str, Any]]) -> DeckAnalysis:
    """Roles for every slide, the question units, and per-round bookkeeping (with the n_questions cross-check)."""
    ordered = sorted((s for s in slides if s.get("slide_number") is not None), key=lambda s: int(s["slide_number"]))
    by_no = {int(s["slide_number"]): s for s in ordered}
    nums = [int(s["slide_number"]) for s in ordered]
    noise = noise_media(ordered)

    # divider art: a picture-only slide whose picture is deck furniture
    art_counts: Counter = Counter()
    for s in ordered:
        if _is_picture_only(s):
            for sh in s.get("shapes") or []:
                if sh.get("media_md5"):
                    art_counts[sh["media_md5"]] += 1
    divider_art = {k for k, v in art_counts.items() if v >= NOISE_MIN_SLIDES and k in noise}

    roles: Dict[int, SlideRole] = {n: classify_slide(by_no[n], noise, divider_art) for n in nums}
    # Long Visual Connect rounds are found first and taken out whole: their "ANSWER? SET n" prompts and per-clue
    # reveals would otherwise be cut into many small question/answer units (lvc.py).
    from backend.app.services.ingestion.lvc import lvc_rounds_of_parser_slides
    lvc_at: Dict[int, Any] = {r.start: r for r in lvc_rounds_of_parser_slides(ordered)}
    if nums and roles[nums[0]].role == CONTENT:          # a one-line first slide ("Hotspot Reserve", "Prelim MCQs") is the deck title
        first = by_no[nums[0]]
        ft = _norm(first.get("extracted_text"))
        nxt_marker = len(nums) > 1 and roles[nums[1]].role == ANSWER_MARKER
        if ft and "?" not in ft and len(ft.split()) <= 8 and not nxt_marker and not is_listit_slide(first):
            roles[nums[0]] = SlideRole(nums[0], DECOR, {"deck_title": True})

    for a, b in zip(nums, nums[1:]):       # "Any guesses?" right before the ANSWER slide: the question is the slide before it
        if roles[a].detail.get("bumper") and roles[b].role == ANSWER_MARKER:
            roles[a].detail["before_answer"] = True

    rounds: List[RoundInfo] = []
    units: List[Unit] = []
    claimed: set = set()
    spare: set = set()                # hidden spare versions, and first showings of a written round's questions

    # ---- pass 1: walk in order, tracking round / section / team; build units at their anchors
    cur_round: Optional[RoundInfo] = None
    section = SECTION_MAIN
    team: Optional[int] = None
    rules_open = False                # a round header was seen and no question material yet
    last_boundary_idx = -1           # index into `nums` after which a unit's content run may begin
    i = 0

    def round_name() -> Optional[str]:
        return cur_round.name if cur_round else None

    def make_unit(content_idx: List[int], marker_idx: Optional[int], answer_idx: Optional[int], self_contained: bool) -> Unit:
        content = [nums[k] for k in content_idx]
        first = by_no[content[0]]
        hidden = bool(first.get("hidden"))
        if section == SECTION_EXAMPLE_NAME:
            slot = SLOT_EXAMPLE
        else:
            slot = SLOT_RESERVE if hidden else SLOT_LIVE
        if section == SECTION_AUDIENCE_NAME:
            mode = "AUDIENCE"
        elif section == SECTION_TIEBREAK_NAME:
            mode = "TIEBREAK"
        elif section == SECTION_BUFFER_NAME:
            mode = "BUFFER"         # its own section, not a buzzer round (decided with the product owner)
        elif team is not None:
            mode = "DIRECTED"
        else:
            mode = (cur_round.play_mode if cur_round else None)
        u = Unit(
            index=len(units), content_slides=content,
            marker_slide=nums[marker_idx] if marker_idx is not None else None,
            answer_slide=nums[answer_idx] if answer_idx is not None else None,
            extra_answer_slides=[], self_contained=self_contained,
            round_key=cur_round.key if (cur_round and section in (SECTION_MAIN, SECTION_EXAMPLE_NAME, SECTION_AUDIENCE_NAME,
                                                                  SECTION_TIEBREAK_NAME)) else None,
            round_number=cur_round.number if cur_round and section != SECTION_BUFFER_NAME else None,
            round_name=round_name() if section != SECTION_BUFFER_NAME else None,
            section=section, slot=slot, play_mode=mode, team=team, hidden=hidden)
        if not self_contained and answer_idx is None:
            u.needs_review, u.review_reason = True, "no answer slide after the ANSWER marker"
        return u

    while i < len(nums):
        n = nums[i]
        s = by_no[n]
        role = roles[n]

        if n in lvc_at and role.role == ROUND_HEADER:
            # the title slide opens the round (round name / number) AND stays the first slide of the LVC unit
            cur_round = RoundInfo(key=len(rounds), number=role.detail.get("number"), name=role.detail.get("name"),
                                  header_slide=n)
            rounds.append(cur_round)
            section, team = SECTION_MAIN, None
        if n in lvc_at:
            r = lvc_at.pop(n)
            pos = {x: k for k, x in enumerate(nums)}
            content_idx = [pos[x] for x in r.content_slides if x in pos]
            ans_idx = pos.get(r.theme_answer_slide) if r.theme_answer_slide is not None else None
            u = make_unit(content_idx, None, ans_idx, False)
            u.lvc = r
            u.extra_answer_slides = [x for x in r.reveal_slides if x in pos]
            if ans_idx is None:
                u.needs_review, u.review_reason = True, "LVC round: theme answer slide not found"
            elif r.needs_review:
                u.needs_review, u.review_reason = True, r.reasons[-1]
            units.append(u)
            claimed.update(r.all_slides)
            end_idx = pos[r.end]
            last_boundary_idx = end_idx
            rules_open = False
            i = end_idx + 1
            continue

        if role.role == ROUND_HEADER:
            cur_round = RoundInfo(key=len(rounds), number=role.detail.get("number"), name=role.detail.get("name"),
                                  header_slide=n)
            rounds.append(cur_round)
            section, team, rules_open = SECTION_MAIN, None, True
            last_boundary_idx = i
            i += 1
            continue

        if role.role in (SECTION_EXAMPLE, SECTION_AUDIENCE, SECTION_TIEBREAK, SECTION_BUFFER):
            section = {SECTION_EXAMPLE: SECTION_EXAMPLE_NAME, SECTION_AUDIENCE: SECTION_AUDIENCE_NAME,
                       SECTION_TIEBREAK: SECTION_TIEBREAK_NAME, SECTION_BUFFER: SECTION_BUFFER_NAME}[role.role]
            if section == SECTION_BUFFER_NAME:
                cur_round = None            # BUFFER clears the round name; its questions are mixed formats
            team = None
            rules_open = False
            last_boundary_idx = i
            i += 1
            continue

        if role.role == DIVIDER:
            team = role.detail.get("number") if role.detail.get("kind") == "team" else None
            if section in (SECTION_EXAMPLE_NAME, SECTION_AUDIENCE_NAME):
                section = SECTION_MAIN
            rules_open = False
            last_boundary_idx = i
            i += 1
            continue

        if role.role == DECOR:
            if not role.detail.get("before_answer"):
                last_boundary_idx = i
            i += 1
            continue

        if role.role == ANSWER_MARKER:
            # content run: back from the marker over unclaimed content slides, stopping at any boundary
            j = i - 1
            run: List[int] = []
            while j > last_boundary_idx and nums[j] not in claimed and (
                    roles[nums[j]].role == CONTENT or roles[nums[j]].detail.get("before_answer")):
                if roles[nums[j]].role == CONTENT:
                    run.append(j)
                j -= 1
            run.reverse()
            run, hidden_spare = _shown_run(run, nums, by_no)
            spare.update(nums[k] for k in hidden_spare)

            pairs, end = _written_round(run, i, nums, by_no, roles)
            if pairs:
                for q_idx, first_idx, a_idx, why in pairs:
                    u = make_unit([q_idx], None, a_idx, False)
                    if why:
                        u.needs_review, u.review_reason = True, why
                    units.append(u)
                    claimed.update({nums[q_idx], nums[a_idx]})
                    if first_idx is not None and first_idx != q_idx:
                        spare.add(nums[first_idx])
                claimed.add(n)
                last_boundary_idx = end
                rules_open = False
                i = end + 1
                continue
            nxt = by_no[nums[i + 1]] if i + 1 < len(nums) and roles[nums[i + 1]].role == CONTENT else None
            parts = split_numbers(by_no[nums[run[-1]]], nxt) if run else []
            if parts:                     # Rapid Fire: "1. ... 2. ... 3. ..." on one slide, "1. 2. 3." on the answer slide
                shared = shares_pictures(by_no[nums[run[-1]]])
                for part in parts:
                    u = make_unit([run[-1]], i, i + 1, False)
                    u.part = part
                    if shared:
                        u.needs_review, u.review_reason = True, "several questions share the pictures of this slide: please check"
                    units.append(u)
                claimed.update({nums[run[-1]], n, nums[i + 1]})
                last_boundary_idx = i + 1
                rules_open = False
                i += 2
                continue
            if len(run) == 1 and nxt is not None and _answer_comes_first(by_no[nums[run[0]]], nxt):
                u = make_unit([i + 1], i, run[0], False)
                units.append(u)
                claimed.update({nums[run[0]], n, nums[i + 1]})
                last_boundary_idx = i + 1
                rules_open = False
                i += 2
                continue
            trimmed_merged = several = False
            if len(run) >= 2:
                is_clue_series = any(_CLUE_LABEL_RE.search(by_no[nums[k]].get("extracted_text") or "") for k in run)
                distinct_qs = sum(
                    1 for k in run
                    if _DISTINCT_Q_STEM_RE.match(_norm(by_no[nums[k]].get("extracted_text")))
                )
                ans_idx = (i + 1) if (i + 1 < len(nums) and roles[nums[i + 1]].role == CONTENT) else None
                summary_map = parse_numbered_summary_answers(by_no[nums[ans_idx]]) if ans_idx is not None else {}

                if len(summary_map) < 2 and not is_clue_series:
                    # Several questions, one answer: it belongs to the last one. The others stay free, so that the answer
                    # finder can look for their answers and the upload report can list them.
                    start = _last_question_start(run, nums, by_no)
                    cut_off = [by_no[nums[k]] for k in run[:start]]
                    # one "Answers" slide for several questions: the answer after it need not belong to the last of them
                    several = bool(re.search(r"\banswers\b", s.get("extracted_text") or "", re.I)) and any(
                        slide_number_label(c) is not None and not _is_lead_in(c) for c in cut_off)
                    run = run[start:]
                    distinct_qs = 1
                if (distinct_qs >= 2 or len(summary_map) >= 2) and not is_clue_series:
                    # Written round or multi-question run before a summary ANSWER slide:
                    # split into individual units instead of discarding slides 1..N-1.
                    for pos, k_idx in enumerate(run, start=1):
                        s_obj = by_no[nums[k_idx]]
                        q_num = _leading_question_number(_norm(s_obj.get("extracted_text"))) or pos
                        u = make_unit([k_idx], i, ans_idx, False)
                        if q_num in summary_map:
                            u.summary_answer = summary_map[q_num]
                        else:
                            u.needs_review = True
                            u.review_reason = "split from multi-question run; verify paired answer"
                        units.append(u)
                        claimed.update(u.content_slides)
                    claimed.add(n)
                    if ans_idx is not None:
                        claimed.add(nums[ans_idx])
                        last_boundary_idx = ans_idx
                        i = ans_idx + 1
                    else:
                        last_boundary_idx = i
                        i += 1
                    rules_open = False
                    continue

                if len(run) >= 8 and not is_clue_series:
                    # Cannot auto-split cleanly; keep all slides in the unit for human review rather than dropping them.
                    trimmed_merged = True
            ans_idx = None
            if i + 1 < len(nums) and roles[nums[i + 1]].role == CONTENT:
                ans_idx = i + 1
            if run:
                u = make_unit(run, i, ans_idx, False)
                if several:
                    u.needs_review = True
                    u.review_reason = "several questions come before this answer: check that it belongs to this one"
                if trimmed_merged:
                    u.needs_review = True
                    u.review_reason = "unsplit multi-slide run before ANSWER marker"
                units.append(u)
                claimed.update(u.content_slides)
                claimed.add(n)
                if ans_idx is not None:
                    claimed.add(nums[ans_idx])
                    # number-only picture slides right after the answer are extra answer images
                    k = ans_idx + 1
                    while (k < len(nums) and roles[nums[k]].role == CONTENT and _is_number_only_picture(by_no[nums[k]])
                           and not _opens_picture_question(k, u, nums, by_no, roles)):
                        u.extra_answer_slides.append(nums[k])
                        claimed.add(nums[k])
                        k += 1
                    last_boundary_idx = k - 1
                    i = k
                else:
                    last_boundary_idx = i
                    i += 1
                rules_open = False
                continue
            # a marker with no question before it: not a unit
            last_boundary_idx = i
            i += 1
            continue

        # CONTENT slide
        if is_listit_slide(s) and n not in claimed:
            u = make_unit([i], None, None, True)
            units.append(u)
            claimed.add(n)
            last_boundary_idx = i
            rules_open = False
            i += 1
            continue

        if n not in claimed and _is_clue(s, 1) and i + 3 < len(nums) and _is_clue(by_no[nums[i + 1]], 2) \
                and _is_clue(by_no[nums[i + 2]], 3) and roles[nums[i + 3]].role == CONTENT \
                and not _is_clue(by_no[nums[i + 3]], None) and _norm(by_no[nums[i + 3]].get("extracted_text")):
            # three labelled clues and then the answer, with no ANSWER slide in between
            u = make_unit([i, i + 1, i + 2], None, i + 3, False)
            units.append(u)
            claimed.update({*u.content_slides, nums[i + 3]})
            last_boundary_idx = i + 3
            rules_open = False
            i += 4
            continue

        if n not in claimed and _reveal_then_answer(i, nums, by_no, roles):
            u = make_unit([i], None, i + 1, False)            # an Image Reveal answered by the next slide, no ANSWER slide
            units.append(u)
            claimed.update({n, nums[i + 1]})
            last_boundary_idx = i + 1
            rules_open = False
            i += 2
            continue

        followed_by_marker = i + 1 < len(nums) and roles[nums[i + 1]].role == ANSWER_MARKER
        is_explicit_instr = bool(re.match(r"^\s*(?:instructions?|introduction|scoring|varieties\s+of\s+questions|marking\s+scheme)\b", _norm(s.get("extracted_text")), re.I))
        if (not followed_by_marker or is_explicit_instr) and looks_like_rules(s, 1 if (is_explicit_instr or (rules_open and cur_round is not None)) else 2):
            number, name = _round_from_rules_slide(s)
            if (cur_round is None and (number is not None or name)) or (
                    cur_round is not None and number is not None and cur_round.number is not None
                    and number != cur_round.number):
                # rules slide of a round whose header slide does not exist: it opens the round itself
                cur_round = RoundInfo(key=len(rounds), number=number, name=name, header_slide=n)
                rounds.append(cur_round)
                section, team = SECTION_MAIN, None
            roles[n] = SlideRole(n, RULES)
            if cur_round is not None:
                cur_round.rules_slides.append(n)
                cur_round.rules.merge(parse_rules(s.get("extracted_text") or ""))
                if cur_round.name is None and name:
                    cur_round.name = name
                if cur_round.number is None and number is not None:
                    cur_round.number = number
            last_boundary_idx = i
            i += 1
            continue

        if looks_like_topic_board(s):
            roles[n] = SlideRole(n, DECOR, {"topic_board": True})
            last_boundary_idx = i
            i += 1
            continue

        i += 1

    # ---- pass 2: Topicator topic labels, per-round bookkeeping and the n_questions cross-check
    for u in units:
        r_name = (u.round_name or "")
        if u.section in (SECTION_MAIN, SECTION_AUDIENCE_NAME) and re.search(r"topicator", r_name, re.I) and not u.self_contained:
            u.topic_label = topic_label_of(by_no[u.content_slides[0]])
            if u.topic_label is None and u.section == SECTION_MAIN:
                u.needs_review, u.review_reason = True, "Topicator question without a topic label"
    for r in rounds:
        r.play_mode = default_play_mode(r.name, r.rules)
        r.n_questions = r.rules.n_questions
    for u in units:
        if u.round_key is not None and u.play_mode is None and u.section == SECTION_MAIN:
            u.play_mode = rounds[u.round_key].play_mode
    for u in units:      # a unit that failed on its own (no topic label...) does not count towards the round
        if u.section == SECTION_MAIN and u.slot == SLOT_LIVE and u.round_key is not None and not u.needs_review:
            rounds[u.round_key].live_units += 1
    for r in rounds:
        if r.n_questions is not None and r.live_units != r.n_questions:
            r.needs_review = True
            r.review_reason = f"rules say {r.n_questions} questions, found {r.live_units} live"
            # The flag is on the ROUND: a reserve bank legitimately holds more units than the rules say, so
            # the units themselves are not demoted (Phase 3 decides what a flagged round means for them).
    return DeckAnalysis(roles=roles, units=units, rounds=rounds, noise=noise, spare_slides=spare - claimed)


# ----------------------------------------------------------------------------------------------- question runs

_LONE_NUMBER_RE = re.compile(r"^\W*(?:q(?:uestion)?\W*)?(\d{1,2})\s*([a-h])?\s*[.)*:]*\W*$", re.I)


def slide_number_label(slide: Dict[str, Any]) -> Optional[int]:
    """The question number printed on a slide: a box that says only "3." or a first line that starts with "3. ". A part of a
    question ("3b.") counts as 302, so that 3a, 3b and 3c are different questions that follow each other."""
    for t in _shape_text_list(slide) or _lines(_norm(slide.get("extracted_text"))):
        m = _LONE_NUMBER_RE.match(t.strip())
        if m:
            n = int(m.group(1))
            return n * 100 + ord(m.group(2).lower()) - 96 if m.group(2) else n
    return _leading_question_number(_norm(slide.get("extracted_text")))


def _words_only(slide: Dict[str, Any]) -> str:
    """The slide's text without its question number, letters and digits only."""
    parts = _shape_text_list(slide) or [slide.get("extracted_text") or ""]
    kept = " ".join(p for p in parts if not _LONE_NUMBER_RE.match(p.strip()))
    return re.sub(r"[\W_]+", "", re.sub(r"^\s*(?:Q\s*)?\d{1,2}\s*[.):]\s+", "", kept).lower())


def question_key(slide: Dict[str, Any]) -> Optional[str]:
    """Identifies the wording of a question slide, so that a second showing of it can be recognised. None when too short."""
    words = _words_only(slide)
    return words[:200] if len(words) > 30 else None


def _pictures(slide: Dict[str, Any]) -> set:
    return {sh["media_md5"] for sh in slide.get("shapes") or [] if sh.get("media_md5")}


def _shown_run(run: List[int], nums: List[int], by_no: Dict[int, Dict[str, Any]]) -> Tuple[List[int], List[int]]:
    """(slides to use, hidden spares) from the slides in front of an ANSWER slide.

    Shown and hidden slides are separate questions, so only the last stretch of one kind is used. Two cases need both: a
    hidden slide right after a shown question is a spare version of it and is put aside, and a hidden slide with the words
    after a shown slide that has only a number and a picture is the text of that question."""
    if not run:
        return run, []
    hidden = lambda k: bool(by_no[nums[k]].get("hidden"))
    cut = len(run) - 1
    while cut > 0 and hidden(run[cut - 1]) == hidden(run[-1]):
        cut -= 1
    tail, before = run[cut:], run[:cut]
    if not before or not hidden(run[-1]):
        return tail, []
    shown = by_no[nums[before[-1]]]
    text = _norm(shown.get("extracted_text"))
    if not _words_only(shown):
        return ([before[-1], *tail], []) if _pictures(shown) else (tail, [])
    if _CLEAR_ASK_RE.search(text) or len(text) >= 60:
        start = len(before) - 1
        while start > 0 and not hidden(before[start - 1]):
            start -= 1
        return before[start:], tail
    return tail, []


def _answer_comes_first(before: Dict[str, Any], after: Dict[str, Any]) -> bool:
    """The deck has the two slides around "Answer" the wrong way round: a bare name first, and after it a numbered question."""
    name, question = _norm(before.get("extracted_text")), _norm(after.get("extracted_text"))
    if not name or len(name.split()) > 8 or _CLEAR_ASK_RE.search(name) or slide_number_label(before) is not None:
        return False
    if any(sh.get("type") == "MEDIA" and not is_timer_shape(sh) for sh in before.get("shapes") or []):
        return False
    return bool(_CLEAR_ASK_RE.search(question)) and slide_number_label(after) is not None and len(question.split()) >= 5


def _reveal_then_answer(i: int, nums: List[int], by_no: Dict[int, Dict[str, Any]], roles: Dict[int, SlideRole]) -> bool:
    """An Image Reveal slide whose next slide shows the same picture uncovered, with a short text: the answer."""
    from backend.app.services.ingestion.format_extractors import is_image_reveal
    if i + 1 >= len(nums) or roles[nums[i + 1]].role != CONTENT or (
            i + 2 < len(nums) and roles[nums[i + 2]].role == ANSWER_MARKER):
        return False
    s, a = by_no[nums[i]], by_no[nums[i + 1]]
    text = _norm(a.get("extracted_text"))
    return bool(text) and len(text.split()) <= 12 and "?" not in text and is_image_reveal(s) and not is_image_reveal(a) \
        and bool(_pictures(s) & _pictures(a))


def _is_clue(slide: Dict[str, Any], number: Optional[int]) -> bool:
    """The slide carries the label "Clue <number>" (any number when None)."""
    m = next((m for t in _shape_text_list(slide) for m in [_CLUE_LABEL_RE.match(t.strip())] if m), None)
    return bool(m) and (number is None or int(m.group(1)) == number)


def _is_word_card(slide: Dict[str, Any]) -> bool:
    """A game card: words drawn as a diagram, perhaps with a number, and nothing that asks anything."""
    words = [s for s in slide.get("shapes") or [] if s.get("type") == "TEXT_BOX" and (s.get("text") or "").strip()
             and not _LONE_NUMBER_RE.match(s["text"].strip())]
    return bool(words) and all(s.get("diagram") for s in words) and not any("?" in s["text"] or "___" in s["text"] for s in words)


def _is_lead_in(slide: Dict[str, Any]) -> bool:
    """A heading or class instruction in front of a question: no number, no picture, and short or worded as an instruction."""
    from backend.app.services.ingestion.answer_finder import CLASS_WORDING_RE
    text = _norm(slide.get("extracted_text"))
    if _is_word_card(slide):
        return True
    if slide_number_label(slide) is not None:
        return False
    if CLASS_WORDING_RE.search(text):
        return True
    return not _pictures(slide) and not _CLEAR_ASK_RE.search(text) and len(text.split()) <= 12


def _last_question_start(run: List[int], nums: List[int], by_no: Dict[int, Dict[str, Any]]) -> int:
    """Position in `run` where the last question starts."""
    slides = [by_no[nums[k]] for k in run]
    marks = [p for p, s in enumerate(slides) if slide_number_label(s) is not None]
    while len(marks) > 1 and slide_number_label(slides[marks[-2]]) == slide_number_label(slides[marks[-1]]) \
            and not _is_word_card(slides[marks[-2]]):
        marks.pop()                       # "4." on the picture and again on its text: one question
    start = 0
    if marks and marks[-1] > 0:
        start = marks[-1]
    elif len(run) >= 4:
        asks = [p for p, s in enumerate(slides) if _CLEAR_ASK_RE.search(_norm(s.get("extracted_text")))]
        if len(asks) >= 2:
            start = asks[-1]
    if any(_CLEAR_ASK_RE.search(_norm(s.get("extracted_text"))) or len(_words_only(s)) > 50 for s in slides[start + 1:]):
        while start < len(run) - 1 and _is_lead_in(slides[start]):
            start += 1
    return start


def _opens_picture_question(k: int, unit: "Unit", nums: List[int], by_no: Dict[int, Dict[str, Any]],
                            roles: Dict[int, SlideRole]) -> bool:
    """A slide with only a number and a picture after an answer: the next question, not one more answer picture, when an
    ANSWER slide follows it or its number carries on from the question before."""
    if k + 1 < len(nums) and roles[nums[k + 1]].role == ANSWER_MARKER:
        return True
    label = slide_number_label(by_no[nums[k]])
    before = [slide_number_label(by_no[n]) for n in unit.content_slides]
    return label is not None and any(b is not None and label == b + 1 for b in before)


def _written_round(run: List[int], marker: int, nums: List[int], by_no: Dict[int, Dict[str, Any]],
                   roles: Dict[int, SlideRole]) -> Tuple[List[Tuple[int, Optional[int], int, Optional[str]]], int]:
    """A round that asks all its questions, says "Answers!", and then shows question and answer in pairs, or only the answers.

    Returns ([(question slide, its first showing, answer slide, reason to review)], last slide used), all as positions in
    `nums`; ([], marker) when the slides do not follow that pattern."""
    if len(run) < 2:
        return [], marker
    by_label: Dict[int, int] = {}
    by_text: Dict[str, int] = {}
    for k in run:
        s = by_no[nums[k]]
        label, words = slide_number_label(s), _words_only(s)
        if label is not None:
            by_label[label] = k
        if len(words) > 30:
            by_text[words[:200]] = k
    if len(by_label) < 2 and len(by_text) < 2:
        return [], marker

    def first_showing(k: int) -> Optional[int]:
        s = by_no[nums[k]]
        words = _words_only(s)
        if len(words) > 30 and words[:200] in by_text:
            return by_text[words[:200]]
        first = by_label.get(slide_number_label(s) or -1)
        if first is None:
            return None
        w0 = _words_only(by_no[nums[first]])
        same = (not words and (not w0 or _pictures(s) & _pictures(by_no[nums[first]]) or not _pictures(s))) or (
            bool(words) and words[:25] == w0[:25])
        return first if same else None

    pairs: List[Tuple[int, Optional[int], int, Optional[str]]] = []
    k, end, seen = marker + 1, marker, set()
    while k < len(nums) and roles[nums[k]].role == CONTENT:
        first = first_showing(k)
        a = k + 1
        for m in range(k + 1, min(k + 4, len(nums))):      # an ANSWER slide, perhaps after a larger picture of the question
            if roles[nums[m]].role == ANSWER_MARKER:
                a = m + 1
                break
            if first_showing(m) is not None:
                break
        if first is None or first in seen or a >= len(nums) or roles[nums[a]].role != CONTENT or first_showing(a) is not None:
            break
        seen.add(first)
        # the repeat stands next to its answer, so it is the question slide unless only the first showing has the words
        q = k if _words_only(by_no[nums[k]]) or not _words_only(by_no[nums[first]]) else first
        pairs.append((q, first if q == k else k, a, None))
        end, k = a, a + 1
    if len(pairs) >= 2:
        return pairs, end

    # only the answers, in order: accepted when there is exactly one short answer slide per numbered question
    order = [by_label[x] for x in sorted(by_label)]
    if len(order) >= 2 and sorted(by_label) == list(range(1, len(order) + 1)):
        answers = []
        k = marker + 1
        while k < len(nums) and roles[nums[k]].role == CONTENT and len(answers) <= len(order):
            t = _norm(by_no[nums[k]].get("extracted_text"))
            if not t or "?" in t or len(t.split()) > 25 or slide_number_label(by_no[nums[k]]) is not None:
                break
            answers.append(k)
            k += 1
        if len(answers) == len(order):
            why = "written round: answers paired with the questions by their order, please check"
            return [(q, None, a, why) for q, a in zip(order, answers)], answers[-1]
    return [], marker


_TOPIC_LABEL_RE = re.compile(r"^([A-Z][A-Z &]*[A-Z])\s*-\s*(\d)$")


def topic_label_of(slide: Dict[str, Any]) -> Optional[str]:
    """'SUSTAINABILITY - 1' / 'PROBLEM SOLVING  - 1' -> 'Sustainability 1' (from the title or any one-line text box)."""
    cands = [slide.get("title") or ""] + _shape_text_list(slide)
    for c in cands:
        for line in _lines(c):
            m = _TOPIC_LABEL_RE.match(re.sub(r"\s+", " ", line.strip()))
            if m:
                return f"{m.group(1).title()} {m.group(2)}"
    return None


def looks_like_topic_board(slide: Dict[str, Any]) -> bool:
    text = _norm(slide.get("extracted_text"))
    return bool(_TOPIC_BOARD_RE.match(text)) and len(re.findall(r"\bQ\d\b", text)) >= 2


def _is_number_only_picture(slide: Dict[str, Any]) -> bool:
    text = _norm(slide.get("extracted_text"))
    has_pic = any(sh.get("type") == "PICTURE" for sh in slide.get("shapes") or [])
    return has_pic and (not text or bool(re.fullmatch(r"\W*\d{1,3}\W*", text)))


_SUMMARY_NUM_LINE_RE = re.compile(r"^\s*(?:Q\s*)?(\d{1,2})\s*[\.\):\-]\s+(.+)$", re.IGNORECASE)


def _leading_question_number(text: str) -> Optional[int]:
    m = re.match(r"^\s*(?:Q\s*)?(\d{1,2})\s*[\.\):\-]\s+", text or "", re.IGNORECASE)
    return int(m.group(1)) if m else None


def parse_numbered_summary_answers(ans_slide: Optional[Dict[str, Any]]) -> Dict[int, str]:
    """Extract {question_num: answer_text} from a written-round summary answer slide."""
    if not ans_slide:
        return {}
    raw = ans_slide.get("extracted_text") or ""
    out: Dict[int, str] = {}
    cur_num: Optional[int] = None
    for line in raw.splitlines():
        ln = line.strip()
        if not ln:
            continue
        m = _SUMMARY_NUM_LINE_RE.match(ln)
        if m:
            cur_num = int(m.group(1))
            out[cur_num] = m.group(2).strip()
        elif cur_num is not None and not re.match(r"^(?:answers?|solutions?)\W*$", ln, re.I):
            out[cur_num] = (out[cur_num] + " " + ln).strip()
    return out
