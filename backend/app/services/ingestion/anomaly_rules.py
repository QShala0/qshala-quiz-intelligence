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
PAYLOAD_FORMATS = {"THREE_CLUE", "CONNECT", "CONNECT_4", "LIST_IT", "ARRANGE_ORDER", "IMAGE_REVEAL", "LVC"}
IMAGE_FORMATS = {"IMAGE_REVEAL", "CONNECT", "CONNECT_4"}
# Formats where the answer legitimately is an unsorted/sorted item prompt inside the text.
_ANSWER_ECHO_SKIP = {"ARRANGE_ORDER"}
GENERIC_TOPICS = {"general knowledge", "uncategorised", "uncategorized", "general trivia"}

_PLACEHOLDER_CLUE = "additional context clue"
_ANSWER_PLACEHOLDER = re.compile(
    r"^(?:slide|item|image|picture)\s*\d+$|^select\s+matching\s+items\s+from\b|answer\s+key\s+not\s+in\s+slide\s+notes",
    re.IGNORECASE,
)
_BARE_SMALL_NUMBER = re.compile(r"^\d{1,2}$")
_ANSWER_LABEL = re.compile(r"(?im)(?:^|\s)(?:answer|ans)\s*[:\-]\s*\S")
# Inline option lists like "A. ... B. ..." or "(A) ... (B) ..." mean choices belong inside the stem.
_OPTION_LIST_IN_TEXT = re.compile(r"(?:^|\s)\(?A[.)]\s.*?(?:^|\s)\(?B[.)]\s", re.DOTALL)
# Disguised Arrange-Order stems (e.g. "from earliest to latest") stored with a single-item answer inside qt.
_DISGUISED_ARRANGE = re.compile(
    r"\((?:from\s+)?(?:earliest|oldest|newest|latest|lowest|highest|smallest|largest|youngest|most\s+liquid|chronological)[^)]{0,45}\)",
    re.IGNORECASE,
)
# Workshop, facilitator, onboarding, sales, or credentials slides (not quiz questions).
_COLLATERAL_TEXT = re.compile(
    r"facilitator\s*do\s*:|behavior\s+narration|behaviour\s+narration|activity\s+time\s*!|qshala[\-\s]*online\s+sales"
    r"|gradeazy\s+credentials|mail\s+credentials|are\s+you\s+ready\s+with\s+qshala\s+notebook"
    r"|quizzing[\-\s]+oriented\s+ideation|developmental\s+workshop|presented\s+by\s+qshala"
    r"|what\s+is\s+this\s+activity\s*\?|content\s+source\s*:\s*https?://"
    r"|^(?:here['\u2019]?s\s+what\s+you\s+have\s+to\s+do|let\s+me\s+introduce\s+you\s+to|how\s+to\s+understand)(?:\.{3}|\u2026)",
    re.IGNORECASE,
)
_COLLATERAL_ANS = re.compile(
    r"^(?:session\s+\d+\s*:|https?://\S+|what\s+can\s+be\s+done\s*\?|let['\u2019]?s\s+get\s+quizzing\s*!)$",
    re.IGNORECASE,
)
# Broken/garbled PDF textbook, syllabus, TOC, or spaced-letter slides.
_PDF_NON_QUESTION = re.compile(
    r"\(cid:\d+\)|regula\d+ons|\b(?:R\s+E\s+C\s+A\s+P|C\s+O\s+N\s+T\s+E\s+N\s+T\s+S)\b|\bUnit\s+Code\s*:\s*\d+"
    r"|^THE\s+CONSTITUTION\s+OF\s+INDIA\s+PREAMBLE\b|\bSummary\s+of\s+program\b.{0,80}\bbuild\s+awareness\b"
    r"|\bUIZZING\s+TO\s+FOSTER\s+CRITICAL\s+THINKING\b|\bWhat\s+are\s+the\s+different\s+programming\s+languages\?\s+Python,\s+JavaScript"
    r"|\bListening\s+or\s+getting\s+something\s+from\s+the\s+user\s+is\s+called\b",
    re.IGNORECASE,
)
_PDF_NON_QUESTION_ANS = re.compile(r"^(?:CONTENTS|c\)\s*Session\s+\d+:|03\s+TKinter\s+for|Basics\s+of\s+Python!?|In\s+Python,?)$", re.IGNORECASE)
_VISUAL_CUE_MISSING_REF = re.compile(
    r"\b(?:pictured\s+here|shown\s+(?:here|below|above)|identify\s+(?:this|the)\s+(?:logo|picture|image|photo|poster)"
    r"|this\s+(?:image|picture|photo|logo|poster)|look\s+at\s+(?:this|the)\s+(?:image|picture|photo)|these\s+three\s+reasons)\b",
    re.IGNORECASE,
)
# The question points at a clip or an advert that must be played or shown, so it cannot be asked without that media.
_VIDEO_CUE = re.compile(
    r"\b(?:watch|this|following|the\s+following)\s+(?:the\s+)?(?:video|clip|footage)\b|\bvideo\s+clue\b|\bin\s+the\s+video\b",
    re.IGNORECASE,
)
_AD_CUE = re.compile(r"\b(?:this|following|the\s+following)\s+(?:tv\s+)?(?:ad|advert|advertisement|commercial)\b", re.IGNORECASE)
_ANSWER_QUESTION_BAD = re.compile(r"^(?:what|which|who|where|when|why|how|are|can|did|does|is)\b", re.IGNORECASE)
_DEICTIC_SLIDE_REF = re.compile(r"\b(?:next|previous|following)\s+slide\b", re.IGNORECASE)
_PIPE_TABLE_LIST = re.compile(r"\s\|\s")
_OCR_NO_TEXT = re.compile(
    r"^\W*(?:there\s+is\s+no\s+(?:meaningful\s+|visible\s+|readable\s+)?text|"
    r"no\s+(?:meaningful\s+|visible\s+|readable\s+)?text(?:\s+or\s+captions?)?(?:\s+is|\s+are)?\s+visible|"
    r"none\b[^\n]{0,30}(?:no\s+text|not\s+visible))",
    re.IGNORECASE,
)
_OCR_LABEL = re.compile(
    r"(?:^|\n)\s*(?:#{1,3}\s*)?(?:\*{1,2})?\s*(?:1\.\s*)?(?:\*{1,2})?"
    r"(?:Text(?:\s*Transcription)?|Transcribed\s*Text|Transcribe\s*Text|Transcription|OCR(?:\s*Text)?|Visible\s*Text)"
    r"\s*(?:\(OCR\))?\s*(?:\*{1,2})?\s*(?::\s*|\n\s*)",
    re.IGNORECASE,
)
_OCR_SPLIT_DESC = re.compile(
    r"(?:\n\s*(?:#{1,3}\s*)?(?:\*{1,2})?\s*(?:2\.\s*(?:\*{1,2})?\s*(?:Visual|Image|Key\s+Visual|Description)|"
    r"Visual\s*(?:Content|Description|Clues?)\s*(?:&\s*Quiz\s*Clues?)?|Description)\b|"
    r"(?:^|\n|\.\s+)(?:The|This)\s+(?:\w+\s+){0,2}(?:image|photo|photograph|picture|aerial|map|chart|diagram|coin|banknote|poster|banner|logo|screenshot|slide)\s+(?:is|shows|features|depicts|presents|displays|captures)\b|"
    r"(?:^|\n|\.\s+)An?\s+(?:outdoor|aerial|black|close-up|photograph|photo|illustration|poster|banner|logo|screenshot|portrait)\b)",
    re.IGNORECASE,
)
_OCR_STOPWORDS = {"this", "that", "with", "from", "the", "india", "indian", "and", "for", "into", "over", "under"}
# The answer is only a pointer to a picture or clip: nobody can read it out.
_ANSWER_SEE_MEDIA = re.compile(r"^(?:see|refer to)\s+(?:the\s+)?(?:image|picture|video|audio|clip)s?\s*[.!]?$", re.IGNORECASE)
# A divider, heading or credit line taken as the answer.
_ANSWER_FURNITURE = re.compile(
    r"^(?:answers?(?:\s+follows)?|follows|theme\s+answer|clues?|set\s*[–—-]?\s*(?:\d+|[IVX]+)|thank\s*you|get\s+ready"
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
# 7 is strict: intro or activity slides in front of one question also count (see the logbook, 2027-01-02).
MERGED_SPAN = 7
# An LVC round spans many slides by design (sets of clue slides, the theme and the reveal), like these.
_LONG_FORMATS = {"THREE_CLUE", "IMAGE_REVEAL", "LIST_IT", "ARRANGE_ORDER", "LVC"}
_CONNECT_MAX_CHARS = 600

# Prompts that quiz masters really do reuse, so the same words twice in one deck mean nothing.
_STOCK_PROMPT = re.compile(r"overall theme|what (?:is the )?(?:common )?(?:thread|concept|link|connect)|identify what is shown",
                           re.IGNORECASE)
_REPEAT_MIN_WORDS = 8
SHORT_ANSWER_WORDS = 8       # "La la la..." is how a deck writes a song title; text cut by a length limit is longer
_ABOUT_MEDIA = re.compile(r"\b(?:video|clip|song|tune|audio|voice|picture|image|photo|logo|shown)\b", re.IGNORECASE)
_MEDIA_COLUMNS = ("question_videos", "question_audio", "question_images")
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
    "THREE_CLUE_PLACEHOLDER": "A clue is filler text, not the real clue.",
    "IMAGE_FORMAT_NO_IMAGES": "A picture format with no pictures.",
    "TOPIC_IS_FORMAT_LABEL": "The topic is the name of a round or format.",
    "ANSWER_ECHO_IN_CONNECT": "The Connect question text or clue labels contain the answer.",
    "ANSWER_EQUALS_SLICE_OF_QT": "The answer is copied verbatim from the question text.",
    "ANSWER_IS_QUESTION": "The stored answer looks like another question rather than an answer.",
    "COLLATERAL_SLIDE": "Workshop, facilitator, sales, or credentials slide instead of a quiz question.",
    "PDF_GARBLED_OR_NON_QUESTION": "Garbled PDF or textbook/syllabus slide rather than a quiz question.",
    "EXTRACTION_NEEDS_REVIEW": "Format extraction flagged this question for human review.",
    "FORMAT_PAYLOAD_MISMATCH": "Stored question format and format payload type disagree.",
    "ARRANGE_ORDER_INCOMPLETE": "Arrange the Order question is missing its items or correct sequence.",
    "THREE_CLUE_INCOMPLETE": "3 Clue question has fewer than 2 clues.",
    "IMAGE_REVEAL_NO_STEPS": "Image Reveal question has no reveal steps.",
    "MCQ_ANSWER_MISMATCH": "Multiple-choice answer does not match any of the listed options.",
    "TRUNCATED_TEXT": "Question text or answer appears cut off mid-sentence.",
    "TRUNCATED_MID_PHRASE": "The answer or an option ends mid-phrase (on 'the', 'of', a comma or an open bracket).",
    "THREE_CLUE_TOO_MANY": "3 Clue question has more than 3 clues, so several questions may be merged.",
    "VISUAL_ANSWER_IN_IMAGE": "The answer text appears in the question picture (information only: a picture may show the answer).",
    "MEDIA_CUE_NO_MEDIA": "The question refers to a video or advert that is not attached.",
    # Hold codes written by repair scripts, not by detect_anomalies(). They are kept in anomalies_json while the row
    # is held, so a later pass can tell a deliberate hold from a stale one.
    "UNMAPPED_DOC_RECOVERED": "Recovered from a deck whose slides were not mapped; needs a person to check it.",
    "UNSUPPORTED_MEDIA_EXTENSION": "A picture or clip is in a format browsers cannot show (for example .wmf, .tiff, .wmv).",
    "EMPTY_MEDIA_AFTER_LOGO_STRIP": "Every picture was a logo and was removed, so the visual question has no picture.",
    "STUB_QUESTION_TEXT": "The question text is only a number or slide label; the real question is in the picture.",
    "SUSPECT_PAIRING": "The answer may belong to a different question (it reads like a question, or other questions sit between).",
    "NO_ANSWER_SLIDE": "No answer slide was linked, so the answer could not be checked.",
}

# Codes that only a repair script sets. canonicalize_question_orm() keeps them while the row stays held.
SCRIPT_HOLD_CODES = frozenset({
    "UNMAPPED_DOC_RECOVERED", "UNSUPPORTED_MEDIA_EXTENSION", "EMPTY_MEDIA_AFTER_LOGO_STRIP",
    "STUB_QUESTION_TEXT", "SUSPECT_PAIRING", "NO_ANSWER_SLIDE",
})


# Wave 12 Gate 6: text that stops mid-phrase. Lower-case function words only, so titles ("Gone with the Wind") and
# letters ("Vitamin A") are not caught; a trailing comma, colon, dash or ampersand; or an unclosed bracket. A trailing
# slash or semicolon usually ends a complete list of accepted answers ("Spiderman /"), so it does not count.
_MID_PHRASE_END = re.compile(
    r"(?:\s(?:the|a|an|of|and|or|to|in|with|for|by|from|at|on|as|that|which|whose|is|was|are|were|its|their|his|her)"
    r"|[,:&\u2013\u2014]|\s-)\s*$")


def ends_mid_phrase(s: str) -> bool:
    """True when ``s`` (an answer or option) looks cut off: at least two words and a dangling end. Ellipses are
    TRUNCATED_TEXT's job and are not counted here."""
    t = (s or "").strip()
    if len(t.split()) < 2 or t.endswith(("...", "\u2026")):
        return False
    if t.count("(") > t.count(")") or t.count("[") > t.count("]"):
        return True
    return bool(_MID_PHRASE_END.search(t))


def _title_with_dots(ans: str) -> bool:
    """A short answer the deck itself ends in dots ("La la la..."), as opposed to one that was cut off ("It was the...")."""
    return len(ans.split()) <= SHORT_ANSWER_WORDS and not ends_mid_phrase(ans.rstrip(".\u2026 "))


def extract_ocr_text(visual_clues: Optional[str]) -> str:
    """Extract only the visible OCR text portion of visual_clues, excluding Gemini's visual description."""
    if not isinstance(visual_clues, str) or not visual_clues.strip() or _OCR_NO_TEXT.match(visual_clues):
        return ""
    s = visual_clues.strip()
    m_lbl = _OCR_LABEL.search(s)
    if m_lbl:
        s = s[m_lbl.end():]
    m_end = _OCR_SPLIT_DESC.search(s)
    if m_end:
        s = s[:m_end.start()]
    s = s.strip()
    if not s or _OCR_NO_TEXT.match(s):
        return ""
    lines = [
        ln.strip()
        for ln in s.splitlines()
        if ln.strip() and not re.match(r"^(?:Here is|Based on the image|Each element)", ln.strip(), re.IGNORECASE)
    ]
    return "\n".join(lines).strip()


def _norm_words(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (value or "").lower())).strip()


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
    opts = _get(row, "options")
    has_media = bool(
        q_imgs or _get(row, "question_audio") or _get(row, "question_videos")
        or _payload_images(payload)
    )
    is_reviewed = isinstance(payload, dict) and isinstance(payload.get("extraction"), dict) and payload["extraction"].get("reviewed") is True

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
        elif (
            qt
            and fmt not in ("MCQ", "LIST_IT", "ARRANGE_ORDER")
            and not _OPTION_LIST_IN_TEXT.search(qt)
            and len(ans) >= 20
            and re.sub(r"\s+", " ", ans.lower()) in re.sub(r"\s+", " ", qt.lower())
        ):
            add("ANSWER_EQUALS_SLICE_OF_QT", HIGH, ans[:40])
        if (
            ans.endswith("?")
            and len(ans.split()) >= 7
            and _ANSWER_QUESTION_BAD.match(ans)
            and not _OPTION_LIST_IN_TEXT.search(qt)
        ):
            add("ANSWER_IS_QUESTION", HIGH, ans[:40])
        has_inline_mcq = bool(qt and _OPTION_LIST_IN_TEXT.search(qt))
        has_list_opts = isinstance(opts, list) and len(opts) >= 2
        if (
            fmt not in _ANSWER_ECHO_SKIP
            and fmt != "MCQ"
            and not has_inline_mcq
            and not (fmt == "STANDARD_QA" and has_list_opts)
            and len(ans) >= 6
            and qt
            and "__" not in qt
        ):
            if re.search(r"(?<!\w)" + re.escape(ans.lower()) + r"(?!\w)", qt.lower()):
                add("ANSWER_IN_QUESTION", MEDIUM, ans[:40])
        if fmt in ("CONNECT", "CONNECT_4") and len(ans) >= 4:
            payload_bits = []
            if isinstance(payload, dict):
                if isinstance(payload.get("text_hint"), str):
                    payload_bits.append(payload["text_hint"])
                for lbl in payload.get("item_labels") or []:
                    if isinstance(lbl, str):
                        payload_bits.append(lbl)
            connect_blob = "\n".join([qt] + payload_bits)
            if connect_blob and re.search(r"(?<!\w)" + re.escape(ans.lower()) + r"(?!\w)", connect_blob.lower()):
                add("ANSWER_ECHO_IN_CONNECT", HIGH, ans[:40])
        if normalize_answer(ans, fmt, opts, qt) != ans:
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
        if _DEICTIC_SLIDE_REF.search(qt):
            add("DEICTIC_SLIDE_REF", MEDIUM, qt[:40])

    if (qt.endswith(("...", "\u2026")) and not qt.endswith(('..."', '...\u201d', '\u2026"', '\u2026\u201d'))) or (
        ans.endswith(("...", "\u2026")) and not _title_with_dots(ans) and not ans.endswith(('..."', '...\u201d', '\u2026"', '\u2026\u201d'))
    ):
        add("TRUNCATED_TEXT", HIGH, (qt or ans)[-40:])
    elif ends_mid_phrase(ans):
        add("TRUNCATED_MID_PHRASE", MEDIUM, f"answer: {ans[-40:]}")
    elif isinstance(opts, list):
        cut = next((i for i, o in enumerate(opts) if isinstance(o, str) and ends_mid_phrase(o)), None)
        if cut is not None:
            add("TRUNCATED_MID_PHRASE", MEDIUM, f"option {cut + 1}: {str(opts[cut])[-40:]}")

    if _PROMO.search(f"{qt}\n{ans}") or _CONTACT.search(qt):
        add("PROMO_SLIDE", HIGH)
    if _COLLATERAL_TEXT.search(qt) or _COLLATERAL_TEXT.search(ans) or _COLLATERAL_ANS.match(ans):
        add("COLLATERAL_SLIDE", HIGH, (qt or ans)[:40])
    if _PDF_NON_QUESTION.search(qt) or _PDF_NON_QUESTION.search(ans) or _PDF_NON_QUESTION_ANS.match(ans):
        add("PDF_GARBLED_OR_NON_QUESTION", HIGH, qt[:40])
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
        add("NONCANONICAL_FORMAT", HIGH, fmt)          # wave 12: HIGH, 0 rows newly held
    if isinstance(payload, dict):
        p_type = payload.get("type")
        if isinstance(p_type, str) and p_type.strip():
            canon_fmt = FORMAT_ALIASES.get(fmt, fmt)
            canon_pt = FORMAT_ALIASES.get(p_type.strip(), p_type.strip())
            if canon_pt != canon_fmt:
                add("FORMAT_PAYLOAD_MISMATCH", HIGH, f"{fmt}!={p_type}")
        ex = payload.get("extraction")
        if isinstance(ex, dict) and ex.get("needs_review") is True and ex.get("reviewed") is not True:
            add("EXTRACTION_NEEDS_REVIEW", HIGH, ", ".join(str(r) for r in (ex.get("reasons") or [])[:2])[:60])
    if fmt in PAYLOAD_FORMATS and not (isinstance(payload, dict) and isinstance(payload.get("extraction"), dict)):
        add("PAYLOAD_NO_EXTRACTION", HIGH, fmt)
    if fmt == "ARRANGE_ORDER" and not is_reviewed:
        items_ok = isinstance(payload, dict) and isinstance(payload.get("items"), list) and len(payload.get("items") or []) >= 2
        order_ok = isinstance(payload, dict) and bool(payload.get("correct_order")) and payload.get("order_source") != "none"
        if "not recorded" in ans.lower() or not items_ok or not order_ok:
            add("ARRANGE_ORDER_INCOMPLETE", HIGH, ans[:40])
    elif fmt in ("STANDARD_QA", "VISUAL_CLUE") and not is_reviewed and _DISGUISED_ARRANGE.search(qt):
        if ans and "\u2192" not in ans and "->" not in ans and len(ans) >= 3 and ans.lower() in qt.lower():
            add("ARRANGE_ORDER_INCOMPLETE", HIGH, f"disguised arrange: {ans[:30]}")
    if fmt == "THREE_CLUE" and isinstance(payload, dict):
        clues = payload.get("clues")
        if isinstance(clues, list):
            if any(isinstance(c, dict) and _PLACEHOLDER_CLUE in _text(c.get("text")).lower() for c in clues):
                add("THREE_CLUE_PLACEHOLDER", HIGH)
            if len(clues) < 2 and not is_reviewed:
                add("THREE_CLUE_INCOMPLETE", HIGH, f"{len(clues)} clues")
            elif len(clues) > 3 and not is_reviewed:
                add("THREE_CLUE_TOO_MANY", MEDIUM, f"{len(clues)} clues")
    if fmt == "IMAGE_REVEAL" and not is_reviewed:
        steps = payload.get("reveal_steps") if isinstance(payload, dict) else None
        if not isinstance(steps, list) or len(steps) == 0:
            add("IMAGE_REVEAL_NO_STEPS", HIGH)
    if fmt == "LIST_IT" and isinstance(opts, list) and any(isinstance(o, str) and _PIPE_TABLE_LIST.search(o) for o in opts):
        add("COLLATERAL_SLIDE", HIGH, "unparsed pipe table options")
    if fmt != "MCQ" and isinstance(opts, list) and not opts:
        add("OPTIONS_EMPTY_NON_MCQ", LOW)
    if fmt == "MCQ" and not opts:
        add("MCQ_NO_OPTIONS", HIGH)          # wave 12: HIGH, 0 rows newly held
    elif fmt == "MCQ" and isinstance(opts, list) and len(opts) >= 2 and ans and not is_reviewed:
        ans_norm = re.sub(r"^\(?[A-D][.)]\s*", "", ans, flags=re.IGNORECASE)
        ans_norm = re.sub(r"\W+", "", ans_norm.lower())
        opt_norms = [
            re.sub(r"\W+", "", re.sub(r"^\(?[A-D][.)]\s*", "", str(o), flags=re.IGNORECASE).lower())
            for o in opts
        ]
        if ans_norm and not any(ans_norm in ot or ot in ans_norm for ot in opt_norms if ot):
            add("MCQ_ANSWER_MISMATCH", HIGH, ans[:40])

    # ---- media ----
    if (fmt in IMAGE_FORMATS or (fmt == "VISUAL_CLUE" and _VISUAL_CUE_MISSING_REF.search(qt))) and not has_media:
        add("IMAGE_FORMAT_NO_IMAGES", HIGH, fmt)
    has_video = bool(_urls(_get(row, "question_videos")) or _urls(_get(row, "video_refs")))
    has_audio = bool(_urls(_get(row, "question_audio")) or _urls(_get(row, "audio_refs")))
    video_hit = _VIDEO_CUE.search(qt) if qt else None
    if fmt == "VIDEO_CLUE" and not has_video:
        add("MEDIA_CUE_NO_MEDIA", HIGH, "VIDEO_CLUE")
    elif video_hit and not has_video and not ("clip" in video_hit.group(0).lower() and has_audio):
        add("MEDIA_CUE_NO_MEDIA", HIGH, video_hit.group(0)[:40])
    elif qt and _AD_CUE.search(qt) and not (q_imgs or has_video or has_audio or _payload_images(payload)):
        add("MEDIA_CUE_NO_MEDIA", HIGH, _AD_CUE.search(qt).group(0)[:40])
    overlap = set(q_imgs) & set(a_imgs)
    if overlap:
        add("PICTURE_OVERLAP", MEDIUM, f"{len(overlap)} shared")

    visual_clues = _text(_get(row, "visual_clues"))
    if q_imgs and visual_clues and ans and not is_reviewed:
        ocr_text = extract_ocr_text(visual_clues)
        if ocr_text:
            ocr_n = _norm_words(ocr_text)
            qt_n = _norm_words(qt)
            ans_alts = [alt.strip() for alt in re.split(r"[/|;]+", ans) if alt.strip()]
            if ans not in ans_alts:
                ans_alts.insert(0, ans)
            exact_hit = None
            for alt in ans_alts:
                alt_n = _norm_words(alt)
                if (
                    len(alt_n) >= 4
                    and any(ch.isalpha() for ch in alt_n)
                    and alt_n not in qt_n
                    and re.search(r"(?<!\w)" + re.escape(alt_n) + r"(?!\w)", ocr_n)
                ):
                    exact_hit = alt[:40]
                    break
            if exact_hit:
                # LOW, never a hold: a picture may show the answer or the company (owner rule, 31 Dec 2026).
                add("VISUAL_ANSWER_IN_IMAGE", LOW, exact_hit)
            else:
                ans_n = _norm_words(ans)
                toks = [t for t in ans_n.split() if len(t) >= 4 and t not in _OCR_STOPWORDS]
                if len(toks) >= 2:
                    matched = [t for t in toks if t not in qt_n and re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", ocr_n)]
                    if len(matched) >= 2 and len(matched) >= len(toks) * 0.6:
                        add("VISUAL_ANSWER_PARTIAL_OCR", MEDIUM, ", ".join(matched[:4]))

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


def _own_media(rows: List[Any], idx: List[int]) -> bool:
    """Every one of these questions has a picture or clip, and no two share one."""
    seen: set = set()
    for i in idx:
        urls = {u for c in _MEDIA_COLUMNS for u in _urls(_get(rows[i], c))}
        if not urls or urls & seen:
            return False
        seen |= urls
    return True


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
        elif len(good) == len(idx) == len(answers) and _own_media(rows, idx) \
                and _ABOUT_MEDIA.search(_text(_get(rows[idx[0]], "question_text"))):
            continue                       # one wording for several clips ("Which concept does this video explain?")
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
