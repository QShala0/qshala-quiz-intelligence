"""Import stage C: answer choices, Arrange, List It, Three Clues, Image Reveal and Long Visual Connect.

All wording is made up. The numbers in the test names are the causes in docs/IMPORT_FAULT_CAUSES.md."""
import pytest

from test_answer_finder import LONG, box, deck, held, one, pic, run, slide


def at(shape, x, y, w=200, h=50, sid=None, group=None):
    return {**shape, "x": x, "y": y, "w": w, "h": h, **({"id": sid} if sid else {}),
            **({"path_ids": [group], "path": [f"g{group}"]} if group else {})}


def quiz(question, answer="Avon Town"):
    q = question if isinstance(question, dict) else slide(2, question)
    a = answer if isinstance(answer, dict) else slide(4, answer)
    return run([slide(1, "Made-up quiz"), {**q, "slide_number": 2, "id": "s2"}, slide(3, "Answer"),
                {**a, "slide_number": 4, "id": "s4"}])[0][0]


# ------------------------------------------------------------------------------------ choices

CHOICES = "Gull Bay\nReef Point\nDune Cove\nSand Isle"


def test_8_choices_without_letters_are_choices():
    q = one(("Which of these made-up places has the oldest lighthouse?", CHOICES), "Reef Point")
    assert q["question_format"] == "MCQ" and not held(q)
    assert q["question_text"] == "Which of these made-up places has the oldest lighthouse?"
    assert q["options"] == ["A) Gull Bay", "B) Reef Point", "C) Dune Cove", "D) Sand Isle"]
    assert q["answer"] == "Reef Point" and q["format_payload"]["correct_letter"] == "B"


def test_8_choices_on_their_own_slide():
    qs, _ = run(deck("Made-up quiz", "Which of these made-up places has the oldest lighthouse?", CHOICES, "Answer", "Dune Cove"))
    assert [(q["question_format"], q["answer"], held(q)) for q in qs] == [("MCQ", "Dune Cove", False)]


def test_a_list_that_does_not_hold_the_answer_is_not_choices():
    assert one(("Which made-up person links these places?", CHOICES), "Asha Example")["question_format"] == "STANDARD_QA"


def test_small_spelling_difference_still_names_the_choice():
    q = one(("Which of these is the made-up rule?", "First ten publicly named boats\nFirst fifty boats\nLast ten boats"),
            "First ten publically named boats")
    assert q["question_format"] == "MCQ" and q["answer"] == "First ten publicly named boats" and not held(q)


def test_22_27_lettered_parts_are_questions_not_choices():
    text = "A. On which made-up wall is this? B. What do the red marks show?"
    q = one("A. On which made-up wall is this?\nB. What do the red marks show?", "Harbour Wall\nHigh tides")
    assert q["question_format"] == "STANDARD_QA" and q["question_text"] == text and q["answer"] == "Harbour Wall, High tides"


# ------------------------------------------------------------------------------------ Arrange

ITEMS = {"A": "Avon", "B": "Brook", "C": "Cedar", "D": "Dover"}


def arrange_slide(n, order, title=None, values=None, names=None, labels="ABCD"):
    shapes = [at(box(title), 0, 0, 900)] if title else []
    for i, letter in enumerate(order):
        g = 10 + ord(letter)
        text = (names or ITEMS)[letter] + (f"\n{values[letter]}" if values else "")
        shapes += [at(box(labels["ABCD".index(letter)]), 100 + 220 * i, 200, 60, 40, 100 + g, g),
                   at(box(text), 60 + 220 * i, 400, 180, 60, 200 + g, g)]
    return slide(n, *shapes)


@pytest.mark.parametrize("labels", ["ABCD", "1234"])
def test_1_arrange_order_is_read_from_the_answer_slide(labels):
    q = quiz(arrange_slide(2, "ABCD", "Made-up towns (north to south)", labels=labels), arrange_slide(4, "CADB", labels=labels))
    assert q["question_format"] == "ARRANGE_ORDER" and not held(q)
    assert q["answer"] == "Cedar → Avon → Dover → Brook"
    assert q["format_payload"]["correct_order"] == [3, 1, 4, 2]
    assert q["question_text"] == "Made-up towns (north to south) Avon, Brook, Cedar, Dover"


def test_2_a_true_order_of_1_2_3_4_is_accepted():
    q = quiz(arrange_slide(2, "ABCD", "Made-up towns (north to south)"), arrange_slide(4, "ABCD"))
    assert q["answer"] == "Avon → Brook → Cedar → Dover"


def test_arrange_values_and_places_agree():
    q = quiz(arrange_slide(2, "ABCD", "Made-up towns by people (lowest to highest)"),
             arrange_slide(4, "DBAC", values={"A": "300", "B": "200", "C": "400", "D": "100"}))
    assert q["answer"] == "Dover → Brook → Avon → Cedar" and not held(q)


def test_18_arrange_slide_that_contradicts_its_title_is_held():
    q = quiz(arrange_slide(2, "ABCD", "Made-up towns by people (lowest to highest)"),
             arrange_slide(4, "CABD", values={"A": "300", "B": "200", "C": "400", "D": "100"}))
    assert held(q) and "does not follow the printed values" in " ".join(q["_ingest"]["reasons"])


def test_arrange_label_that_changes_its_item_is_held():
    swapped = {"A": "Brook", "B": "Avon", "C": "Cedar", "D": "Dover"}
    assert held(quiz(arrange_slide(2, "ABCD", "Made-up towns (north to south)"), arrange_slide(4, "CADB", names=swapped)))


# ------------------------------------------------------------------------------------ List It

def list_it(crossed=False):
    words = [f"Town {i}" for i in range(9)]
    opts = [at(box(w), 200 * (i % 3), 200 + 150 * (i // 3), 150, 50, 10 + i) for i, w in enumerate(words)]
    marks = [{**at(pic(f"m{i}"), 200 * (i % 3) + 50, 200 + 150 * (i // 3), 40, 40, 50 + i),
              "overlay_class": "cross" if i in (2, 5, 8) else "tick"} for i in range(9)]
    s = slide(2, at(box("Made-up towns by the sea"), 0, 0, 900), *opts, *marks)
    target = {i: i for i in range(9)}
    if crossed:
        target[0], target[2] = 2, 0
    s["interactive_animations"] = [{"cls": "entr", "trigger_id": 10 + i, "target_id": 50 + t, "order": i} for i, t in target.items()]
    return s


@pytest.mark.parametrize("crossed", [False, True])
def test_9_list_it_reads_the_mark_that_lies_on_the_option(crossed):
    q = run([slide(1, "Made-up quiz"), list_it(crossed)])[0][0]
    assert q["question_format"] == "LIST_IT" and not held(q)
    assert q["answer"] == "Town 0, Town 1, Town 3, Town 4, Town 6, Town 7"


# ------------------------------------------------------------------------------------ Three Clues

CLUES = ["It was built on a made-up rock.", "Its lamp was first lit in a storm.", "It gave Port Example its name."]


@pytest.mark.parametrize("labels", [["Clue 1: +20/-15", "Clue 2: +15/-10", "Clue 3: +10/-5"],
                                    ["Clue -1 (+20/-15 points)", "Clue -2 (+15/-10 points)", "Clue – 3 (+10/-5)"],
                                    ["Q.2 Clue – 1 +20/-15", "Q.2 Clue – 2 +15/-10", "Q.2 Clue – 3 +10/-5"]])
@pytest.mark.parametrize("divider", [True, False])
def test_17_three_clues_with_any_label(labels, divider):
    rows = list(zip(labels, CLUES)) + (["Answer"] if divider else []) + ["Beacon Rock"]
    qs, _ = run(deck("Made-up quiz", *rows))
    assert [(q["question_format"], q["answer"], held(q)) for q in qs] == [("THREE_CLUE", "Beacon Rock", False)]
    assert [(c["text"], c["correct"], c["wrong"]) for c in qs[0]["format_payload"]["clues"]] == [
        (CLUES[0], 20, -15), (CLUES[1], 15, -10), (CLUES[2], 10, -5)]


def test_12_game_instructions_in_front_are_not_clues():
    qs, _ = run(deck("Made-up quiz", "Pass the ball to another team. Do not throw it too hard.",
                     *zip(["Clue 1", "Clue 2", "Clue 3"], CLUES), "Answer", "Beacon Rock"))
    assert [c["text"] for c in qs[0]["format_payload"]["clues"]] == CLUES


def test_12_a_clue_that_is_only_a_picture_says_so():
    qs, _ = run(deck("Made-up quiz", ("Clue 1", pic("c1")), ("Clue 2", CLUES[1]), ("Clue 3", CLUES[2]), "Answer", "Beacon Rock"))
    assert qs[0]["question_text"].startswith("Clue 1: see the picture Clue 2:")


def test_two_clue_slides_are_held():
    qs, _ = run(deck("Made-up quiz", ("Clue 1", CLUES[0]), ("Clue 2", CLUES[1]), "Answer", "Beacon Rock"))
    assert held(qs[0])


# ------------------------------------------------------------------------------------ Image Reveal

def reveal(points, title="Identify this made-up lighthouse", effect=3):
    spots = [(500, 200), (700, 200), (500, 400), (700, 400)]
    boxes = [at(box(p), x, y, 200, 200, 20 + i) for i, (p, (x, y)) in enumerate(zip(points, spots))]
    s = slide(2, at(box(title), 0, 0, 900), at(pic("full"), 500, 200, 400, 400, 9), *boxes)
    s["animations"] = [{"cls": "exit", "preset": effect if i == 0 else 10, "target_id": 20 + k, "order": i}
                       for i, k in enumerate(sorted(range(4), key=lambda k: -int(points[k].split("/")[0])))]
    return s


@pytest.mark.parametrize("points", [["+5/0", "+20/-15", "+15/-10", "+10/-5"], ["+5", "+20", "+15", "+10"]])
def test_37_blocks_that_say_only_their_points(points):
    q = quiz(reveal(points), "Beacon Rock")
    assert q["question_format"] == "IMAGE_REVEAL" and not held(q)
    assert q["question_text"] == "Identify this made-up lighthouse" and q["question_images"] == ["/m/full"]
    steps = q["format_payload"]["reveal_steps"]
    assert [s["correct"] for s in steps] == [20, 15, 10, 5]
    assert [s["position"] for s in steps] == ["top-right", "bottom-left", "bottom-right", "top-left"]


def test_37_reveal_without_a_question_gets_one():
    q = quiz(reveal(["+5/0", "+20/-15", "+15/-10", "+10/-5"], title="7."), "Beacon Rock")
    assert q["question_text"] == "What is hidden in this picture?"


def test_points_in_a_text_are_not_blocks():
    assert one("Which made-up game gives +20/-15, +15/-10 and +10/-5 points?")["question_format"] == "STANDARD_QA"


# ------------------------------------------------------------------------------------ Long Visual Connect

def lvc_rows(theme_last=False):
    clues = [(pic("c1"),), ("Coat of arms of _____", pic("c2")), (pic("c3"),), (pic("c4"),)]
    answers = ["Gull Lamp", "Reef Lamp", "Dune Lamp", "Sand Lamp"]
    rows = ["Long Visual Connect", "4 pictures, all connected by a theme.", "+40/-20", clues[0], clues[1], "+20/-10", clues[2], clues[3],
            "Overall Answer?"]
    rows += [] if theme_last else ["Lighthouses"]
    for c, a in zip(clues, answers):
        rows += [c, a]
    return rows + (["Lighthouses"] if theme_last else [])


def test_35_long_visual_connect_without_numbers_is_one_question():
    qs, _ = run(deck("Made-up quiz", *lvc_rows(), "Thank you!"))
    assert [(q["question_format"], q["answer"], held(q)) for q in qs] == [("LVC", "Lighthouses", False)]
    sets = qs[0]["format_payload"]["sets"]
    assert [(s["points"], [c["answer"] for c in s["clues"]]) for s in sets] == [
        (40, ["Gull Lamp", "Reef Lamp"]), (20, ["Dune Lamp", "Sand Lamp"])]


def test_35_theme_shown_after_the_answers_is_held():
    qs, _ = run(deck("Made-up quiz", *lvc_rows(theme_last=True)))
    assert [(q["question_format"], q["answer"], held(q)) for q in qs] == [("LVC", "Lighthouses", True)]


def test_a_written_round_with_repeats_is_not_a_long_visual_connect():
    qs = [f"{LONG}, part {i}. Which made-up town was it?" for i in ("one", "two", "three")]
    rows = [f"{i}. {q}" for i, q in enumerate(qs, 1)] + ["Answers!"]
    for i, q in enumerate(qs, 1):
        rows += [f"{i}. {q}", f"Town {i}"]
    out, _ = run(deck("Made-up quiz", "Written Round", *rows))
    assert [q["question_format"] for q in out] == ["STANDARD_QA"] * 3


def test_clip_question_after_a_connect_round_is_not_a_connect():
    qs, _ = run(deck("Made-up quiz", "ROUND 2\nConnect", ("1. Connect", *[pic(f"p{i}") for i in range(4)]), "Answer", "Lamps",
                     ("Which made-up song is this step from?", pic("clip", "video")), "Answer", "Sea Song"))
    assert [q["question_format"] for q in qs] == ["CONNECT", "STANDARD_QA"]


def test_arrange_items_called_a_b_c_d_are_not_labels():
    names = {c: c for c in "ABCD"}
    q = quiz(arrange_slide(2, "ABCD", "Arrange these made-up boats from first to last", names=names, labels="1234"),
             arrange_slide(4, "CADB", names=names, labels="1234"))
    assert q["question_format"] == "ARRANGE_ORDER" and q["answer"] == "C → A → D → B"
