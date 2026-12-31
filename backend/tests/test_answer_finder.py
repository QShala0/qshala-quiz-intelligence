"""Import stages A and B: finding answers without an "Answer" slide, written rounds, and text that was cut or padded.

All wording is made up. The numbers in the test names are the causes in docs/IMPORT_FAULT_CAUSES.md."""
import pytest

from backend.app.services.ingestion.question_extractor import QuestionExtractor, join_continued_lines
from backend.app.services.ingestion.slide_roles import analyze_deck

LONG = "This made-up lighthouse keeper from Port Example wrote a famous diary about storms"


def box(text, y=100, sid=None):
    return {"id": sid or abs(hash((text, y))) % 10**6, "name": "Text", "type": "TEXT_BOX", "text": text,
            "x": 0, "y": y, "w": 900, "h": 50, "groups": [], "path": [], "path_ids": [], "media_md5": None,
            "media_kind": None, "overlay_class": None, "zip_name": None, "media_url": None}


def pic(name, kind="image"):
    return {**box("", 400, abs(hash(name)) % 10**6), "name": name, "type": "PICTURE" if kind == "image" else "MEDIA",
            "media_md5": name, "media_kind": kind, "media_url": f"/m/{name}"}


def slide(n, *shapes, notes="", hidden=False, clicks=()):
    shapes = [box(s, 100 + 100 * i) if isinstance(s, str) else s for i, s in enumerate(shapes)]
    return {"id": f"s{n}", "slide_number": n, "shapes": shapes, "speaker_notes": notes, "hidden": hidden,
            "extracted_text": "\n\n".join(s["text"] for s in shapes if s["text"]), "title": "", "slide_type": "CONTENT",
            "animations": [{"cls": "entr", "target_id": c, "order": 1} for c in clicks], "interactive_animations": []}


def deck(*rows):
    return [slide(i, *(r if isinstance(r, tuple) else (r,))) if not isinstance(r, dict) else {**r, "slide_number": i, "id": f"s{i}"}
            for i, r in enumerate(rows, start=1)]


def run(slides):
    ex = QuestionExtractor()
    return ex.extract_from_slides(slides, "Made-up deck", 2026), ex


def held(q):
    return bool(q.get("format_needs_review") or q["_ingest"]["needs_review"])


# ------------------------------------------------------------------------------------ stage B: the answer finder

def test_31_question_then_answer_deck_goes_live_without_answer_slides():
    names = ["Avon", "Brook", "Cedar", "Dover", "Elm", "Fjord", "Grove", "Heath"]
    rows = []
    for nm in names:
        rows += [f"{LONG}. Which made-up town number {nm} did the keeper live in for twenty years?", f"{nm} Town"]
    qs, ex = run(deck("Made-up quiz", *rows))
    assert [q["answer"] for q in qs] == [f"{n} Town" for n in names]
    assert not any(held(q) for q in qs)
    assert ex.unused_slides == []


def test_one_loose_question_is_held_not_live():
    qs, _ = run(deck("Made-up quiz", f"{LONG}. Which made-up town did the keeper live in?", "Avon Town"))
    assert [(q["answer"], held(q)) for q in qs] == [("Avon Town", True)]


def test_answer_repeated_under_the_question():
    q = f"{LONG}. Which made-up town did the keeper live in?"
    qs, _ = run(deck("Made-up quiz", q, (q, "Avon Town")))
    assert [(x["question_text"], x["answer"]) for x in qs] == [(q, "Avon Town")]


def test_answer_that_appears_on_a_click_is_not_shown_in_the_question():
    s = slide(2, box(f"{LONG}. Which made-up town did the keeper live in?"), box("Avon Town", 500, sid=77), clicks=(77,))
    qs, _ = run([slide(1, "Made-up quiz"), s])
    assert len(qs) == 1 and qs[0]["answer"] == "Avon Town"
    assert "Avon Town" not in qs[0]["question_text"]


def test_answer_in_the_notes():
    qs, _ = run([slide(1, "Made-up quiz"),
                 slide(2, f"{LONG}. Which made-up town did the keeper live in?", notes="Answer: Avon Town\nSource: a book")])
    assert [q["answer"] for q in qs] == ["Avon Town"]


def test_answer_label_on_the_next_slide_keeps_its_explanation():
    qs, _ = run(deck("Made-up quiz", f"{LONG}. Which made-up town did the keeper live in?",
                     "Answer: Avon Town\n\nExplanation: the diary names it."))
    assert qs[0]["answer"] == "Avon Town" and not held(qs[0])
    assert "the diary names it" in qs[0]["explanation"]


def test_23_class_activity_is_listed_but_not_saved():
    qs, ex = run(deck("Made-up class", "In teams, discuss your favourite dish. What do you think makes it special?",
                      "Read out your list"))
    assert qs == []
    assert [u["slide"] for u in ex.unused_slides] == [2, 3]


def test_6_bumper_slides_are_not_questions():
    qs, _ = run(deck("Made-up quiz", "Ready for the 2nd question?", f"{LONG}. Which town was it?", "Answer", "Avon Town",
                     "Ready for the 3rd question?", f"{LONG}. Which boat was it?", "Any guesses?", "Answer", "The Gull"))
    assert [q["answer"] for q in qs] == ["Avon Town", "The Gull"]
    assert not any("ready" in q["question_text"].lower() or "guesses" in q["question_text"].lower() for q in qs)


def test_menu_text_repeated_on_every_slide_is_never_the_answer():
    rows = []
    for t in "ABCDEFG":
        rows += [(f"{LONG} number {t}. Which made-up town was it?", "HOME"), ("HOME", f"Town {t}")]
    qs, _ = run(deck("Made-up quiz", *rows))
    assert [q["answer"] for q in qs] == [f"Town {t}" for t in "ABCDEFG"]


# ------------------------------------------------------------------------------------ stage B: rounds and hidden slides

QS = [f"{LONG}, part {i}. Which made-up town was it?" for i in ("one", "two", "three")]


def test_4_and_29_written_round_with_repeats_is_paired():
    rows = [f"{i}. {q}" for i, q in enumerate(QS, 1)] + ["Answers!"]
    for i, q in enumerate(QS, 1):
        rows += [f"{i}. {q}", f"Town {i}"]
    qs, ex = run(deck("Made-up quiz", *rows))
    assert [q["answer"] for q in qs] == ["Town 1", "Town 2", "Town 3"]
    assert [q["source_slide_range"] for q in qs] == ["Slide 6-7", "Slide 8-9", "Slide 10-11"]
    assert ex.unused_slides == []


def test_written_round_with_only_answers_is_paired_by_order_and_held():
    qs, _ = run(deck("Made-up quiz", *[(f"{i}.", q) for i, q in enumerate(QS, 1)], "Answers", "Avon", "Brook", "Cedar"))
    assert [q["answer"] for q in qs] == ["Avon", "Brook", "Cedar"]
    assert all(held(q) for q in qs)


def test_several_questions_before_one_answers_slide_never_go_live():
    qs, _ = run(deck("Made-up quiz", *[(f"{i}.", q) for i, q in enumerate(QS, 1)], "Answers", "Avon Town"))
    assert all(held(q) for q in qs)


def test_5_and_30_picture_questions_in_a_row():
    rows = ["Made-up quiz", "Identify the brand in each picture."]
    for i, a in enumerate(["Gull Soap", "Reef Tea", "Dune Ink"], 1):
        rows += [(f"{i}.", pic(f"p{i}")), "Answer!", (a, pic(f"a{i}"))]
    qs, _ = run(deck(*rows))
    assert [q["answer"] for q in qs] == ["Gull Soap", "Reef Tea", "Dune Ink"]
    assert [q["question_images"] for q in qs] == [["/m/p1"], ["/m/p2"], ["/m/p3"]]
    assert all(held(q) and q["question_text"] == "Identify the brand in each picture." for q in qs)


def test_10_shown_question_wins_over_its_hidden_spare():
    shown, spare = f"{LONG}. Which town was it?", f"{LONG}. Name the harbour of the keeper?"
    qs, ex = run([slide(1, "Made-up quiz"), slide(2, shown), slide(3, spare, hidden=True), slide(4, "Answer"),
                  slide(5, "Avon Town")])
    assert [(q["question_text"], q["answer"]) for q in qs] == [(shown, "Avon Town")]
    assert ex.unused_slides == [{"slide": 3, "text": f"Hidden slide: {spare}", "looks_like_question": True}]


def test_hidden_slide_with_the_words_joins_the_picture_before_it():
    qs, _ = run([slide(1, "Made-up quiz"), slide(2, "4.", pic("p")), slide(3, "4.", f"{LONG}. Which town was it?", hidden=True),
                 slide(4, "Answer"), slide(5, "Avon Town")])
    assert qs[0]["question_text"] == f"{LONG}. Which town was it?" and qs[0]["question_images"] == ["/m/p"]


def test_answer_divider_in_two_languages_on_one_line():
    assert [u.answer_slide for u in analyze_deck(deck("Made-up quiz", f"{LONG}. Which town was it?", "ಉತ್ತರ! Answer!", "Avon")).units] == [4]
    assert analyze_deck(deck("Made-up quiz", f"{LONG}. Which town was it?", "?", "Avon")).units == []


# ------------------------------------------------------------------------------------ stage A: wording

def one(question, answer="Avon Town", **kw):
    q = question if isinstance(question, tuple) else (question,)
    return run([slide(1, "Made-up quiz"), slide(2, *q, **kw), slide(3, "Answer"), slide(4, *(answer if isinstance(answer, tuple) else (answer,)))])[0][0]


@pytest.mark.parametrize("text", [
    f"{LONG} and won it again in 2024.",                              # 19
    "12.83 lakh made-up boats were counted in which harbour town?",   # 20
    "Qatar has a made-up sister town by the sea. Which one?",
    "Questions about the sea were asked by which made-up keeper?",
])
def test_19_20_numbers_and_first_letters_stay(text):
    assert one(text)["question_text"] == text


@pytest.mark.parametrize("text", ["Q3. Which made-up town was it?", "3. Which made-up town was it?", "Which made-up town was it? 3.*"])
def test_question_numbers_are_still_removed(text):
    assert one(text)["question_text"] == "Which made-up town was it?"


def test_21_38_answer_over_two_lines():
    assert one(f"{LONG}. Who were they?", "Asha Example &\nRavi Sample")["answer"] == "Asha Example & Ravi Sample"
    assert join_continued_lines(["All-day trading /", "24-hour trading"]) == ["All-day trading / 24-hour trading"]
    assert join_continued_lines(["Avon Town", "It lies on the coast."]) == ["Avon Town", "It lies on the coast."]


def test_7_24_headings_come_off_the_question():
    q = f"{LONG}. Which made-up town was it?"
    assert one(("Travel Trends", q))["question_text"] == q
    assert one(("Question for our audience", q))["question_text"] == q


def test_short_boxes_that_belong_to_the_question_stay():
    q = f"{LONG}. Which of these made-up towns was it?"
    text = one(("Avon", "Brook", "Cedar", q))["question_text"]
    assert all(t in text for t in ("Avon", "Brook", "Cedar"))
    assert "Connect" in one(("Connect to a person", q))["question_text"]


def test_text_from_two_real_slides_is_held():
    qs, _ = run(deck("Made-up quiz", f"{LONG} and later moved to the far north of the island for good.",
                     f"{LONG}. Which made-up town was it?", "Answer", "Avon Town"))
    assert len(qs) == 1 and held(qs[0])


def test_25_34_40_connect_notes_go_to_the_explanation():
    pics = tuple(pic(f"c{i}") for i in range(4))
    q = one(("1. Connect", *pics), "Lighthouses", notes="Beacon Point, the oldest one\nKeeper's lamp")
    assert q["question_format"] == "CONNECT" and q["question_text"] == "What connects these?"
    assert q["format_payload"]["item_labels"] == []
    assert "Beacon Point" in q["explanation"] and "Keeper's lamp" in q["explanation"]


def test_42_connect_without_an_answer_keeps_its_format():
    pics = tuple(pic(f"c{i}") for i in range(4))
    qs, _ = run([slide(1, "Made-up quiz"), slide(2, "1. Connect", *pics), slide(3, "Answer"), slide(4, pic("only"))])
    assert qs[0]["question_format"] == "CONNECT" and held(qs[0])


def test_21_both_parts_of_the_answer_are_kept():
    q = "Which made-up company built the lighthouse? What was the lamp called?"
    assert one(q, "Port Works\nBeacon One")["answer"] == "Port Works, Beacon One"
    assert one("Which made-up company built the lighthouse?", "Port Works\nFounded by a sailor")["answer"] == "Port Works"


def test_16_note_about_a_larger_picture_is_removed():
    q = f"{LONG}. Which made-up town was it?"
    assert one(f"{q} [Larger image on next slide]")["question_text"] == q
    assert one(f"{q} (Bigger image coming up)")["question_text"] == q
