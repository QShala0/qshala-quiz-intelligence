"""Long Visual Connect (LVC) rounds: find them in a deck, one round = one question.

An LVC round shows numbered clues ("1.", "2.", ...) in sets ("SET 1 +30", "Set - 2 +30/-15"), asks for the theme
("WHAT'S THE THEME?", "Theme?", or a plain "ANSWER!" slide), shows the theme answer on the next slide, and then
usually reveals every clue again with its own answer. Nothing is fixed: the number of clues (6 to 15 seen), of sets
(none to 5) and the set sizes all vary, so they are read from the slides, never assumed.

Traps (worked example: a 9-clue, 3-set round spanning 37 slides):
  * "ANSWER? SET 1 +30" between sets is a prompt holding no answer, and repeats the set header (as does the closing
    "Set - 1 +40/-20" in other decks): a header for the set already open closes it.
  * the theme answer is the slide AFTER the theme prompt.
  * a per-clue reveal answer can be a picture with no text; a clue can be text only, or several pictures.
  * a round spans ~37 slides with several ANSWER-looking markers inside, so it is found before the generic
    question/answer walk in slide_roles.analyze_deck and taken out of it whole.

Detection never trusts a title alone (an agenda slide "1 Long visual connect" is not a round): a round needs at least
4 numbered clues in order AND sets (>= 2 set headers) or a theme prompt.

`find_lvc_rounds` works on a light view of each slide (number, text, has a picture, hidden), so it runs on parser
slides during ingestion and on stored `slides` rows when measuring the bank.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

TITLE_RE = re.compile(r"long\s+visual[\s\-\u2013]+connect|\bLVC\b", re.I)
THEME_RE = re.compile(r"what['\u2019\ufffd]?\s*s\s+the\s+(?:overall\s+)?theme|^\W*(?:the\s+)?theme\s*\?\W*$|"
                      r"any\s+gues\w*\s+(?:on|at)\s+the\s+overall\s+(?:theme|connection)|^\W*and\s+the\s+theme\s+is|"
                      r"^\W*theme\s+answer\W*$", re.I)
SET_RE = re.compile(r"^\W*(?:answer\s*\?\s*)?set\s*[-\u2013\u2014\ufffd:]?\s*(\d{1,2})\b(.*)$", re.I | re.S)
SET_PREFIX_RE = re.compile(
    r"^\W*(?:answer\s*\?\s*)?set\s*[-\u2013\u2014\ufffd:]?\s*\d{1,2}"
    r"(?:\s*\+\s*\d+(?:\s*/\s*[-\u2013\u2212\ufffd]?\s*\d+)?)?(?=\s|$|[:.\-\u2013\u2014])[:.\-\u2013\u2014\s]*",
    re.I,
)


def clean_clue_line(line: str) -> str:
    """Normalize tab gaps to ' · ' and strip glitching leading/standalone 'SET <n>' headers from an LVC clue line."""
    normalized = re.sub(r" {2,}", " ", re.sub(r"\t+", " \u00b7 ", line or "")).strip()
    if not normalized:
        return ""
    return SET_PREFIX_RE.sub("", normalized).strip()
POINTS_RE = re.compile(r"\+\s*(\d{1,3})(?:\s*/\s*[-\u2013\u2212\ufffd]?\s*(\d{1,3}))?")
ANSWER_PROMPT_RE = re.compile(r"^\W*answer\s*\?", re.I)
ANSWER_MARKER_RE = re.compile(r"^\W*(?:the\s+)?answers?\s*!*\W*$", re.I)
CLUE_RE = re.compile(r"^\s*(\d{1,2})\s*[.)]\s*(.*)$", re.S)
STATED_RE = re.compile(r"(\d{1,2})\s+(?:visual\s+)?(?:elements|images|clues|pictures)\b", re.I)
PREAMBLE_RE = re.compile(r"\b(?:rules?|instructions?|what\s+connects|connected\s+by\s+a\s+theme|ready\s*\??|for\s+example|"
                         r"sets?\b|elements|visual)", re.I)
REVEAL_INTRO_RE = re.compile(r"^\W*(?:answers?|let[\u2019']?s\s+(?:break\s+it\s+down|look\s+at)|breakdown)\b", re.I)
BOUNDARY_RE = re.compile(r"^\W*(?:round\b|rules\b|instructions\b|audience\s+questions?|that[\u2019'\ufffd]?s\s+it|scores?\W*$|more\s+questions|"
                         r"time\s+for|buzzers?\b|feedback|mini\s+mission|over\s+to|round\s+of\s+questions|thank\s+you|"
                         r"special\s+mention|questions?\s+for\s+the\s+audience)", re.I)

MIN_CLUES = 4
LOOKBACK = 8          # slides before clue 1 searched for the round's title / rules


@dataclass
class SlideView:
    n: int
    text: str
    has_picture: bool = False
    hidden: bool = False
    media: frozenset = frozenset()        # picture identities, when the caller has them (parser slides)

    @property
    def lines(self) -> List[str]:
        return [l.strip() for l in re.split(r"[\n\x0b|]+", self.text or "") if l.strip()]

    @property
    def first(self) -> str:
        ls = self.lines
        return ls[0] if ls else ""


@dataclass
class LvcSet:
    set_no: int
    points: Optional[int] = None
    wrong: Optional[int] = None
    header_slide: Optional[int] = None


@dataclass
class LvcClue:
    n: int
    slide: int
    set_no: Optional[int]
    text: str = ""
    answer_slide: Optional[int] = None


@dataclass
class LvcRound:
    start: int
    end: int
    clue_slides: List[int]
    sets: List[LvcSet]
    clues: List[LvcClue]
    preamble_slides: List[int] = field(default_factory=list)
    theme_prompt_slide: Optional[int] = None
    theme_answer_slide: Optional[int] = None
    reveal_slides: List[int] = field(default_factory=list)
    reveal_answers: List[str] = field(default_factory=list)   # answer texts in reveal order when they could not be paired
    stated_count: Optional[int] = None
    signals: List[str] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)

    @property
    def content_slides(self) -> List[int]:
        """Slides shown before the theme answer: preamble, set headers, clues, prompts."""
        last = self.theme_prompt_slide or (self.clue_slides[-1] if self.clue_slides else self.start)
        return [n for n in self.all_slides if n <= last]

    all_slides: List[int] = field(default_factory=list)
    needs_review: bool = False            # the round is found, but its theme is a guess


# ------------------------------------------------------------------------------------------------ slide views

def view_of_parser_slide(s: Dict[str, Any]) -> SlideView:
    """A parser slide (pptx_parser): text from its text shapes in order, pictures from its picture shapes."""
    parts: List[str] = []
    pic = False
    for sh in s.get("shapes") or []:
        t = sh.get("type")
        if t in ("TEXT_BOX", "TABLE", "PLACEHOLDER") and (sh.get("text") or "").strip():
            parts.append(sh["text"].strip())
        if t == "PICTURE":
            pic = True
    text = "\n".join(parts) if parts else (s.get("extracted_text") or s.get("title") or "")
    media = frozenset(sh["media_md5"] for sh in s.get("shapes") or [] if sh.get("type") == "PICTURE" and sh.get("media_md5"))
    return SlideView(int(s["slide_number"]), text, pic, bool(s.get("hidden")), media)


def view_of_stored_slide(n: int, title: Optional[str], extracted_text: Optional[str], has_images: Optional[bool]) -> SlideView:
    """A stored `slides` row. The title is usually also the first line of extracted_text; it is used only when not."""
    t, x = (title or "").strip(), (extracted_text or "").strip()
    if re.fullmatch(r"Slide\s+\d+", t) and not x:
        t = ""                                              # the stored fallback title of an untitled slide
    text = x if (not t or x.startswith(t)) else f"{t}\n{x}"
    return SlideView(int(n), text, bool(has_images), False)


# ------------------------------------------------------------------------------------------------ classifiers

def _set_header(v: SlideView) -> Optional[Tuple[int, Optional[int], Optional[int], bool]]:
    """(set number, points, wrong, is_answer_prompt) when the slide is a set header or an 'ANSWER? SET n' prompt."""
    flat = " ".join(v.lines)
    if len(flat) > 60:
        return None
    m = SET_RE.match(flat)
    if not m:
        return None
    p = POINTS_RE.search(m.group(2) or "")
    prompt = bool(ANSWER_PROMPT_RE.match(flat))
    if not p and not prompt and len((m.group(2) or "").strip()) > 25:
        return None
    return (int(m.group(1)), int(p.group(1)) if p else None,
            int(p.group(2)) if p and p.group(2) is not None else None, prompt)


def _clue_number(v: SlideView) -> Optional[Tuple[int, str]]:
    """(number, clue text) for a clue slide: its text starts with "N." and is short (a picture clue has no other text)."""
    ls = v.lines
    if not ls:
        return None
    m = CLUE_RE.match(ls[0])
    if not m:
        return None
    rest = " ".join([m.group(2)] + ls[1:]).strip()
    if len(rest) > 400:                       # a clue can be a mini-connect with several text parts
        return None
    return int(m.group(1)), rest


def _is_theme_prompt(v: SlideView) -> bool:
    flat = " ".join(v.lines)
    return bool(THEME_RE.search(flat)) and len(flat) <= 80


def _is_empty(v: SlideView) -> bool:
    return not v.lines


# ------------------------------------------------------------------------------------------------ the round parser

def _parse_from(views: List[SlideView], k1: int) -> Optional[LvcRound]:
    """Try to read an LVC round whose clue 1 is views[k1]."""
    # ---- preamble: back from clue 1 over set-1 header / rules / ready slides; up to LOOKBACK for the round title
    k0 = k1
    j = k1 - 1
    while j >= 0 and k1 - j <= 4:
        v = views[j]
        if TITLE_RE.search(v.text) and len(" ".join(v.lines)) <= 90:
            k0 = j                                          # the round title: the round starts here, never before it
            if j > 0 and TITLE_RE.search(views[j - 1].text) and len(" ".join(views[j - 1].lines)) <= 90:
                k0 = j - 1                                  # a title slide, then rules that also name the round
            break
        if _set_header(v) or PREAMBLE_RE.search(v.first) or _is_empty(v):
            k0 = j
            j -= 1
            continue
        break
    title_at = None
    for j in range(k1 - 1, max(-1, k1 - 1 - LOOKBACK), -1):
        if TITLE_RE.search(views[j].text) and len(" ".join(views[j].lines)) <= 90:
            title_at = j
            break
        if BOUNDARY_RE.match(views[j].first) and not TITLE_RE.search(views[j].text) and not PREAMBLE_RE.search(views[j].first):
            break                                           # rules / instructions slides are the round's own preamble
    if title_at is not None and title_at < k0:
        k0 = title_at                                   # the title and everything up to clue 1 (rules, a worked example)
    preamble = [views[k].n for k in range(k0, k1)]
    stated = None
    for k in range(k0, k1):
        m = STATED_RE.search(views[k].text)
        if m:
            stated = int(m.group(1))
            break

    # ---- clue phase
    sets: List[LvcSet] = []
    clues: List[LvcClue] = []
    clue_slides: List[int] = []
    cur: Optional[LvcSet] = None
    expected = 1
    theme_prompt = theme_answer = None
    for k in range(k0, len(views)):
        v = views[k]
        if k >= k1 and _is_theme_prompt(v):
            theme_prompt = k
            break
        sh = _set_header(v)
        if sh:
            no, pts, wrong, prompt = sh
            if cur is not None and no == cur.set_no:
                continue                                    # closing header or "ANSWER? SET n" prompt
            if prompt:
                continue
            cur = LvcSet(no, pts, wrong, v.n)
            sets.append(cur)
            continue
        if k < k1:
            continue
        cn = _clue_number(v)
        if not cn and expected > 1 and v.lines:
            m = CLUE_RE.match(v.lines[0])           # the next number in the run: a long (table) clue is still a clue
            if m and int(m.group(1)) == expected:
                cn = (expected, " ".join([m.group(2)] + v.lines[1:]).strip()[:400])
        if cn and cn[0] == expected:
            clues.append(LvcClue(cn[0], v.n, cur.set_no if cur else None, cn[1]))
            clue_slides.append(v.n)
            expected += 1
            continue
        if _is_empty(v) or ANSWER_PROMPT_RE.match(v.first):
            continue
        if ANSWER_MARKER_RE.match(v.first) and len(clues) >= MIN_CLUES:
            theme_prompt = k                                # no theme prompt: a plain "ANSWER!" asks for the theme
            break
        break                                               # anything else ends the clue phase
    if len(clues) < MIN_CLUES:
        return None

    signals = ["NUMBERED_CLUES"]
    if len(sets) >= 2:
        signals.append("SETS")
    if theme_prompt is not None and any(_is_theme_prompt(views[k]) for k in range(theme_prompt, min(len(views), theme_prompt + 2))):
        signals.append("THEME_PROMPT")
    if title_at is not None:
        signals.append("TITLE")

    reasons: List[str] = []
    end_k = (theme_prompt if theme_prompt is not None else k1 + len(clues) - 1)
    if theme_prompt is not None:
        for k in range(theme_prompt + 1, min(len(views), theme_prompt + 3)):
            if not _is_empty(views[k]) and not ANSWER_MARKER_RE.match(views[k].first) and not _is_theme_prompt(views[k]):
                theme_answer = k
                break
    if theme_answer is None:
        reasons.append("theme answer slide not found")
    else:
        end_k = theme_answer

    # ---- reveal: "N." (the clue again) then its answer slide, for N = 1..clues
    reveal: List[int] = []
    if theme_answer is not None:
        k = theme_answer + 1
        if k < len(views) and REVEAL_INTRO_RE.match(views[k].first) and not _clue_number(views[k]):
            reveal.append(views[k].n)
            k += 1
        r = 1
        by_n = {c.n: c for c in clues}
        while k < len(views) and r <= len(clues):
            v = views[k]
            cn = _clue_number(v)
            if BOUNDARY_RE.match(v.first) or _set_header(v):
                break
            if cn and cn[0] == r:
                ans_k = k + 1 if k + 1 < len(views) else None
                if ans_k is not None:
                    a = views[ans_k]
                    nxt = _clue_number(a)
                    if BOUNDARY_RE.match(a.first) or (nxt and nxt[0] == r + 1):
                        ans_k = None
                    elif len(" ".join(a.lines)) > 90:
                        ans_k = None                        # an explanation, not a clue's answer
                        if "?" not in a.text and r == len(clues):
                            reveal.append(v.n)              # the last clue again, then the round's closing note
                            reveal.append(a.n)
                            k += 2
                            r += 1
                            break
                reveal.append(v.n)
                if ans_k is not None:
                    by_n[r].answer_slide = views[ans_k].n
                    reveal.append(views[ans_k].n)
                    k = ans_k + 1
                else:
                    k += 1
                r += 1
                continue
            break
        paired = sum(1 for c in clues if c.answer_slide is not None)
        if paired >= 3:
            signals.append("NUMBERED_REVEAL")
        if r == 1 and k < len(views) and _set_header(views[k]):
            # a reveal laid out by set ("Set 1", its answers, "Set 2", ...): answers in clue order
            ans_k: List[int] = []
            j = k
            while j < len(views) and len(ans_k) < len(clues):
                v = views[j]
                if _set_header(v):
                    reveal.append(v.n)
                elif v.lines and not BOUNDARY_RE.match(v.first):
                    ans_k.append(j)
                    reveal.append(v.n)
                else:
                    break
                j += 1
            if len(ans_k) == len(clues):
                for c, a in zip(clues, ans_k):
                    c.answer_slide = views[a].n
                r = len(clues) + 1
                if "NUMBERED_REVEAL" not in signals:
                    signals.append("SET_REVEAL")
            else:
                reasons.append(f"set-by-set reveal shows {len(ans_k)} answers for {len(clues)} clues: not paired")
                r = len(clues) + 1
        if r == 1:
            reasons.append("per-clue answers are not numbered on the reveal slides: not paired")
            # the reveal still belongs to the round: take its slides up to the next boundary (at most 2 per clue)
            k = (next(i for i, x in enumerate(views) if x.n == reveal[-1]) + 1) if reveal else theme_answer + 1
            while k < len(views) and k <= theme_answer + 2 * len(clues) + 1:
                v = views[k]
                if BOUNDARY_RE.match(v.first) or _set_header(v) or (_clue_number(v) and _clue_number(v)[0] == 1) \
                        or ("?" in v.text and len(v.text) > 60):
                    break
                reveal.append(v.n)
                k += 1
        elif r <= len(clues):
            reasons.append(f"per-clue reveal stops after clue {r - 1} of {len(clues)}")
        if reveal:
            end_k = max(end_k, next(i for i, x in enumerate(views) if x.n == reveal[-1]))
    if not ("SETS" in signals or "THEME_PROMPT" in signals or ("TITLE" in signals and "NUMBERED_REVEAL" in signals)):
        return None                                         # never numbered clues + a title alone
    if not _is_a_round(theme_answer, signals, clues):
        return None
    if stated is not None and stated != len(clues):
        reasons.append(f"rules say {stated} elements, found {len(clues)} numbered clues")
    if sets:
        sized = {s.set_no: sum(1 for c in clues if c.set_no == s.set_no) for s in sets}
        if any(v == 0 for v in sized.values()):
            reasons.append("a set header with no clues after it")
    all_slides = [views[k].n for k in range(k0, end_k + 1)]
    return LvcRound(start=views[k0].n, end=views[end_k].n, clue_slides=clue_slides, sets=sets, clues=clues,
                    preamble_slides=preamble, theme_prompt_slide=views[theme_prompt].n if theme_prompt is not None else None,
                    theme_answer_slide=views[theme_answer].n if theme_answer is not None else None,
                    reveal_slides=reveal, stated_count=stated, signals=signals, reasons=reasons, all_slides=all_slides)


def _is_a_round(theme_answer: Optional[int], signals: List[str], clues: List[LvcClue]) -> bool:
    """The last word on a candidate: an LVC has ONE theme answer (after a theme prompt, or after the round's answer
    marker when the round has an LVC title or re-shows every clue with its answer), and its clues are clues, not
    questions. "Set 1 / Set 2" headers
    over ordinary numbered questions, with no theme, are a question round."""
    if theme_answer is None or not ("THEME_PROMPT" in signals or "TITLE" in signals or "NUMBERED_REVEAL" in signals):
        return False
    questions = sum(1 for c in clues if "?" in (c.text or ""))
    return questions <= 0.3 * len(clues)


PROMPT_RE = re.compile(r"^\W*(?:your\s+final\s+attempt|what\s+connects|any\s+gues\w*|ready\s*\??\W*$)", re.I)


def _is_clue_slide(v: SlideView) -> bool:
    return (v.has_picture or bool(v.lines)) and not PROMPT_RE.match(v.first) and not ANSWER_PROMPT_RE.match(v.first)


def _norm(t: str) -> str:
    return re.sub(r"\W+", " ", (t or "").lower()).strip()


def _parse_sets_from(views: List[SlideView], k1: int) -> Optional[LvcRound]:
    """An LVC whose clues are NOT numbered (QShala demo template): the clues are the slides inside each set,
    "Set n" headers open (and often close) a set. views[k1] is the "Set 1" header."""
    k = k1 + 1
    while k < len(views) and _is_empty(views[k]) and not views[k].has_picture:
        k += 1
    if k < len(views) and (_clue_number(views[k]) or (0, ""))[0] == 1:
        return None                                         # numbered clues: _parse_from reads this round
    # preamble, as for numbered rounds (title / rules / "what connects" just before Set 1)
    k0 = k1
    title_at = None
    for j in range(k1 - 1, max(-1, k1 - 1 - LOOKBACK), -1):
        v = views[j]
        if TITLE_RE.search(v.text) and len(" ".join(v.lines)) <= 90:
            title_at = k0 = j
            break
        if PREAMBLE_RE.search(v.first) or PROMPT_RE.match(v.first) or _is_empty(v):
            k0 = j
            continue
        break
    stated = next((int(m.group(1)) for j in range(k0, k1) for m in [STATED_RE.search(views[j].text)] if m), None)

    sets: List[LvcSet] = []
    clues: List[LvcClue] = []
    cur: Optional[LvcSet] = None
    is_open = False
    per_set_answers: Dict[int, List[int]] = {}
    in_set_reveal = False
    theme_prompt = None
    k = k1
    while k < len(views):
        v = views[k]
        sh = _set_header(v)
        if sh and not sh[3]:
            no, pts, wrong, _ = sh
            if cur is not None and no == cur.set_no:
                is_open = False                              # closing header
            elif cur is None or no == cur.set_no + 1:
                cur = LvcSet(no, pts, wrong, v.n)
                sets.append(cur)
                is_open, in_set_reveal = True, False
            else:
                break
            k += 1
            continue
        if BOUNDARY_RE.match(v.first) and not PREAMBLE_RE.search(v.first):
            break
        later_set = any((_set_header(views[j]) or (0,))[0] == (cur.set_no + 1 if cur else 1)
                        for j in range(k + 1, min(len(views), k + 12)))
        if _is_theme_prompt(v) or THEME_RE.search(v.first):
            if later_set:                                   # a per-set "any guesses?" prompt, more sets follow
                k += 1
                continue
            theme_prompt = k
            break
        if REVEAL_INTRO_RE.match(v.first) and cur is not None:
            in_set_reveal = True                            # "Let's look at what these elements are!" for this set
            is_open = False
            k += 1
            continue
        if in_set_reveal:
            if v.lines and _is_clue_slide(v):
                per_set_answers.setdefault(cur.set_no, []).append(v.n)
            k += 1
            continue
        if cur is not None and _is_clue_slide(v):
            if not is_open and not sets:
                break
            clues.append(LvcClue(len(clues) + 1, v.n, cur.set_no, " ".join(v.lines)))
        k += 1
    if len(sets) < 2 or len(clues) < MIN_CLUES:
        return None
    reasons: List[str] = []
    signals = ["SETS", "UNNUMBERED_CLUES"] + (["TITLE"] if title_at is not None else [])
    end_k = (theme_prompt if theme_prompt is not None else k - 1)
    theme_answer = None
    if theme_prompt is not None:
        signals.append("THEME_PROMPT")
        for j in range(theme_prompt + 1, min(len(views), theme_prompt + 3)):
            if not _is_empty(views[j]) and not ANSWER_MARKER_RE.match(views[j].first) and not _is_theme_prompt(views[j]):
                theme_answer = j
                break
    if theme_answer is None:
        reasons.append("theme answer slide not found")
    else:
        end_k = theme_answer
    # per-set reveals: pair in order when the counts match
    for st in sets:
        cs = [c for c in clues if c.set_no == st.set_no]
        ans = per_set_answers.get(st.set_no, [])
        if ans and len(ans) == len(cs):
            for c, a in zip(cs, ans):
                c.answer_slide = a
    reveal: List[int] = []
    reveal_answers: List[str] = []
    if theme_answer is not None and theme_answer + 1 < len(views) and REVEAL_INTRO_RE.match(views[theme_answer + 1].first):
        j = theme_answer + 1
        reveal.append(views[j].n)
        j += 1
        clue_texts = {_norm(c.text) for c in clues if c.text}
        cand: List[int] = []
        while j < len(views) and j <= theme_answer + 3 * len(clues) + 2:
            v = views[j]
            if BOUNDARY_RE.match(v.first) or _set_header(v) or ("?" in v.text and len(v.text) > 60):
                break
            reveal.append(v.n)
            if v.lines and _norm(v.text) not in clue_texts and len(" ".join(v.lines)) <= 60:
                cand.append(j)
            j += 1
        end_k = j - 1
        if len(cand) == len(clues) and (stated is None or stated == len(clues)):
            for c, a in zip(clues, cand):
                c.answer_slide = views[a].n
        else:
            reveal_answers = [" ".join(views[a].lines) for a in cand]
            reasons.append(f"reveal shows {len(cand)} answers for {len(clues)} clue slides: not paired, kept in order")
    if not _is_a_round(theme_answer, signals, clues):
        return None
    if stated is not None and stated != len(clues):
        reasons.append(f"rules say {stated} elements, found {len(clues)} clue slides")
    all_slides = [views[x].n for x in range(k0, end_k + 1)]
    return LvcRound(start=views[k0].n, end=views[end_k].n, clue_slides=[c.slide for c in clues], sets=sets, clues=clues,
                    preamble_slides=[views[x].n for x in range(k0, k1)],
                    theme_prompt_slide=views[theme_prompt].n if theme_prompt is not None else None,
                    theme_answer_slide=views[theme_answer].n if theme_answer is not None else None,
                    reveal_slides=reveal, reveal_answers=reveal_answers, stated_count=stated, signals=signals,
                    reasons=reasons, all_slides=all_slides)


# ------------------------------------------------------------------------------------------------ rounds without numbers

LOOSE_TITLE_RE = re.compile(r"(?:long|short)\s+visual[\s\-\u2013]+connect|\bLVC\b|^\W*what\s+connects\s+all\s+(?:of\s+)?these\W*$",
                            re.I)
POINTS_LINE_RE = re.compile(r"^\W*\+?\s*(\d{1,3})\s*/\s*[-\u2013\u2212]?\s*(\d{1,3})\W*$")
LOOSE_PROMPT_RE = re.compile(r"^\W*(?:(?:overall\s+)?(?:theme|answer)\s*\??|any\s+gues\w*.{0,20}|gues\w*\s*\??|ready\s*\??|questions?)\W*$", re.I)
MAX_ROUND = 70          # slides from the title to the end of the reveal


def _words(v: SlideView) -> str:
    return _norm(" ".join(ln for ln in v.lines if not POINTS_LINE_RE.match(ln) and not re.fullmatch(r"\W*\d{1,2}\W*", ln)))


def _same_slide(a: SlideView, b: SlideView) -> bool:
    """b shows a again: the same pictures, or the same words when there are no pictures."""
    if a.media or b.media:
        return bool(a.media and b.media) and len(a.media & b.media) * 2 >= max(len(a.media), len(b.media))
    return len(_words(a)) > 12 and _words(a) == _words(b)


def _is_furniture(v: SlideView) -> bool:
    """A slide that is neither a clue nor an answer: set header, points, prompt, marker, instructions."""
    if v.media or v.has_picture:
        return False
    flat = " ".join(v.lines)
    return (not flat or bool(POINTS_LINE_RE.match(flat)) or _set_header(v) is not None or _is_theme_prompt(v)
            or bool(LOOSE_PROMPT_RE.match(flat)) or bool(ANSWER_MARKER_RE.match(flat)))


def _parse_repeats_from(views: List[SlideView], t: int) -> Optional[LvcRound]:
    """A titled round whose clues are not numbered in order: the clue slides, the theme, then the same clue slides again,
    each followed by its answer. The repeat itself shows which slides are clues."""
    last = min(len(views), t + MAX_ROUND)
    first = again = None
    for i in range(t + 1, last):
        if _is_furniture(views[i]):
            continue
        j = next((j for j in range(i + 3, last) if _same_slide(views[i], views[j])), None)
        if j is not None:
            first, again = i, j
            break
        if i - t > LOOKBACK:
            return None
    if first is None:
        return None

    clue_at: List[int] = []
    shown_again: List[int] = []
    j = again
    for i in range(first, again):
        if _is_furniture(views[i]):
            continue
        hit = next((k for k in range(j, last) if _same_slide(views[i], views[k])), None)
        if hit is not None:
            clue_at.append(i)
            shown_again.append(hit)
            j = hit + 1
    if len(clue_at) < 3 or sum("?" in views[i].text for i in clue_at) > 0.3 * len(clue_at):
        return None

    usable = lambda v: bool(v.lines) and not _is_furniture(v) and not BOUNDARY_RE.match(v.first)
    repeats = set(shown_again)
    sets: List[LvcSet] = []
    clues: List[LvcClue] = []
    end = again
    for n, (i, k) in enumerate(zip(clue_at, shown_again), start=1):
        start_of_gap = clue_at[n - 2] + 1 if n > 1 else t + 1
        header = next((views[h] for h in range(i - 1, start_of_gap - 1, -1)
                       if _is_furniture(views[h]) and (_set_header(views[h]) or POINTS_LINE_RE.match(" ".join(views[h].lines)))), None)
        own = next((POINTS_LINE_RE.match(ln) for ln in views[i].lines if POINTS_LINE_RE.match(ln)), None)
        pts = own or (header and POINTS_RE.search("+" + header.text.split()[-1].lstrip("+")))
        if header is not None or own or not sets:
            sets.append(LvcSet(len(sets) + 1, int(pts.group(1)) if pts else None,
                               int(pts.group(2)) if pts and pts.group(2) else None, header.n if header else None))
        a = k + 1 if k + 1 < len(views) and k + 1 not in repeats and k + 1 <= last else None
        if a is not None and (_is_furniture(views[a]) or BOUNDARY_RE.match(views[a].first)):
            a = None
        clues.append(LvcClue(n, views[i].n, sets[-1].set_no, " ".join(views[i].lines)[:400], views[a].n if a is not None else None))
        end = max(end, a if a is not None else k)
    paired = sum(c.answer_slide is not None for c in clues)
    if paired * 2 < len(clues):
        return None

    late = False
    theme = next((k for k in range(again - 1, clue_at[-1], -1) if usable(views[k]) or (views[k].media and not views[k].lines)), None)
    if theme is None and end + 1 < len(views) and usable(views[end + 1]) and len(views[end + 1].lines) <= 3 \
            and len(" ".join(views[end + 1].lines)) <= 60:
        theme = end + 1                                 # the theme is shown last, after every clue's answer
        end = theme
        late = True
    reasons = [] if theme is not None else ["theme answer slide not found"]
    if late:
        reasons.append("theme taken from the slide after the last answer: please check")
    if theme is not None and not views[theme].lines:
        reasons.append("the theme answer is only a picture")
    prompt = next((k for k in range(clue_at[-1] + 1, again) if k != theme), None)
    return LvcRound(start=views[t].n, end=views[end].n, clue_slides=[views[i].n for i in clue_at], sets=sets, clues=clues,
                    preamble_slides=[views[k].n for k in range(t, first)],
                    theme_prompt_slide=views[prompt].n if prompt is not None and (theme is None or prompt < theme) else None,
                    theme_answer_slide=views[theme].n if theme is not None else None,
                    reveal_slides=[views[k].n for k in range(again, end + 1) if k != theme],
                    signals=["TITLE", "REPEATED_CLUES"], reasons=reasons,
                    all_slides=[views[k].n for k in range(t, end + 1)], needs_review=late)


def _add_repeat_rounds(vs: List[SlideView], out: List[LvcRound]) -> List[LvcRound]:
    """Rounds the numbered reading missed, or read with a clue as the theme."""
    at = {v.n: k for k, v in enumerate(vs)}
    wrong = [r for r in out if r.theme_answer_slide is None or (
        r.clues and _same_slide(vs[at[r.clues[0].slide]], vs[at[r.theme_answer_slide]]))]
    kept = [r for r in out if r not in wrong]
    for k, v in enumerate(vs):
        if not LOOSE_TITLE_RE.search(" ".join(v.lines)) or any(r.start <= v.n <= r.end for r in kept):
            continue
        r = _parse_repeats_from(vs, k)
        if r is not None and not any(r.start <= o.end and o.start <= r.end for o in kept):
            kept.append(r)
    for r in wrong:                                     # nothing better found: keep the first reading
        if not any(r.start <= o.end and o.start <= r.end for o in kept):
            kept.append(r)
    return sorted(kept, key=lambda r: r.start)


def find_lvc_rounds(views: Iterable[SlideView]) -> List[LvcRound]:
    """Every LVC round in a deck, in slide order, never overlapping."""
    vs = sorted(views, key=lambda v: v.n)
    out: List[LvcRound] = []
    k = 0
    while k < len(vs):
        free = not out or vs[k].n > out[-1].end
        sh = _set_header(vs[k]) if free else None
        if sh and sh[0] == 1 and not sh[3]:
            r = _parse_sets_from(vs, k)
            if r is not None:
                out.append(r)
                k = next(i for i, v in enumerate(vs) if v.n == r.end) + 1
                continue
        cn = _clue_number(vs[k])
        if cn and cn[0] == 1 and free:
            r = _parse_from(vs, k)
            if r is not None:
                out.append(r)
                k = next(i for i, v in enumerate(vs) if v.n == r.end) + 1
                continue
        k += 1
    return _add_repeat_rounds(vs, out)


def lvc_rounds_of_parser_slides(slides: List[Dict[str, Any]]) -> List[LvcRound]:
    return find_lvc_rounds(view_of_parser_slide(s) for s in slides if s.get("slide_number") is not None)


def round_key_of_slides(slides: List[Dict[str, Any]]) -> Dict[int, int]:
    """slide number -> the start slide of its LVC round, for slides inside one. An LVC shows every clue picture again
    in its reveal (often 3 times), so media counters that call a file on 3+ slides "deck furniture" must count one
    round as one use, or the clue pictures are thrown away."""
    out: Dict[int, int] = {}
    try:
        for r in lvc_rounds_of_parser_slides(slides):
            for n in r.all_slides:
                out[n] = r.start
    except Exception:            # never let round detection break media handling
        return {}
    return out


_RANGE_RE = re.compile(r"\d+")


def lvc_rounds_by_document(db, document_ids: Optional[Iterable[str]] = None) -> Dict[str, List[LvcRound]]:
    """LVC rounds of stored decks, from the `slides` table (title, text, has_images). Read-only."""
    from sqlalchemy import text as _sql
    q = "SELECT document_id, slide_number, title, extracted_text, has_images FROM slides"
    params: Dict[str, Any] = {}
    if document_ids is not None:
        q += " WHERE document_id = ANY(:d)" if db.get_bind().dialect.name == "postgresql" else \
             " WHERE document_id IN (" + ",".join(f":d{i}" for i, _ in enumerate(document_ids)) + ")"
        ids = list(document_ids)
        params = {"d": ids} if db.get_bind().dialect.name == "postgresql" else {f"d{i}": v for i, v in enumerate(ids)}
    per: Dict[str, List[SlideView]] = {}
    for doc, n, title, text, has_img in db.execute(_sql(q + " ORDER BY document_id, slide_number"), params):
        if n is not None:
            per.setdefault(doc, []).append(view_of_stored_slide(n, title, text, has_img))
    return {doc: rounds for doc, views in per.items() if (rounds := find_lvc_rounds(views))}


def lvc_question_ids(db, document_ids: Optional[Iterable[str]] = None) -> Dict[str, Tuple[int, int]]:
    """question id -> (start, end) of the LVC round its slide range lies in. Replaces the static Wave 12 quarantine
    list (whole decks): a question in another round of an LVC deck is an ordinary question."""
    from sqlalchemy import text as _sql
    rounds = lvc_rounds_by_document(db, document_ids)
    out: Dict[str, Tuple[int, int]] = {}
    if not rounds:
        return out
    for qid, doc, rng in db.execute(_sql("SELECT id, document_id, source_slide_range FROM questions")):
        if doc not in rounds:
            continue
        nums = [int(x) for x in _RANGE_RE.findall(rng or "")]
        if not nums:
            continue
        a, b = nums[0], nums[-1]
        for r in rounds[doc]:
            lo, hi = max(a, r.start - 1), min(b, r.end)    # a header slide just before the round still belongs to it
            inter = max(0, hi - lo + 1)
            if inter and (inter >= 0.6 * (b - a + 1) or inter >= 0.6 * (r.end - r.start + 1)):
                out[qid] = (r.start, r.end)                 # mostly inside the round, or it swallowed most of it
                break
    return out


# Per-clue answer coverage of a stored LVC payload. Same thresholds as the wave 12 coverage report and the frontend
# `lvcClueAnswers` in formatPayloads.ts (keep the two in sync). A round is still a fine question without per-clue
# answers ("what connects these 9 clues?" -> the theme); this only tells the UI and the export to say so up front.
PER_CLUE_TEXT, PER_CLUE_MOSTLY_TEXT, PER_CLUE_PICTURE_ONLY, PER_CLUE_NONE = "TEXT", "MOSTLY_TEXT", "PICTURE_ONLY", "NONE"


def per_clue_answers(payload: Any) -> Optional[str]:
    """TEXT (every clue has a text answer), MOSTLY_TEXT (at least half), PICTURE_ONLY (at least half are only a
    picture), NONE (theme only). None when the payload has no clues."""
    if not isinstance(payload, dict):
        return None
    clues = [c for st in (payload.get("sets") or []) if isinstance(st, dict) for c in (st.get("clues") or [])
             if isinstance(c, dict)]
    if not clues:
        return None
    n = len(clues)
    text = sum(1 for c in clues if str(c.get("answer") or "").strip())
    pic = sum(1 for c in clues if not str(c.get("answer") or "").strip() and c.get("answer_images"))
    if text == n:
        return PER_CLUE_TEXT
    if text >= n / 2:
        return PER_CLUE_MOSTLY_TEXT
    if pic >= n / 2:
        return PER_CLUE_PICTURE_ONLY
    return PER_CLUE_NONE
