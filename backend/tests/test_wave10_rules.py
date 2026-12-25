"""Wave 10 (P1) remediation rules: duplicate clearing must be conservative about answers."""
from backend.scripts.remediate_wave10 import (
    CLEAR_BELOW, DEMO_DECK, MAX_LINK_SPAN, REPORT_SECTIONS, WRITE_SECTIONS, answers_match, same_question_start,
)


def test_identical_and_prefix_answers_match():
    assert answers_match("Film Companies in India", "film companies in india")
    assert answers_match("SEBI", "SEBI (Securities and Exchange Board of India)")
    assert answers_match("Digi Yatra", "DigiYatra")


def test_shared_key_word_counts_as_match():
    assert answers_match("Balance", "Minimum Balance")
    assert answers_match("Going Dutch / Go Dutch", "Netherlands / Dutch / Holland")


def test_empty_or_placeholder_answers_are_never_distinct():
    assert answers_match("", "Air Pollution")
    assert answers_match("See image", "AlibABAcus")
    assert answers_match("Picture", "Havells")


def test_generic_words_do_not_make_a_match():
    assert not answers_match("Slide 823", "Slide 503")
    assert not answers_match("Chameleon", "Mouse lemur")
    assert not answers_match("Lord Ganesha", "Indonesia")


def test_same_question_start_needs_real_text():
    stem = "What common concept connects these clues and images on the slide shown here? "
    assert same_question_start(stem + "Set 1", stem + "Set 2")
    assert not same_question_start("Connect", "Connect")


def test_thresholds_and_sections():
    assert CLEAR_BELOW == 0.92
    assert MAX_LINK_SPAN == 10
    assert set(WRITE_SECTIONS) == {"stepped", "dup_clear", "slide_links"}
    assert {"merge_map", "collateral", "round_subtopics"} == set(REPORT_SECTIONS)


def test_demo_deck_titles():
    assert DEMO_DECK.search("UOLO Demo Set")
    assert DEMO_DECK.search("SKCH MLS QS Pitch")
    assert not DEMO_DECK.search("08. QH Jr Reel-y Fun")


def test_merge_provenance_folds_decks_once_and_keeps_canonical_first():
    from backend.scripts.remediate_wave10b import TRASH_CODES, _prov

    out = _prov([{"document_id": "A", "slide_id": "s1"}, "B", {"document_id": "A", "slide_id": "s9"},
                 {"document_id": None}, {"document_id": "C", "slide_id": None}])
    assert out == [{"document_id": "A", "slide_id": "s1"}, {"document_id": "B", "slide_id": None},
                   {"document_id": "C", "slide_id": None}]
    assert TRASH_CODES == {"COLLATERAL_SLIDE", "PDF_GARBLED_OR_NON_QUESTION", "ANSWER_IS_QUESTION"}
