"""Read-only scan: is this stored row a question at all?

scan_live_corruption.py asks "is this question malformed". This asks whether the row came from a slide that was never
a question: a cover, divider, rules or section slide, a banner, an agenda, or collateral. slide_roles classifies such
slides while parsing, but nothing checks the stored rows afterwards.

Signals (weight):
  SLIDE_ROLE          2  the row's slide text is a divider, a scoreboard/thank-you line or a "Round N" header
                         (slide_roles' own patterns)
  SLIDE_TYPE          1  the slide is stored as TITLE / RULES / SCOREBOARD (coarse: supporting only)
  META_ANSWER         2  the answer describes the quiz, not a fact ("Structure of the quiz", "Let's begin",
                         "List them down", "Round 2", "Team A", "Rules")
  PIPE_BANNER         2  the question text is a "A | B | C" banner of short segments with no question mark
  PROMO               1  slide_roles' promo / intro pattern
  AGENDA_OR_RULES     1  the question text is an agenda or rules line
  COLLATERAL          2  facilitator, lesson-plan, "What went well" or take-away text; 1 for a URL or "Source:" line
  NO_QUESTION_FORM    1  plain-text row with no question mark and no question word (only next to a weight-2 signal)
Confidence: HIGH at weight >= 4, MEDIUM at 2-3, LOW at 1 (LOW rows are counted, not listed).

Read-only (SET TRANSACTION READ ONLY). Writes an xlsx OUTSIDE the repo; never writes the database.
  PYTHONPATH=. python backend/scripts/scan_non_questions.py --out <outside-the-repo>/live_bank_non_questions.xlsx \
      [--corruption <path>/live_bank_corruption.xlsx] [--include-review]
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_META_ANSWER = re.compile(
    r"^\W*(?:"
    r"(?:the\s+)?(?:structure|format|rules?|flow)\s+of\s+(?:the\s+)?(?:quiz|round|game|session|event)"
    r"|list\s*(?:'?em|them)\s*(?:all\s+)?down|let'?s\s+(?:begin|start|go|play|get\s+started)"
    r"|rules?|instructions?|agenda|how\s+to\s+play"
    r"|next\s+round|end\s+of\s+(?:the\s+)?(?:round|quiz)|thank\s*you|welcome|any\s+guesses|over\s+to\s+you"
    r"|time'?s\s+up|scores?|scoreboard|pounce|bounce|infinite\s+bounce|buzzer\s+round"
    r")\W*$",
    re.I,
)
# Weak meta answers: real answers to "Which team won ...?" look the same, so these count only without a question form.
_META_ANSWER_WEAK = re.compile(r"^\W*(?:(?:round|set|level|stage)\s*\d+\w*|(?:team|group|house)\s+[\w-]+)\W*$", re.I)
_AGENDA = re.compile(
    r"^\W*(?:agenda|rules?(?:\s+of\s+the\s+\w+)?|instructions?|how\s+to\s+play|format(?:\s+of\s+the\s+\w+)?|"
    r"scoring|points?\s+system|structure\s+of)\b|\b(?:\d+\s+rounds?|each\s+team\s+(?:will|gets)|"
    r"[+-]\s?\d+\s+(?:for|points?)\b)", re.I)
_COLLATERAL = re.compile(r"https?://|www\.|\bsource\s*:", re.I)
# Workshop / classroom collateral: text written for a facilitator, not a quiz question.
_COLLATERAL_STRONG = re.compile(
    r"what\s+went\s+well|even\s+better\s+if|take-?aways?\b|facilitator|lesson\s+plan|learning\s+objectives?|"
    r"reflection\s+questions?", re.I)
_QUESTION_WORD = re.compile(
    r"\b(?:what|who|whom|which|where|when|why|how|name|identify|guess|connect|arrange|find|tell|give|spot|"
    r"list|complete|fill|decode|expand|whose)\b", re.I)


def non_question_signals(qt: str, ans: str, fmt: str = "STANDARD_QA", has_media: bool = False,
                         slide_type: Optional[str] = None, slide_text: Optional[str] = None) -> List[Tuple[str, int]]:
    """The non-question signals that fire on one row, with their weights. Pure; no database."""
    from backend.app.services.ingestion import slide_roles as sr
    curly = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})
    qt = (qt or "").strip().translate(curly)
    ans = (ans or "").strip().translate(curly)
    out: List[Tuple[str, int]] = []
    questionish = "?" in qt or bool(_QUESTION_WORD.search(qt)) or bool(re.search(r"_{3,}", qt))
    special = fmt not in ("STANDARD_QA", "BUZZER", "POTPOURRI", "VISUAL_CLUE")
    one = re.sub(r"\s+", " ", (slide_text or "")).strip()
    if one and (sr._DIVIDER_RE.match(one) or sr._DECOR_LINE_RE.match(one) or sr._ROUND_LINE_RE.match(one)):
        # a real special-format prompt is often linked to its round-header slide: then this only supports
        out.append(("SLIDE_ROLE", 1 if (special or questionish) else 2))
    elif (slide_type or "").upper() in ("TITLE", "RULES", "SCOREBOARD"):
        # The stored type is coarse (real Arrange and Connect prompts are often stored as TITLE): support only.
        out.append(("SLIDE_TYPE", 1))
    if ans and (_META_ANSWER.match(ans) or (_META_ANSWER_WEAK.match(ans) and not questionish)):
        out.append(("META_ANSWER", 2))
    parts = [p.strip() for p in re.split(r"\s+\|\s+", qt)] if " | " in qt else []
    if len(parts) >= 3 and "?" not in qt and all(0 < len(p.split()) <= 5 for p in parts):
        out.append(("PIPE_BANNER", 2))
    if sr._PROMO_OR_INTRO_RE.search(f"{qt}\n{ans}"):
        out.append(("PROMO", 1))
    if qt and _AGENDA.search(qt):
        out.append(("AGENDA_OR_RULES", 1))
    if _COLLATERAL_STRONG.search(qt) or _COLLATERAL_STRONG.search(ans):
        out.append(("COLLATERAL", 2))
    elif _COLLATERAL.search(qt) or _COLLATERAL.search(ans):
        out.append(("COLLATERAL", 1))
    if any(w >= 2 for _, w in out) and fmt in ("STANDARD_QA", "BUZZER", "POTPOURRI") and not has_media \
            and not questionish:
        out.append(("NO_QUESTION_FORM", 1))
    return out


def confidence(signals: List[Tuple[str, int]]) -> Optional[str]:
    w = sum(x for _, x in signals)
    return "HIGH" if w >= 4 else "MEDIUM" if w >= 2 else "LOW" if w >= 1 else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--corruption", default=None, help="live_bank_corruption.xlsx, to mark overlapping rows")
    ap.add_argument("--include-review", action="store_true", help="also scan Needs Review rows (not held)")
    args = ap.parse_args()
    os.environ.setdefault("REQUIRE_POSTGRES", "1")
    os.environ.setdefault("STARTUP_MAINTENANCE_MODE", "off")
    out = Path(args.out)
    if REPO_ROOT in out.resolve().parents:
        raise SystemExit("--out must be outside the repo")

    import backend.app.services.ingestion.anomaly_rules  # noqa: F401  (import order)
    from sqlalchemy import text
    from backend.app.database import SessionLocal
    from backend.app.models.document import Document, Slide
    from backend.app.models.question import Question
    from backend.app.services.review_queue import trusted_question_clause

    corr = set()
    if args.corruption:
        from openpyxl import load_workbook
        ws = load_workbook(args.corruption, read_only=True)["Rows"]
        corr = {r[0] for r in ws.iter_rows(min_row=2, values_only=True) if r and r[0]}

    db = SessionLocal()
    if db.get_bind().dialect.name != "postgresql":
        raise SystemExit("refusing to run: not connected to Postgres")
    db.execute(text("SET TRANSACTION READ ONLY"))
    trusted = {r[0] for r in db.query(Question.id).filter(trusted_question_clause())}
    rows: List[List[Any]] = []
    counts: Counter = Counter()
    sig_counts: Counter = Counter()
    scanned = 0
    q = (db.query(Question, Slide.slide_type, Slide.extracted_text, Slide.title, Document.title)
         .outerjoin(Slide, Question.slide_id == Slide.id).outerjoin(Document, Question.document_id == Document.id)
         .filter(Question.format_needs_review.isnot(True)))
    for qq, stype, stext, stitle, deck in q.yield_per(500):
        bucket = "live" if qq.id in trusted else "needs_review"
        if bucket != "live" and not args.include_review:
            continue
        scanned += 1
        has_media = bool(qq.question_images or qq.question_videos or qq.question_audio or qq.image_refs)
        sigs = non_question_signals(qq.question_text, qq.answer, qq.question_format or "STANDARD_QA", has_media,
                                    stype, stext or stitle)
        conf = confidence(sigs)
        if not conf:
            continue
        counts[(bucket, conf)] += 1
        for s, _ in sigs:
            sig_counts[s] += 1
        if conf != "LOW":
            rows.append([qq.id, deck or "", qq.source_slide_range or "", (qq.question_text or "")[:500],
                         (qq.answer or "")[:300], ", ".join(s for s, _ in sigs), conf, bucket,
                         "Y" if qq.id in corr else "N", qq.question_format or ""])
    db.rollback()

    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Rows"
    ws.append(["question_id", "deck", "slide range", "text", "answer", "signals fired", "confidence", "bucket",
               "in live_bank_corruption (Y/N)", "format"])
    for r in sorted(rows, key=lambda r: (r[6] != "HIGH", r[1], r[2])):
        ws.append(r)
    s = wb.create_sheet("Summary")
    s.append(["rows scanned", scanned])
    for (b, c), n in sorted(counts.items()):
        s.append([f"{b} {c}", n])
    s.append([])
    for k, n in sig_counts.most_common():
        s.append([f"signal {k}", n])
    s.append(["listed (HIGH + MEDIUM) overlapping live_bank_corruption", sum(1 for r in rows if r[8] == "Y")])
    wb.save(out)
    print("scanned", scanned, "| " + ", ".join(f"{b} {c}: {n}" for (b, c), n in sorted(counts.items())))
    print("signals", dict(sig_counts.most_common()))
    print("listed", len(rows), "| overlap with live_bank_corruption", sum(1 for r in rows if r[8] == "Y"), "| out", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
