"""Buzzer and Potpourri are rounds, not formats; STEPPED_CLUE is only the old name of THREE_CLUE."""
from types import SimpleNamespace

import pytest

from backend.app.services.export.format_slides import export_format_of
from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm, canonicalize_question_record
from backend.app.services.ingestion.question_formats import detect_and_structure_format
from backend.app.services.ingestion.question_normalizer import CANONICAL_FORMATS, normalize_question_format
from backend.app.services.ingestion.round_types import normalize_round_type, round_type_from_name
from backend.app.services.prompt_quiz.audience import matches_kind

IMG = "https://r2/x.png"


def _q(**kw):
    return {"question_text": "Which company makes this phone shown here?", "answer": "Nokia", "options": None, **kw}


@pytest.mark.parametrize("name,expected", [
    ("Closing Bell", "BUZZER"), ("Buzzer Rapid-fire", "BUZZER"), ("Potpourri (Topic)", "POTPOURRI"),
    ("Portfolio Builder", None), ("Who was Buzz Aldrin", None), (None, None)])
def test_round_named_by_the_deck(name, expected):
    assert round_type_from_name(name) == expected


@pytest.mark.parametrize("round_name", ["BUZZER", "POTPOURRI"])
@pytest.mark.parametrize("media,fmt", [
    ({"question_images": [IMG]}, "VISUAL_CLUE"), ({"question_videos": ["https://r2/v.mp4"], "question_images": [IMG]}, "VIDEO_CLUE"),
    ({"question_videos": ["https://r2/timer.mp4"]}, "STANDARD_QA"), ({}, "STANDARD_QA")])
def test_round_saved_as_a_format_moves_to_the_round(round_name, media, fmt):
    q = canonicalize_question_record(_q(question_format=round_name, format_payload={"type": round_name, "badge": "x"}, **media))
    assert (q["round_type"], q["question_format"], q["format_payload"]["type"]) == (round_name, fmt, fmt)
    assert "badge" not in q["format_payload"]
    again = canonicalize_question_record(dict(q))
    assert (again["round_type"], again["question_format"]) == (round_name, fmt)


def test_a_new_question_takes_its_round_from_the_round_heading():
    q = canonicalize_question_record(_q(question_format="STANDARD_QA", format_payload={"type": "STANDARD_QA", "round_name": "Closing Bell"}))
    assert q["round_type"] == "BUZZER" and q["question_format"] == "STANDARD_QA"


def test_a_round_cleared_by_a_person_stays_cleared():
    base = dict.fromkeys(("explanation", "topic", "subtopic", "answer_images", "image_refs", "question_audio", "audio_refs",
                          "answer_audio", "question_videos", "video_refs", "answer_videos", "source_slide_range", "question_images"))
    row = SimpleNamespace(**{**base, **_q(id="1", question_format="STANDARD_QA", question_type="STANDARD_QA", round_type=None,
                                          format_payload={"type": "STANDARD_QA", "round_name": "Closing Bell"})})
    canonicalize_question_orm(row)
    assert row.round_type is None


@pytest.mark.parametrize("deck_round", ["BUZZER", "CLOSING_BELL", "POTPOURRI"])
def test_import_never_returns_a_round_as_the_format(deck_round):
    fmt, payload = detect_and_structure_format("Which company makes this phone?", "Nokia", image_refs=[IMG] * 5, deck_round_format=deck_round)
    assert fmt == payload["type"] == "VISUAL_CLUE"
    assert normalize_round_type(fmt) is None


def test_old_name_of_three_clue_is_still_read():
    assert normalize_question_format("STEPPED_CLUE") == "THREE_CLUE"
    assert not {"STEPPED_CLUE", "BUZZER", "POTPOURRI"} & CANONICAL_FORMATS
    old = {"type": "STEPPED_CLUE", "extraction": {}, "clues": [{"step": 1, "text": "a"}]}
    assert export_format_of(old) == "THREE_CLUE"


def test_quiz_builder_can_still_ask_for_a_round():
    c = {"question_format": "VISUAL_CLUE", "round_type": "POTPOURRI", "play_mode": "PASS"}
    assert matches_kind(c, "POTPOURRI") and matches_kind(c, "VISUAL_CLUE") and not matches_kind(c, "BUZZER")
