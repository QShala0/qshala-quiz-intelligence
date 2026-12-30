"""The non-question scan: rows that came from a cover, rules, banner or collateral slide (neutral text only)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from scan_non_questions import confidence, non_question_signals  # noqa: E402


def codes(*a, **k):
    return {c for c, _ in non_question_signals(*a, **k)}


def test_curly_apostrophes_are_read():
    assert "META_ANSWER" in codes("What happens now?", "List \u2019em down")


def test_meta_answer_and_no_question_form():
    s = non_question_signals("What happens now?", "List them down")
    assert ("META_ANSWER", 2) in s and confidence(s) in ("MEDIUM", "HIGH")


def test_pipe_banner_with_meta_answer_is_high():
    s = non_question_signals("Science Club Questions | Brainy | Quest", "Structure of the quiz")
    assert {"PIPE_BANNER", "META_ANSWER", "NO_QUESTION_FORM"} <= {c for c, _ in s}
    assert confidence(s) == "HIGH"


@pytest.mark.parametrize("ans", ["Let's begin", "Round 2", "Team Alpha", "Rules", "Thank you"])
def test_meta_answers(ans):
    assert "META_ANSWER" in codes("Something on the slide", ans)


def test_slide_role_from_stored_type_and_text():
    assert "SLIDE_TYPE" in codes("Welcome everyone", "x y", slide_type="TITLE")
    assert confidence(non_question_signals("Countries by size (lowest to highest)", "A, B, C", slide_type="TITLE")) == "LOW"
    assert "SLIDE_ROLE" in codes("Q", "x y", slide_text="Round 3")
    assert "SLIDE_ROLE" in codes("Q", "x y", slide_text="Scoreboard")


def test_round_header_slide_behind_a_real_prompt_is_only_support():
    s = non_question_signals("Cities by population (lowest to highest)", "A, B, C", fmt="ARRANGE_ORDER", slide_text="Round 2")
    assert ("SLIDE_ROLE", 1) in s and confidence(s) == "LOW"
    assert confidence(non_question_signals("'_____ tea' is a drink", "Green", slide_text="Round 2")) == "LOW"


def test_collateral_and_agenda():
    assert ("COLLATERAL", 1) in non_question_signals("Source: an encyclopaedia entry", "A real answer")
    assert confidence(non_question_signals("Story time!", "Facilitator Say: read the slide aloud")) in ("MEDIUM", "HIGH")
    assert "AGENDA_OR_RULES" in codes("Rules of the round: each team gets one pass", "Anything")


@pytest.mark.parametrize("qt,ans", [
    ("Which planet is known as the red planet?", "Mars"),
    ("Name the author of this novel", "A Writer"),
    ("Identify the logo", "Some Company"),
    ("Arrange these in order of size", "B, A, C"),
    ("Rome | Paris | Berlin: which is the oldest?", "Rome"),
    ("Who led the team to victory?", "Team Captain Smith"),
    ("Which team won the final?", "Team Blue"),
    ("Which round of talks failed?", "Round 2"),
])
def test_real_questions_do_not_fire(qt, ans):
    assert confidence(non_question_signals(qt, ans)) is None
