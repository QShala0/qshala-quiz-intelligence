"""Wave 12: HOTSPOT is a round name, never a topic or subtopic (exact label only)."""
import pytest

from backend.app.services.review_queue import _UNTRUSTED_SUBTOPICS
from backend.app.services.tagging.qshala_rules import is_format_or_round_label


@pytest.mark.parametrize("label", ["Hotspot", "hotspot", "HOTSPOT ROUND", "Hot Spot", "hotspots"])
def test_hotspot_round_label_is_a_round(label):
    assert is_format_or_round_label(label)


@pytest.mark.parametrize("label", ["Biodiversity Hotspots", "Hotspot cities of India", "Wi-Fi hotspot standards"])
def test_hotspot_inside_a_real_subject_is_not_a_round(label):
    assert not is_format_or_round_label(label)


def test_hotspot_is_untrusted_as_a_subtopic():
    assert "hotspot" in _UNTRUSTED_SUBTOPICS


# ------------------------------------------------------------------ R1: an empty table is not text (List It grid leak)

def test_empty_table_is_not_a_text_shape():
    from backend.app.services.ingestion.format_extractors import _text_shapes
    slide = {"shapes": [
        {"id": 1, "type": "TABLE", "name": "Group 44", "text": "|  | |  | |  |\n|  | |  |"},
        {"id": 2, "type": "TEXT_BOX", "name": "Title 1", "text": "Second class levers"},
        {"id": 3, "type": "TABLE", "name": "Table 2", "text": "Row1 | Val1"},
    ]}
    assert [s["id"] for s in _text_shapes(slide)] == [2, 3]


# ------------------------------------------------------------------ R2: written-round fallback refuses to pair

def _wr_slides():
    s = [{"id": f"s{n}", "slide_number": n, "extracted_text": f"{n - 9}. Question number {n - 9} about something?"}
         for n in range(10, 15)]
    s.append({"id": "s15", "slide_number": 15, "extracted_text": "EXCHANGE SHEETS"})
    s.append({"id": "s16", "slide_number": 16, "extracted_text": "1. Alpha 2. Beta 3. Gamma 4. Delta 5. Epsilon"})
    return s


def test_grouped_answers_are_refused_not_assigned():
    from backend.app.services.ingestion.question_extractor import QuestionExtractor
    slides = _wr_slides()
    recovered = [{"slide_id": f"s{n}", "answer_slide_id": "s16", "question_text": slides[n - 10]["extracted_text"],
                  "answer": "1. Alpha 2. Beta 3. Gamma 4. Delta 5. Epsilon", "anomalies_json": ["UNCLAIMED_SLIDE_FALLBACK"]}
                 for n in range(10, 15)]
    recovered.append({"slide_id": "s15", "answer_slide_id": "s16", "question_text": "EXCHANGE SHEETS", "answer": "x"})
    recovered.append(dict(recovered[0], slide_id="s10b"))       # a repeat of question 1
    out = QuestionExtractor()._refuse_grouped_answers(recovered, slides)
    assert len(out) == 5
    for q in out:
        assert q["answer"] == ""
        assert q["format_needs_review"] is True
        assert "SUSPECT_PAIRING" in q["anomalies_json"]
        assert "Round answers: 1. Alpha 2. Beta" in q["review_reason"]


def test_single_answer_slide_pairs_are_left_alone():
    from backend.app.services.ingestion.question_extractor import QuestionExtractor
    rec = [{"slide_id": "a", "answer_slide_id": "b", "question_text": "Who?", "answer": "Me"},
           {"slide_id": "c", "answer_slide_id": "d", "question_text": "What?", "answer": "That"}]
    assert QuestionExtractor()._refuse_grouped_answers(rec, []) == rec


def test_two_rows_on_one_answer_slide_are_a_duplicate_not_a_written_round():
    from backend.app.services.ingestion.question_extractor import QuestionExtractor
    rec = [{"slide_id": "a", "answer_slide_id": "z", "question_text": "Which racquet sport is this ad about?", "answer": "Pickleball"},
           {"slide_id": "b", "answer_slide_id": "z", "question_text": "PRELIM AV Which racquet sport is this ad about?", "answer": "Pickleball"}]
    out = QuestionExtractor()._refuse_grouped_answers(rec, [])
    assert [q["answer"] for q in out] == ["Pickleball", "Pickleball"]


def test_pipeline_keeps_extractor_hold_codes():
    from backend.app.services.ingestion.pipeline import _with_script_codes
    assert _with_script_codes(["ANSWER_EMPTY"], ["UNCLAIMED_SLIDE_FALLBACK", "SUSPECT_PAIRING"]) == ["ANSWER_EMPTY", "SUSPECT_PAIRING"]
    assert _with_script_codes(None, None) is None


# ------------------------------------------------------------------ MCQ "(Correct)" splitter

def _mcq_ctx(option_text):
    from types import SimpleNamespace
    from backend.app.services.ingestion.format_extractors import Ctx, with_shapes
    from backend.app.services.ingestion.slide_roles import DeckAnalysis, Unit
    q = {"slide_number": 5, "extracted_text": "", "shapes": [
        {"id": 1, "type": "TEXT_BOX", "name": "Title 1", "text": "7."},
        {"id": 2, "type": "TEXT_BOX", "name": "Content", "text": "Which movie tells the story of a paralegal who took on PG&E?"}]}
    opts = {"slide_number": 6, "extracted_text": "", "shapes": [{"id": 3, "type": "TEXT_BOX", "name": "Content", "text": option_text}]}
    ans = {"slide_number": 8, "extracted_text": "", "shapes": [{"id": 4, "type": "TEXT_BOX", "name": "Content", "text": "Erin Brockovich"}]}
    by_no = {5: with_shapes(q), 6: with_shapes(opts), 8: with_shapes(ans)}
    unit = Unit(index=0, content_slides=[5, 6], marker_slide=None, answer_slide=8, extra_answer_slides=[],
                self_contained=False, round_key=None, round_number=None, round_name="Industry Insights", section="MAIN",
                slot="LIVE", play_mode=None, team=None, hidden=False)
    analysis = DeckAnalysis(roles={}, units=[unit], rounds=[], noise=set())
    extractor = SimpleNamespace(extract_answer_and_explanation=lambda *a, **kw: ("Erin Brockovich", ""))
    return Ctx(unit, by_no, analysis, extractor)


def test_correct_marker_makes_an_mcq_and_is_stripped():
    from backend.app.services.ingestion.format_extractors import extract_mcq, is_mcq
    ctx = _mcq_ctx("The Verdict\nMichael Clayton\nLegally Blonde\nErin Brockovich (Correct)")
    assert is_mcq(ctx)
    r = extract_mcq(ctx)
    p = r.get("format_payload") or r.get("payload") or r
    blob = repr(r)
    assert "(Correct)" not in blob and "(correct)" not in blob.lower()
    assert p["correct_letter"] == "D"
    assert [o["text"] for o in p["options"]] == ["The Verdict", "Michael Clayton", "Legally Blonde", "Erin Brockovich"]


def test_no_marker_or_two_markers_is_not_an_mcq_by_marker():
    from backend.app.services.ingestion.format_extractors import _marked_option
    assert _marked_option(["A", "B", "C"]) is None
    assert _marked_option(["A (Correct)", "B (correct)", "C"]) is None
    assert _marked_option(["121", "1930 (Correct)", "911", "1088"]) == 1


# ------------------------------------------------------------------ MCQ lettered "A. ... B. ..." vocabulary splitter

def _vocab_ctx(answer_shapes, options="A. a sudden intense feeling of fear.\nB. to suddenly slide forward\n"
                                      "C. goods transported in bulk\nD. to keep away from something"):
    from types import SimpleNamespace
    from backend.app.services.ingestion.format_extractors import Ctx, with_shapes
    from backend.app.services.ingestion.slide_roles import DeckAnalysis, Unit
    q = {"slide_number": 90, "extracted_text": "", "shapes": [
        {"id": 1, "type": "TEXT_BOX", "name": "TextBox 1", "text": "4. FREIGHT"},
        {"id": 2, "type": "TEXT_BOX", "name": "TextBox 2", "text": options}]}
    ans = {"slide_number": 92, "extracted_text": "", "shapes": [
        {"id": 10 + i, "type": "TEXT_BOX", "name": f"TextBox {i}", "text": t} for i, t in enumerate(answer_shapes)]}
    by_no = {90: with_shapes(q), 92: with_shapes(ans)}
    unit = Unit(index=0, content_slides=[90], marker_slide=None, answer_slide=92, extra_answer_slides=[],
                self_contained=False, round_key=None, round_number=None, round_name="Vocabulary", section="MAIN",
                slot="LIVE", play_mode=None, team=None, hidden=False)
    analysis = DeckAnalysis(roles={}, units=[unit], rounds=[], noise=set())
    extractor = SimpleNamespace(extract_answer_and_explanation=lambda *a, **kw: (" ".join(answer_shapes), ""))
    return Ctx(unit, by_no, analysis, extractor)


def test_lettered_options_with_letter_after_the_repeated_word_make_an_mcq():
    from backend.app.services.ingestion.format_extractors import extract_mcq, is_mcq
    ctx = _vocab_ctx(["FREIGHT", "C. goods transported in bulk"])
    assert is_mcq(ctx)
    r = extract_mcq(ctx)
    p = r["format_payload"]
    assert p["correct_letter"] == "C"
    assert p["letters_inferred"] is False
    assert [o["text"] for o in p["options"]] == ["a sudden intense feeling of fear.", "to suddenly slide forward",
                                               "goods transported in bulk", "to keep away from something"]
    assert r["answer"] == "goods transported in bulk"          # the option, not the word being defined


def test_lettered_answer_must_match_that_option():
    # "C. Pay parity" is a lettered sub-answer, not option C: never an MCQ by this rule
    from backend.app.services.ingestion.format_extractors import _lettered_answer, _mcq_split, is_mcq
    ctx = _vocab_ctx(["FREIGHT", "C. something else entirely"])
    _stem, opts, printed = _mcq_split(ctx)
    assert printed and _lettered_answer(ctx, opts) is None
    assert not is_mcq(ctx)


def test_no_letter_on_answer_slide_is_not_an_mcq():
    # Article 21 style: A-D options, answer "All the options" -- no single correct letter, left for a person
    from backend.app.services.ingestion.format_extractors import is_mcq
    assert not is_mcq(_vocab_ctx(["All the options"]))


def test_option_letters_must_run_in_order():
    from backend.app.services.ingestion.format_extractors import _strip_option_letters
    assert _strip_option_letters(["A. x", "B. y", "C. z"]) == ["x", "y", "z"]
    assert _strip_option_letters(["A. x", "C. y", "D. z"]) is None
    assert _strip_option_letters(["x", "y"]) is None
    assert _strip_option_letters(["A. only one"]) is None
