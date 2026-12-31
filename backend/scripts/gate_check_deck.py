#!/usr/bin/env python3
"""Local read-only deck verdict inspector for the Phase 4 deck gate.

Usage:
  python backend/scripts/gate_check_deck.py <path-to.pptx>
  python backend/scripts/gate_check_deck.py --dir <folder-of-decks>

Zero database writes, zero R2 uploads, zero Gemini calls, and never prints slide text.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Dict, List

# Guard before any backend import: no startup maintenance, no Postgres requirement, no R2 writes.
os.environ["STARTUP_MAINTENANCE_MODE"] = "off"
os.environ["REQUIRE_POSTGRES"] = "0"
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
for _r2_var in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET_NAME", "R2_PUBLIC_BASE_URL"):
    os.environ[_r2_var] = ""

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.app.services.ingestion.deck_gate import (  # noqa: E402
    NO_YIELD_MIN_SLIDES,
    NOT_A_QUIZ_THRESHOLD,
    YIELD_GAP_HIGH_RATIO,
    YIELD_GAP_LOW_RATIO,
    evaluate_deck_gate,
)
from backend.app.services.ingestion.pptx_parser import PPTXParser  # noqa: E402
from backend.app.services.ingestion.question_extractor import QuestionExtractor  # noqa: E402
from backend.app.services.ingestion.slide_classifier import SlideClassifier  # noqa: E402


def _format_rule_line(code: str, m: Dict[str, object], deck_check: dict | None) -> str:
    q_slides = int(m.get("question_slides") or 0)
    a_slides = int(m.get("answer_slides") or 0)
    r_slides = int(m.get("round_header_slides") or 0)
    total = int(m.get("slide_count") or 0)
    extracted = int(m.get("extracted_count") or 0)

    if code == "YIELD_GAP":
        ratio = float(m.get("yield_ratio") or 0.0)
        return (
            f"YIELD_GAP: {extracted} questions from {q_slides} question slides "
            f"({ratio:.2f}, range {YIELD_GAP_LOW_RATIO:.1f}-{YIELD_GAP_HIGH_RATIO:.1f})"
        )
    if code == "NOT_A_QUIZ":
        score = float(m.get("quiz_score") or 0.0)
        return (
            f"NOT_A_QUIZ: quiz_score {score:.2f} (threshold {NOT_A_QUIZ_THRESHOLD:.2f}; "
            f"{q_slides} QUESTION, {a_slides} ANSWER, {r_slides} round headers)"
        )
    if code == "NO_YIELD":
        return f"NO_YIELD: 0 questions extracted from {total} slides (floor {NO_YIELD_MIN_SLIDES})"
    if code == "SECRET_IN_DECK":
        return "SECRET_IN_DECK: credential pattern detected (slide text redacted)"
    if code == "BULK_FAULT":
        dc = deck_check or {}
        unpaired = len(dc.get("answer_slides_without_question") or [])
        no_ans = int(dc.get("questions_without_answer") or 0)
        qs = int(dc.get("questions") or extracted)
        return f"BULK_FAULT: {unpaired} unpaired answer markers, {no_ans} of {qs} questions without answer"
    return code


def check_one_deck(path: Path) -> int:
    slides = PPTXParser(str(path), document_id="local-verdict-check", write_to_disk=False).parse()
    types = SlideClassifier().classify_deck(slides)
    for slide, stype in zip(slides, types):
        slide["slide_type"] = stype

    extractor = QuestionExtractor()
    questions = extractor.extract_from_slides(slides, doc_title=path.stem, doc_year=None)
    ev = evaluate_deck_gate(
        filename=path.name,
        slides=slides,
        extracted_questions=questions,
        deck_check=extractor.deck_check,
        analysis=getattr(extractor, "_last_analysis", None),
    )

    m = ev.metrics
    print(path.name, flush=True)
    print(
        f"  {m['slide_count']} slides, {m['question_slides']} QUESTION slides, "
        f"{m['extracted_count']} extracted questions",
        flush=True,
    )
    verdict = "would hold" if ev.triggered else "would admit"
    print(f"  VERDICT: {verdict}", flush=True)
    for code in m["triggered_codes"]:
        print(f"  {_format_rule_line(code, m, extractor.deck_check)}", flush=True)
    if not ev.triggered:
        score = float(m.get("quiz_score") or 0.0)
        ratio = m.get("yield_ratio")
        ratio_str = f"{ratio:.2f}" if isinstance(ratio, float) else "n/a"
        print(f"  checks clear: quiz_score {score:.2f}, yield_ratio {ratio_str}", flush=True)
    return 1 if ev.triggered else 0


def _collect_targets(paths: List[str], directory: str | None) -> List[Path]:
    targets: List[Path] = []
    for raw in paths:
        p = Path(raw)
        if not p.is_file():
            raise FileNotFoundError(f"Deck file not found: {raw}")
        targets.append(p)
    if directory:
        root = Path(directory)
        if not root.is_dir():
            raise NotADirectoryError(f"Directory not found: {directory}")
        targets.extend(
            sorted(p for p in root.iterdir() if p.is_file() and p.suffix.lower() in {".pptx", ".ppt"})
        )
    return targets


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only local Phase 4 deck gate check.")
    parser.add_argument("decks", nargs="*", help="Path(s) to .pptx deck file(s)")
    parser.add_argument("--dir", dest="directory", help="Folder of .pptx decks to check")
    args = parser.parse_args(argv)

    if not args.decks and not args.directory:
        parser.error("Provide a deck path or --dir <folder>")

    targets = _collect_targets(args.decks, args.directory)
    if not targets:
        print("No .pptx/.ppt decks found.")
        return 0

    for idx, deck in enumerate(targets):
        if idx:
            print()
        check_one_deck(deck)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
