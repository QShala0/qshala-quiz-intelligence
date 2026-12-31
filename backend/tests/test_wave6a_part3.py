"""Regression tests for Wave 6A Part 3 (non-visual trusted cleanup, format reconciliation, and echo guards)."""
from unittest.mock import MagicMock

from backend.app.schemas.question import QuestionResponse
from backend.app.services.ingestion.anomaly_rules import HIGH, anomaly_codes, detect_anomalies
from backend.app.services.ingestion.canonical_gate import canonicalize_question_record
from backend.app.services.ingestion.format_extractors import Ctx, extract_connect
from backend.app.services.ingestion.question_normalizer import normalize_answer
from backend.app.services.ingestion.slide_roles import DeckAnalysis, RoundInfo, Unit
from backend.app.services.prompt_quiz.format_mix import normalize_mix, parse_format_mix


def _row(**kw):
    base = {
        "question_format": "STANDARD_QA",
        "question_text": "Which river flows through Cairo?",
        "answer": "Nile",
        "options": None,
        "format_payload": None,
        "question_images": [],
        "answer_images": [],
        "topic": "Geography",
        "subtopic": "Rivers",
    }
    base.update(kw)
    return base


def test_canonical_gate_reconciles_format_and_payload_type():
    q_vis = _row(
        question_format="STANDARD_QA",
        question_images=["https://cdn.example/img1.png"],
        format_payload={"type": "VISUAL_CLUE"},
    )
    canonicalize_question_record(q_vis, topic="Geography", has_embedding=True)
    assert q_vis["question_format"] == "VISUAL_CLUE"
    assert q_vis["format_payload"]["type"] == "VISUAL_CLUE"

    q_ans_only = _row(
        question_format="STANDARD_QA",
        question_images=[],
        answer_images=["https://cdn.example/ans1.png"],
        format_payload={"type": "VISUAL_CLUE"},
    )
    canonicalize_question_record(q_ans_only, topic="Geography", has_embedding=True)
    assert q_ans_only["question_format"] == "STANDARD_QA"
    assert q_ans_only["format_payload"]["type"] == "STANDARD_QA"

    q_step = _row(
        question_format="THREE_CLUE",
        question_text="Clue 3 only",
        format_payload={"type": "VISUAL_CLUE"},
    )
    canonicalize_question_record(q_step, topic="Business", has_embedding=True)
    assert q_step["question_format"] == "THREE_CLUE"
    assert q_step["format_payload"]["type"] == "THREE_CLUE"
    assert "PAYLOAD_NO_EXTRACTION" in q_step["_ingest"]["anomalies"]


def test_connect_speaker_notes_answer_leaks_are_stripped_and_flagged():
    u = Unit(
        index=1, content_slides=[1], marker_slide=2, answer_slide=3, extra_answer_slides=[],
        self_contained=False, round_key=None, round_number=1, round_name="Connect",
        section="MAIN", slot="LIVE", play_mode="BUZZER", team=None, hidden=False,
    )
    s1 = {
        "id": "s1",
        "slide_number": 1,
        "speaker_notes": "Operation Flood \u2013 WHITE Revolution\nAnswer \u2013 White\nValid visual cue on slide",
        "shapes": [
            {"id": 1, "type": "PICTURE", "media_url": "/img/a.png", "left": 0, "top": 0, "width": 10, "height": 10},
            {"id": 2, "type": "PICTURE", "media_url": "/img/b.png", "left": 20, "top": 0, "width": 10, "height": 10},
        ],
    }
    s3 = {
        "id": "s3",
        "slide_number": 3,
        "shapes": [{"id": 3, "type": "TEXT_BOX", "text": "White", "left": 0, "top": 0, "width": 10, "height": 10}],
    }
    ext = MagicMock()
    ext._parse_answer_and_explanation.return_value = ("White", "")
    ext._strip_data_uris.side_effect = lambda s: s
    analysis = DeckAnalysis(roles={}, units=[u], rounds=[], noise=set())
    ctx = Ctx(u, {1: s1, 3: s3}, analysis, ext)

    out = extract_connect(ctx)
    assert "White" not in out["question_text"]
    # the notes describe the pictures, so they never label them (owner rule, 31 Dec 2026); they stay in the explanation
    assert out["format_payload"]["item_labels"] == []
    assert out["question_text"] == "What connects these?"
    assert "Operation Flood" in out["explanation"] and "Valid visual cue on slide" in out["explanation"]

    bad = _row(
        question_format="CONNECT",
        question_text="Kunal Shah is the new CEO, WhatsApp founders – Jan Koum",
        answer="WhatsApp",
        question_images=["/img/a.png", "/img/b.png"],
        format_payload={"type": "CONNECT", "items": [{"order": 1, "image": "/img/a.png"}, {"order": 2, "image": "/img/b.png"}], "item_labels": ["WhatsApp founders"], "extraction": {"confidence": 0.9}},
    )
    assert anomaly_codes(bad)["ANSWER_ECHO_IN_CONNECT"] == HIGH


def test_new_non_visual_high_anomalies():
    assert anomaly_codes(_row(question_text="Facilitator do: ask students to write", answer="Facilitator do:"))["COLLATERAL_SLIDE"] == HIGH
    assert anomaly_codes(_row(question_text="Unit Code: 10 (cid:166) Financial", answer="CONTENTS"))["PDF_GARBLED_OR_NON_QUESTION"] == HIGH
    assert anomaly_codes(_row(
        question_text="This queen consort of Italy, the wife of Umberto I of Italy, ruled well.",
        answer="This queen consort of Italy, the wife of Umberto I of Italy",
    ))["ANSWER_EQUALS_SLICE_OF_QT"] == HIGH
    assert anomaly_codes(_row(
        question_text="Which company built this product?",
        answer="What is the name given to the weekly meeting at Duolingo?",
    ))["ANSWER_IS_QUESTION"] == HIGH
    assert anomaly_codes(_row(question_text="How to understand…", answer="In simple words"))["TRUNCATED_TEXT"] == HIGH
    assert anomaly_codes(_row(
        question_text="Companies by founding year (from earliest to latest) Amazon Flipkart",
        answer="Amazon",
    ))["ARRANGE_ORDER_INCOMPLETE"] == HIGH
    assert anomaly_codes(_row(
        question_format="ARRANGE_ORDER",
        question_text="Order these companies",
        answer="Amazon -> Flipkart",
        format_payload={"type": "ARRANGE_ORDER", "items": None, "correct_order": [], "extraction": {"needs_review": False}},
    ))["ARRANGE_ORDER_INCOMPLETE"] == HIGH
    assert anomaly_codes(_row(
        question_format="STANDARD_QA",
        format_payload={"type": "STANDARD_QA", "extraction": {"needs_review": True, "reasons": ["low confidence"]}},
    ))["EXTRACTION_NEEDS_REVIEW"] == HIGH
    assert anomaly_codes(_row(
        question_format="THREE_CLUE",
        format_payload={"type": "THREE_CLUE", "clues": [{"step": 1, "text": "Only one clue"}], "extraction": {"confidence": 0.9}},
    ))["THREE_CLUE_INCOMPLETE"] == HIGH
    assert anomaly_codes(_row(
        question_format="MCQ",
        question_text="Which cap stock?",
        options=["A) Large cap", "B) Mid cap"],
        answer="Small cap",
        format_payload={"type": "MCQ", "extraction": {"confidence": 0.9}},
    ))["MCQ_ANSWER_MISMATCH"] == HIGH
    assert any(
        a.code == "DEICTIC_SLIDE_REF"
        for a in detect_anomalies(_row(question_text="Refer to the next slide for details"))
    )


def test_double_mcq_prefix_and_trailing_comma_normalized():
    assert normalize_answer("A) A. occurring every two weeks.", "MCQ", ["A) A. occurring every two weeks."]) == "occurring every two weeks."
    assert normalize_answer("Warren Buffett,", "STANDARD_QA") == "Warren Buffett"
    assert normalize_answer("Answer: Bell Labs,", "STANDARD_QA") == "Bell Labs"


def test_format_mix_and_schema_parity():
    mix = parse_format_mix("2 video clues, 2 audio clips, 3 list it, 3 image reveals, 5 potpourri")
    assert mix == {"VIDEO_CLUE": 2, "AUDIO": 2, "LIST_IT": 3, "IMAGE_REVEAL": 3, "POTPOURRI": 5}
    assert normalize_mix([{"format": "AUDIO_CLUE", "count": 4}]) == {"AUDIO": 4}
    assert "anomalies_json" in QuestionResponse.model_fields
    assert "guard_version" in QuestionResponse.model_fields
