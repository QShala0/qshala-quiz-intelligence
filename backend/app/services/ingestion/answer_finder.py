"""Find the answer of a question that has no "Answer" slide after it.

About one question in ten in the stored decks has no slide that says "Answer". The answer is then the next slide, a box
that appears on a click, or a line in the presenter's notes. `slide_roles.analyze_deck` handles the decks with dividers;
this module only looks at the slides it left over.

How it decides:
  1. every place an answer can be gives points (`_candidates`);
  2. the deck's own style counts: a deck that keeps going question, answer, question, answer is trusted (`HABIT_MIN`);
  3. sure -> LIVE, unsure -> HELD for review, a class activity -> only REPORTED.

Pure Python on slide dicts: no database, no network, no AI.
"""
from __future__ import annotations

import difflib
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

LIVE, HELD, REPORT = "LIVE", "HELD", "REPORT"

LIVE_AT = 5             # points needed to go live
HELD_AT = 2             # points needed to be kept for review
HABIT_MIN = 6           # question/answer pairs before a deck counts as "question slide, then answer slide"
FURNITURE_MIN = 4       # a short text on this many slides is a heading or a menu, never a question or an answer
CLASS_DECK_SHARE = 0.15  # share of slides with class wording that makes a deck a lesson deck

_BADGE_RE = re.compile(r"^\W*(?:q\w*\W*)?\d{1,3}\s*[a-d]?\s*[.):]?\s*\*?\s*\W*$", re.I)
_URL_RE = re.compile(r"https?://\S+")
_IMAGE_NOTE_RE = re.compile(r"^\W*(?:larger|bigger) image.*$", re.I)
_ASK_RE = re.compile(
    r"\?|_{3,}|\b(?:fill in|name (?:this|the|these)|identify|guess (?:the|this)|connect|which|who (?:is|am|was)|"
    r"what (?:is|am|are|was)|where (?:is|am|are)|how many)\b", re.I)
_CLEAR_ASK_RE = re.compile(r"\?|_{3,}|\b(?:identify|who am i|name (?:this|the|these)|fill in)\b", re.I)
CLASS_WORDING_RE = re.compile(
    r"\b(?:your (?:team|partner|group|class|favou?rite|own|idea|neighbou?r|dish|pitch)|in (?:teams|pairs|groups)|discuss|"
    r"activity|facilitator|instructions?|rules?|minutes? (?:to|for)|let.?s|raise your hand|write down|think (?:of|about)|"
    r"come up with|students?|participants?|homework|did you|do you|have you|would you|can you (?:think|name|tell|spot)|"
    r"what do you think|what did (?:you|we)|how (?:do|did|would|can) (?:you|we)|what (?:would|can|do|should) (?:you|we)|"
    r"why (?:do|should) (?:you|we)|who here|ready|any guesses|guesses|agenda|objective|feedback|next week|today)\b", re.I)
_HEADING_RE = re.compile(
    r"^\W*(?:instructions?|assignment|example|structure of|zonal|partner|connect\b|long visual|round|clue|listen|collect|"
    r"enter\b|after your|story ?time|introducing|let|now\b|next\b|time (?:to|for)|did you|key |material|set \d|#?\d+\W*$|"
    r"audience|for eg|be (?:the|a)\b|sources?\b|question|activity|assessments?|thank|presented by)|\btime!$", re.I)
_NOTE_LINE_RE = re.compile(
    r"^(?:tn\b|note|facilitator|read|source|content source|https?:|ask|tell|explain|encourage|reference|image|video|play|"
    r"say\b|let)", re.I)
_SLIDE_ANSWER_RE = re.compile(r"(?:^|\n)\s*(?:correct\s+)?(?:answer|ans)\s*[:–-]\s*(\S.*)", re.I)
_NOTE_ANSWER_RE = re.compile(r"(?:^|\n)\s*(?:answer|ans)\s*[:\-–]\s*(.+)", re.I)


@dataclass
class Found:
    """One question found on a slide without a divider."""
    slide: int
    verdict: str                          # LIVE | HELD | REPORT
    answer: str = ""
    place: Optional[str] = None           # "next slide" | "next slide, picture only" | "click" | "notes" | None
    answer_slide: Optional[int] = None
    hide_shape: Optional[int] = None      # shape on the question slide that holds the answer ("click")
    points: int = 0
    reason: str = ""
    picture_only: bool = False


def _norm(text: Any) -> str:
    return "".join(re.findall(r"[^\W_]+", str(text or "").lower()))


def _flat(text: Any) -> str:
    return " ".join(str(text or "").split())


class _View:
    """What the finder needs to know about one slide."""

    def __init__(self, slide: Dict[str, Any], k: int, noise: Set[str]):
        self.k, self.n = k, int(slide["slide_number"])
        self.hidden = bool(slide.get("hidden"))
        self.notes = (slide.get("speaker_notes") or "").strip()
        shapes = slide.get("shapes") or []
        clicked = {a.get("target_id") for a in
                   list(slide.get("animations") or []) + list(slide.get("interactive_animations") or [])
                   if a.get("cls") == "entr"}
        self.all_boxes = [s for s in shapes if s.get("type") == "TEXT_BOX" and (s.get("text") or "").strip()]
        self.clicked = {id(s) for s in self.all_boxes if s.get("id") in clicked}
        self.media = {s["media_md5"] for s in shapes if s.get("media_md5") and s["media_md5"] not in noise}
        self.furniture: Set[str] = set()

    @property
    def boxes(self) -> List[Dict[str, Any]]:
        return [b for b in self.all_boxes if not self._skip(b["text"])]

    def _skip(self, text: str) -> bool:
        t = text.strip()
        return bool(_BADGE_RE.match(t) or _IMAGE_NOTE_RE.match(t) or all(_URL_RE.fullmatch(w) for w in t.split())
                    or _norm(t) in self.furniture)

    @property
    def text(self) -> str:
        return " ".join(_flat(b["text"]) for b in self.boxes)

    @property
    def question(self) -> str:
        """The text without short headings, when one box is clearly the question."""
        b = self.boxes
        if len(b) > 1:
            big = max(b, key=lambda x: len(x["text"]))
            if len(big["text"]) >= 50:
                b = [x for x in b if x is big or len(x["text"].split()) > 4 or "?" in x["text"]]
        return " ".join(_flat(x["text"]) for x in b)

    @property
    def filled(self) -> bool:
        return bool(self.text or self.media)


def _asks(v: _View) -> bool:
    t = v.text
    return len(t) > 12 and bool(_ASK_RE.search(t))


def looks_like_answer(text: str) -> bool:
    t = _flat(text)
    return bool(t) and len(t.split()) <= 14 and "?" not in t and "___" not in t and not _HEADING_RE.search(t)


def _next_filled(views: List[_View], k: int) -> Optional[_View]:
    return next((v for v in views[k + 1:k + 3] if v.filled), None)


def _repeats(question: str, slide_text: str) -> bool:
    q, t = _norm(question), _norm(slide_text)
    if len(q) <= 25:
        return False
    if q[:60] in t:
        return True
    return len(t) > len(q) and difflib.SequenceMatcher(None, q, t[:len(q) + 10], autojunk=False).ratio() > 0.9


def _candidates(views: List[_View], k: int, taken: Set[int]) -> List[Found]:
    """Every place the answer of slide k could be, best first."""
    v = views[k]
    q = v.question
    qn = _norm(q)
    out: List[Found] = []

    click = [b for b in v.boxes if id(b) in v.clicked and looks_like_answer(b["text"])]
    if len(click) == 1 and len(v.boxes) > 1 and _CLEAR_ASK_RE.search(q):
        out.append(Found(v.n, "", _flat(click[0]["text"]), "click", hide_shape=click[0].get("id"), points=3))

    nx = _next_filled(views, k)
    if nx is not None and nx.n not in taken and nx.hidden == v.hidden:
        text, first = nx.text, (nx.boxes[0]["text"].strip() if nx.boxes else "")
        labelled = _SLIDE_ANSWER_RE.search("\n".join(b["text"] for b in nx.boxes))
        if labelled:
            out.append(Found(v.n, "", _flat(labelled.group(1)), "next slide", nx.n, points=6))
        elif text and _repeats(q, text):
            extra = [_flat(b["text"]) for b in nx.boxes
                     if _norm(b["text"])[:40] not in qn and qn[:40] not in _norm(b["text"])]
            extra = [e for e in extra if looks_like_answer(e)]
            if extra:
                out.append(Found(v.n, "", extra[0], "next slide", nx.n, points=5))
        elif text and not (_CLEAR_ASK_RE.search(text) and len(text) > 30):
            line, whole, is_long = first.split("\n")[0], _flat(first), False
            ans = whole if looks_like_answer(whole) else line if looks_like_answer(line) else ""
            if not ans and whole and "?" not in whole and len(whole.split()) <= 45 and not _HEADING_RE.search(whole):
                ans, is_long = whole, True
            if ans and _norm(ans) not in qn:
                p = 2 - is_long + (len(ans.split()) <= 6) + bool(v.media & nx.media) - (len(text.split()) > 45)
                after = _next_filled(views, nx.k)
                p += after is None or _asks(after) or (bool(after.media) and not after.text)
                out.append(Found(v.n, "", ans, "next slide", nx.n, points=int(p)))
        elif not text and nx.media:
            out.append(Found(v.n, "", "", "next slide, picture only", nx.n, points=1))

    m = _NOTE_ANSWER_RE.search(v.notes)
    if m:
        out.append(Found(v.n, "", m.group(1).strip(), "notes", points=4))
    else:
        lines = [ln.strip() for ln in v.notes.split("\n") if ln.strip() and not _URL_RE.match(ln.strip())]
        if lines and looks_like_answer(lines[0]) and not _NOTE_LINE_RE.match(lines[0]) and len(lines[0].split()) <= 8:
            out.append(Found(v.n, "", lines[0], "notes", points=2))
    return sorted(out, key=lambda f: -f.points)


def find_answers(slides: List[Dict[str, Any]], taken: Set[int], noise: Optional[Set[str]] = None) -> List[Found]:
    """Questions on the slides not in `taken` (slide numbers already used by a question, a divider or a heading role)."""
    ordered = sorted((s for s in slides if s.get("slide_number") is not None), key=lambda s: int(s["slide_number"]))
    views = [_View(s, k, noise or set()) for k, s in enumerate(ordered)]
    counts: Counter = Counter()
    for v in views:
        counts.update({_norm(b["text"]) for b in v.all_boxes if len(b["text"].split()) <= 8})
    furniture = {t for t, c in counts.items() if c >= FURNITURE_MIN}
    for v in views:
        v.furniture = furniture

    asking = [v.k for v in views if v.n not in taken and _asks(v)]
    cands: Dict[int, List[Found]] = {k: _candidates(views, k, taken) for k in asking}
    style = Counter(c[0].place.split(",")[0] for k, c in cands.items()
                    if c and c[0].points >= 3 and not CLASS_WORDING_RE.search(views[k].text))
    habit = style["next slide"] >= HABIT_MIN
    picture_only: Set[int] = set()
    if habit:                      # statements and bare pictures are questions too in such a deck
        used = {c[0].answer_slide for c in cands.values() if c and c[0].answer_slide}
        for v in views:
            if v.n in taken or v.n in used or v.k in cands:
                continue
            nx = _next_filled(views, v.k)
            if nx is None or nx.n in taken:
                continue
            if len(v.text) >= 60 and not CLASS_WORDING_RE.search(v.text):
                c = [x for x in _candidates(views, v.k, taken) if x.answer]
                if c:
                    cands[v.k] = c
                    used.add(c[0].answer_slide)
            elif not v.text and v.media & nx.media and looks_like_answer(nx.text):
                cands[v.k] = [Found(v.n, "", _flat(nx.boxes[0]["text"]), "next slide", nx.n, points=2, picture_only=True)]
                picture_only.add(v.k)
                used.add(nx.n)
    lesson = sum(bool(CLASS_WORDING_RE.search(v.text)) for v in views) / max(1, len(views)) > CLASS_DECK_SHARE

    out: List[Found] = []
    answers: Set[int] = set()
    for k in sorted(cands):
        v, c = views[k], cands[k]
        if v.n in answers or (not v.question and k not in picture_only):
            continue
        best = c[0] if c else Found(v.n, "")
        points = strong = best.points
        if best.place and style[best.place.split(",")[0]] >= 4:
            points += 1
        if len(c) > 1 and best.answer and _norm(c[1].answer)[:12] == _norm(best.answer)[:12]:
            points += 1                                        # two places give the same answer
        if (_CLEAR_ASK_RE.search(v.question) and len(v.question) > 60) or (habit and len(v.question) > 100):
            points += 1
        if CLASS_WORDING_RE.search(v.question):
            points -= 3
        if lesson:
            points -= 1
        trusted = habit or strong >= 5 or (strong >= 4 and best.place == "notes")
        if best.answer and points >= LIVE_AT and trusted and k not in picture_only:
            best.verdict = LIVE
        elif (points >= HELD_AT and (c or len(v.question) > 60)) or (
                not lesson and _CLEAR_ASK_RE.search(v.question) and len(v.question) > 40
                and not CLASS_WORDING_RE.search(v.question)):
            best.verdict = HELD
            best.reason = ("no answer found on the slides around this question" if not best.answer and not best.answer_slide
                           else "the answer is only a picture" if not best.answer
                           else "the question is only a picture" if k in picture_only
                           else f"no \"Answer\" slide: answer taken from the {best.place}, please check")
        else:
            best.verdict = REPORT
        best.points = points
        if best.answer_slide and best.verdict != REPORT:
            answers.add(best.answer_slide)
        out.append(best)
    return out
