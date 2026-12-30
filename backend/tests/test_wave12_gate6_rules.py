"""Wave 12 Gate 6: new report-only (MEDIUM) rules. They never hold a question; the owner decides any severity."""
import pytest

from backend.app.services.ingestion.anomaly_rules import HIGH, MEDIUM, detect_anomalies, ends_mid_phrase

EX = {"confidence": 1, "needs_review": False, "route": "accept", "reasons": []}


def _codes(row):
    return {a.code: a for a in detect_anomalies(row)}


def _stepped(n):
    return {"question_format": "STEPPED_CLUE", "question_text": "Identify the person from the clues given",
            "answer": "Somebody Famous",
            "format_payload": {"type": "STEPPED_CLUE", "extraction": EX, "scoring_ladder_ok": True, "answer": "x",
                               "clues": [{"step": i + 1, "text": f"clue {i + 1}", "correct": 3, "wrong": 0, "images": []}
                                         for i in range(n)]}}


@pytest.mark.parametrize("n", [4, 5, 8])
def test_stepped_clue_with_more_than_three_clues_is_reported_medium(n):
    a = _codes(_stepped(n)).get("STEPPED_TOO_MANY_CLUES")
    assert a is not None and a.severity == MEDIUM and a.detail == f"{n} clues"


@pytest.mark.parametrize("n", [2, 3])
def test_stepped_clue_with_two_or_three_clues_is_fine(n):
    assert "STEPPED_TOO_MANY_CLUES" not in _codes(_stepped(n))


def test_reviewed_stepped_clue_is_not_reported():
    row = _stepped(5)
    row["format_payload"]["extraction"] = {**EX, "reviewed": True}
    assert "STEPPED_TOO_MANY_CLUES" not in _codes(row)


@pytest.mark.parametrize("text", [
    "The capital city of", "Founded by Smith and", "A river that flows through the", "Paris, London,",
    "Known as the Venice of the East (founded", "Ratio of mass to", "Rock and roll -",
])
def test_cut_off_text_ends_mid_phrase(text):
    assert ends_mid_phrase(text)


@pytest.mark.parametrize("text", [
    "Gone with the Wind", "Vitamin A", "Of Mice and Men", "Paris", "The Who", "Covid-19", "Rock and Roll",
    "Sachin Tendulkar (cricketer)", "Wait for it...", "a", "Plan B", "Spiderman /", "Brothers/ Twins/", "Minerva Mills;",
])
def test_complete_text_does_not(text):
    assert not ends_mid_phrase(text)


def test_answer_ending_mid_phrase_is_reported_medium():
    a = _codes({"question_format": "STANDARD_QA", "question_text": "Which city is called this?",
                "answer": "The capital city of"}).get("TRUNCATED_MID_PHRASE")
    assert a is not None and a.severity == MEDIUM and a.detail.startswith("answer:")


def test_option_ending_mid_phrase_is_reported_with_its_position():
    row = {"question_format": "MCQ", "question_text": "Which one is right?", "answer": "Blue",
           "options": ["Red", "Blue", "Green and", "Yellow"]}
    a = _codes(row).get("TRUNCATED_MID_PHRASE")
    assert a is not None and a.detail.startswith("option 3:")


def test_ellipsis_stays_truncated_text_not_both():
    c = _codes({"question_format": "STANDARD_QA", "question_text": "Who said this?", "answer": "It was the..."})
    assert c["TRUNCATED_TEXT"].severity == HIGH and "TRUNCATED_MID_PHRASE" not in c
