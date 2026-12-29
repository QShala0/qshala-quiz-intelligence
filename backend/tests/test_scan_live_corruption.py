"""Detectors in scan_live_corruption.py (pure functions; no database)."""
import pytest

from backend.scripts import scan_live_corruption as s


def test_correct_marker_and_inline_options_hotspot_rows():
    qt = "What is the National Helpline number for Financial Cyber Fraud cases? 121 1930 (Correct) 911 1088"
    r = s.d_correct_marker(qt=qt, ans="1930")
    assert r and r[1] == "What is the National Helpline number for Financial Cyber Fraud cases?"
    r = s.d_inline_options(qt=qt, ans="1930", fmt="STANDARD_QA", options=None)
    assert r and r[1].endswith("cases?")
    qt2 = "Which offering did Union Bank promote via this advertisement? Pension Scheme Home Loan Joint Account Fixed Deposit"
    assert s.d_inline_options(qt=qt2, ans="Joint Account", fmt="STANDARD_QA", options=None)


def test_inline_options_ignores_real_mcq_and_plain_questions():
    assert s.d_inline_options(qt="Which planet is red? Mars Venus", ans="Mars", fmt="MCQ", options=["Mars", "Venus"]) is None
    assert s.d_inline_options(qt="Which planet is called the red planet?", ans="Mars", fmt="STANDARD_QA", options=None) is None


def test_table_pipes():
    r = s.d_table_pipes(qt="|  | |  | |  | Second class levers")
    assert r and r[1] == "Second class levers"
    assert s.d_table_pipes(qt="Which lever is a seesaw?") is None


def test_mcq_letter_prefix_but_not_a_name():
    assert s.d_mcq_prefix(ans="B. 1930")[1] == "1930"
    assert s.d_mcq_prefix(ans="A. R. Rahman") is None
    assert s.d_mcq_prefix(ans="C. Krishniah Chetty Jewellers") is None


def test_points_and_round_artefacts():
    r = s.d_points_round(qt="Round 2: Which bank owns SOnA? Points: 10")
    assert r and "Points" not in r[1] and "Round 2" not in r[1]
    assert s.d_points_round(qt="Which round object is a coin?") is None


@pytest.mark.parametrize("qt,hit", [("Let\u2019s spin", True), ("x. Connect", True), ("Who are we?", True),
                                    ("Set \u2013 5 +5/0", True), ("Noble Gases", False), ("\u201cJust Do It\u201d", False)])
def test_stub_question_text(qt, hit):
    assert bool(s.d_short_or_empty(qt=qt, ans="something")) is hit


def test_empty_answer_and_placeholders():
    assert s.d_short_or_empty(qt="A real question here?", ans="")
    assert s.d_placeholder_answer(ans="Slide 52") and s.d_placeholder_answer(ans="See image")
    assert s.d_placeholder_answer(ans="Kahoot!") is None


def test_lettered_inline_options_and_collateral_and_nav():
    assert s.d_lettered_inline_options(qt="DESSERT A. a dry region B. the sweet course C. having no people", fmt="STANDARD_QA")
    assert s.d_lettered_inline_options(qt="Name the planet", fmt="STANDARD_QA") is None
    assert s.d_collateral_text(qt="Source: https://example.com/blog Financial scams")
    assert s.d_nav_text_leak(qt="JUMP TO PRELIM AV POTPOURRI AV Bill Phillips built MONIAC")


def test_duplicate_options_and_stub_connect():
    assert s.d_duplicate_options(options=[{"text": "Paris"}, {"text": "paris"}, {"text": "Rome"}])
    assert s.d_duplicate_options(options=["A", "B"]) is None
    assert s.d_stub_connect_prompt(qt="Connect:", fmt="CONNECT", payload={})[1] == "What connects these?"


def test_answer_verbatim():
    assert s.d_answer_in_qt(qt="Name the Maha Kumbh Mela campaign", ans="Maha Kumbh Mela")
    assert s.d_answer_in_qt(qt="Which festival is this?", ans="Holi") is None


# Live false positives from the 29 Dec scan (owner review): multi-part lettered questions and a quoted MCQ inside a
# longer stem are not merged MCQs.
@pytest.mark.parametrize("qt", [
    # 5605637d: three lettered sub-questions with points
    "A. Which set of people signed hundreds of these autographed postal covers for their families? (5) "
    "B. What were they refused something? (10) This was done as a backup measure. C. How would this backup measure help? (5)",
    # 64f0a000: preamble, then lettered sub-questions with points
    "Trusaic is a tech company that conducts certain audits for companies. A. What does Trusaic help companies "
    "achieve? (10) Their latest feature helps organizations. B. Who is this feature a homage to? (5) C. After leading "
    "a successful, landmark campaign in 2022, who was appointed as this? (5)",
    # 04268e3c: the KBC options are part of the stem; the question comes after them
    "A KBC video, from 2022, promoting fact-checking shows Amitabh Bachchan asking this question - Which of the "
    "following has GPS technology in it? A. Typewriter B. Television C. Satellite What was option D?",
])
def test_lettered_multipart_and_quoted_options_are_not_merged_mcqs(qt):
    assert s.d_lettered_inline_options(qt=qt, fmt="STANDARD_QA") is None


@pytest.mark.parametrize("qt", [
    "FREIGHT A. a sudden intense feeling of fear. B. to suddenly slide forward C. goods transported in bulk "
    "D. to keep away from something",
    "Which of the following is a Fundamental Right recognized by the Supreme Court under Article 21? "
    "A. Right against handcuffing B. Right to privacy C. Right to Internet D. Right to sleep",
])
def test_lettered_real_options_are_still_merged_mcqs(qt):
    assert s.d_lettered_inline_options(qt=qt, fmt="STANDARD_QA")


def test_mcq_letter_prefix_initial_of_a_name_is_not_a_letter():
    # live false positives (29 Dec): written-round answers whose "letter" is the person's initial
    qt = "This prolific writer was one of the first recipients of the Bharat Ratna. Who are we talking about?"
    assert s.d_mcq_prefix(ans="C. Rajagopalachari", qt=qt) is None
    assert s.d_mcq_prefix(ans="B. Pattabhi Sitaramayya", qt="Who is this member of the Constituent Assembly?") is None
    # real option letters: the options are in the question text, or the answer is not a name
    qt2 = "What was Union Bank promoting? Joint Accounts Home Loans Loans for Women Accounts for Minors"
    assert s.d_mcq_prefix(ans="A. Joint Accounts", qt=qt2)[1] == "Joint Accounts"
    assert s.d_mcq_prefix(ans="B. 1930", qt="What number has been blanked out here?")[1] == "1930"
