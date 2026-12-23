"""Tests for Wave 3: written-round splitting, safe slide_id, multi-part answers, normalizer, PDF OCR/KrutiDev, collateral gate."""
from types import SimpleNamespace

from backend.app.services.ingestion.pdf_parser import PDFParser, is_garbled_or_krutidev
from backend.app.services.ingestion.question_extractor import QuestionExtractor
from backend.app.services.ingestion.question_normalizer import normalize_question_text
from backend.app.services.ingestion.slide_roles import (
    ANSWER_MARKER,
    CONTENT,
    analyze_deck,
    parse_numbered_summary_answers,
)
from backend.app.services.sharepoint.importer import Selection, classify, is_collateral_filename, _wanted


def test_written_round_splits_instead_of_truncating_and_pairs_summary_answers():
    slides = [
        {"slide_number": 1, "extracted_text": "1. Who founded Tata Group?", "shapes": []},
        {"slide_number": 2, "extracted_text": "2. Which river flows through Paris?", "shapes": []},
        {"slide_number": 3, "extracted_text": "3. Capital of Japan?", "shapes": []},
        {"slide_number": 4, "extracted_text": "4. Who invented the World Wide Web?", "shapes": []},
        {"slide_number": 5, "extracted_text": "5. Largest planet in our solar system?", "shapes": []},
        {"slide_number": 6, "extracted_text": "ANSWERS", "shapes": []},
        {
            "slide_number": 7,
            "extracted_text": "1. Jamsetji Tata\n2. Seine\n3. Tokyo\n4. Tim Berners-Lee\n5. Jupiter",
            "shapes": [],
        },
    ]
    analysis = analyze_deck(slides)
    assert len(analysis.units) == 5
    assert [u.summary_answer for u in analysis.units] == [
        "Jamsetji Tata", "Seine", "Tokyo", "Tim Berners-Lee", "Jupiter"
    ]
    assert all(not u.needs_review for u in analysis.units)


def test_safe_slide_id_rejects_title_and_scoreboard():
    assert QuestionExtractor._safe_slide_id({"id": "s1", "slide_type": "TITLE"}) is None
    assert QuestionExtractor._safe_slide_id({"id": "s2", "slide_type": "SCOREBOARD"}) is None
    assert QuestionExtractor._safe_slide_id({"id": "s3", "slide_type": "QUESTION"}) == "s3"


def test_multipart_abc_answers_preserved():
    qe = QuestionExtractor()
    ans, exp = qe._parse_answer_and_explanation("(a) Apple\n(b) Banana\n(c) Cherry\nExplanation: Fruits")
    assert "(a) Apple" in ans and "(b) Banana" in ans and "(c) Cherry" in ans
    assert "Fruits" in exp


def test_normalizer_strips_inline_leaks_and_normalizes_blanks():
    cleaned = normalize_question_text("Who founded _______ in 1968? (+20/-15) [Slide 12]")
    assert cleaned == "Who founded _____ in 1968?"


def test_krutidev_garbled_detection():
    assert is_garbled_or_krutidev("izkIr djus ds fy, vkius D;k fd;k ~`^|{}") is True
    assert is_garbled_or_krutidev("Which Indian company launched the Nano in 2008?") is False


def test_sharepoint_collateral_gate_keeps_workshops_and_supports_override():
    assert is_collateral_filename("GSSE 2026-27 - PTM.pptx") is not None
    assert is_collateral_filename("Online Teacher Training - Copy.pptx") is not None
    assert is_collateral_filename("Bethany High Road Safety Workshop 2024.pptx") is None

    c = {"id": "1", "name": "GSSE 2026-27 - PTM.pptx", "status": "COLLATERAL"}
    sel_default = Selection(drive_id="d1", items=[{"id": "1", "kind": "file"}])
    sel_override = Selection(drive_id="d1", items=[{"id": "1", "kind": "file"}], allow_collateral=True)
    assert _wanted(c, sel_default) is False
    assert _wanted(c, sel_override) is True
