"""Faults found when 8 new decks were read and checked by hand (31 Dec 2026). All wording and pictures are made up."""
import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from backend.app.services.connect_text import is_connect_clue_text
from backend.app.services.ingestion.anomaly_rules import anomaly_codes, repeated_in_deck
from backend.app.services.ingestion.question_extractor import QuestionExtractor
from test_answer_finder import LONG, box, deck, held, pic, run, slide
from test_import_pictures import parse, picture  # noqa: F401  (fixture)

IN = 914400


def at(shape, x, y, w=2.0, h=1.0, **extra):
    """The shape at a place on the slide, in inches."""
    return {**shape, "x": int(x * IN), "y": int(y * IN), "w": int(w * IN), "h": int(h * IN), **extra}


ASKS = ["Which made-up town has the oldest lighthouse?", "Who wrote the made-up Harbour Diaries?", "Name the metal used in the made-up bell."]
GIVEN = ["Avon Town", "Asha Example", "Tin"]
numbered = lambda texts: "\n".join(f"{i}. {t}" for i, t in enumerate(texts, 1))


# ------------------------------------------------------------------------------------ 1: Rapid Fire

@pytest.mark.parametrize("asked", [(numbered(ASKS),), tuple(f"{i}. {t}" for i, t in enumerate(ASKS, 1))])
def test_1_numbered_questions_on_one_slide_are_separate_questions(asked):
    answers = [at(box(f"{i}. {a}"), 4 * i, 5, sid=i) for i, a in enumerate(GIVEN, 1)]
    pics = [at(pic(f"a{i}"), 4 * i, 3) for i in (1, 2, 3)]
    qs, ex = run(deck("Made-up quiz", "Questions\nFor Team 6", asked, "Answer", (*answers, *pics)))
    assert [(q["question_text"], q["answer"]) for q in qs] == list(zip(ASKS, GIVEN))
    assert [q["answer_images"] for q in qs] == [["/m/a1"], ["/m/a2"], ["/m/a3"]]
    assert not any(held(q) for q in qs) and {q["source_slide_range"] for q in qs} == {"Slide 3-5"}


def test_1_answers_that_are_numbers_are_paired_too():
    qs, _ = run(deck("Made-up quiz", numbered(ASKS), "Answer", "1. 1978\n2. 24\n3. 7.5 kg"))
    assert [q["answer"] for q in qs] == ["1978", "24", "7.5 kg"]


def test_1_pictures_that_belong_to_no_single_number_hold_the_questions():
    qs, _ = run(deck("Made-up quiz", (numbered(ASKS), pic("p")), "Answer", numbered(GIVEN)))
    assert len(qs) == 3 and all(held(q) for q in qs)


@pytest.mark.parametrize("question,answer", [
    ("Which of these is a made-up harbour town?\n1. Avon Town by the sea\n2. Brook Town by the hill", "1. Avon Town by the sea"),       # choices
    ("A made-up keeper kept two famous things in the tower. Name both of them.\n1. What did he read each night?\n2. What did he ring?",
     "1. A diary\n2. A bell"),                                                                                     # one question in parts
    (numbered(ASKS), "1. Avon Town\n2. Asha Example"),                                                             # numbers differ
])
def test_1_other_numbered_slides_are_not_split(question, answer):
    assert len(run(deck("Made-up quiz", question, "Answer", answer))[0]) == 1


@pytest.mark.parametrize("text", ["Questions\nFor Team 6", "Example question for audience", "Let’s test Buzzers", "Let us test the buzzers?",
                                  "Let’s look at an example!", "Let’s look at an example!\nAudience Question"])
def test_1_9_announcements_are_not_part_of_a_question(text):
    qs, _ = run(deck("Made-up quiz", text, "_ _ _ _\nB+3\nM+2", "Answer", "Moss"))
    assert len(qs) == 1 and qs[0]["source_slide_range"] == "Slide 3-5" and "uestion" not in qs[0]["question_text"]


# ------------------------------------------------------------------------------------ 2: only bold marks the right choice

STEM = "In which made-up year was the harbour bell first rung by the keeper?"


def choices(bold=None, letters=False):
    rows = [f"{'ABC'[i]}. {y}" if letters else y for i, y in enumerate(("1978", "1980", "1985"))]
    return {**box("\n".join([STEM, "", *rows])), **({"bold_lines": [rows[bold]]} if bold is not None else {})}


@pytest.mark.parametrize("letters", [False, True])
def test_2_bold_choice_is_the_answer(letters):
    q = run(deck("Made-up quiz", ("1.", choices(None, letters)), "Answer", ("1.", choices(1, letters))))[0][0]
    assert (q["question_format"], q["question_text"], q["answer"], held(q)) == ("MCQ", STEM, "1980", False)
    assert q["options"] == ["A) 1978", "B) 1980", "C) 1985"] and q["format_payload"]["correct_letter"] == "B"


def test_2_a_choice_that_was_bold_before_tells_nothing():
    q = run(deck("Made-up quiz", (choices(1),), "Answer", (choices(1),)))[0][0]
    assert q["answer"] != "1980"


def test_2_bold_lines_are_read_from_the_file(parse):  # noqa: F811
    prs = Presentation()
    frame = prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_textbox(0, 0, Inches(5), Inches(3)).text_frame
    for i, runs in enumerate([[("Which ", False), ("year", True), ("?", False)], [("A. ", False), ("1978", True)], [("B. 1980", False)]]):
        p = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        for text, bold in runs:
            r = p.add_run()
            r.text, r.font.bold = text, bold or None
    assert parse(prs)[0][0]["shapes"][0]["bold_lines"] == ["A. 1978"]


# ------------------------------------------------------------------------------------ 3, 8: Connect

def connect(*shapes, title="Connect", answer="Lighthouses"):
    pics = [at(pic(f"c{i}"), 3 * i, 0.5) for i in range(4)]
    return run(deck("Made-up quiz", (at(box(title), 5, 3), *pics, *shapes), "Answer", answer))[0][0]


def test_3_x_connect_is_a_connect():
    q = connect(title="x. Connect")
    assert q["question_format"] == "CONNECT" and q["question_text"] == "What connects these?" and len(q["format_payload"]["items"]) == 4


@pytest.mark.parametrize("title", ["Connect to a harbour", "*13. Connect to a harbour"])
def test_8_what_to_connect_to_is_kept(title):
    q = connect(title=title)
    assert q["question_format"] == "CONNECT" and q["format_payload"]["text_hint"] == q["question_text"] == "Connect to a harbour"


def test_8_a_number_in_a_box_is_a_clue_and_a_question_number_is_not():
    q = connect(at({**box("6453"), "name": "Rectangle 8"}, 5, 5, 1.5, 1.1), at({**box("7"), "name": "TextBox 2"}, 0, 0, 0.5, 0.5))
    assert q["format_payload"]["text_hint"] == "6453" and q["question_text"] == "What connects these? 6453" and not held(q)


def test_8_a_clue_with_a_gap_is_kept():
    assert is_connect_clue_text("1st – Avon 24th - ?")
    assert not is_connect_clue_text("What connects these?") and not is_connect_clue_text("3. Connect") and not is_connect_clue_text("x. Connect")


def test_8_drawn_clues_hold_the_question():
    frame = at({**box(""), "name": "Rounded Rectangle 2"}, 1.8, 1.9, 9.7, 3.6)
    oval = at({**box(""), "name": "Oval 1"}, 5.6, 5, 2.1, 2.1)
    patch = at({**box(""), "name": "Rectangle 5"}, 0.2, 0.7, 1.3, 0.4)          # hides a caption on the first picture
    assert not held(connect(frame, patch)) and held(connect(frame, oval))


# ------------------------------------------------------------------------------------ 4, 5: Image Reveal

def reveal(title, labels, picture_at=(5.5, 2, 4.8, 4.2)):
    spots = [(5.5, 2), (7.9, 2), (5.5, 4.1), (7.9, 4.1)]
    covers = [at({**box(t), "name": f"Rectangle {i}"}, *spots[i], 2.4, 2.1, id=50 + i) for i, t in enumerate(labels)]
    return (at(pic("full"), *picture_at), *covers, at(box(title), 1, 0.5))


@pytest.mark.parametrize("labels,points", [
    (["3: +10", "4: +5", "1: +20", "2: +15"], [(20, None, "bottom-left"), (15, None, "bottom-right"), (10, None, "top-left"), (5, None, "top-right")]),
    (["+20/-15", "+15/-10", "+10/-5", "+5/0"], [(20, -15, "top-left"), (15, -10, "top-right"), (10, -5, "bottom-left"), (5, 0, "bottom-right")])])
def test_4_covers_with_points_are_an_image_reveal(labels, points):
    q = run(deck("Made-up quiz", reveal("4. From the world of sports", labels), "Answer", "Asha Example"))[0][0]
    assert q["question_format"] == "IMAGE_REVEAL" and q["question_text"] == "From the world of sports" and not held(q)
    assert [(s["correct"], s.get("wrong"), s["position"]) for s in q["format_payload"]["reveal_steps"]] == points


def test_4_covers_wider_than_the_picture():
    q = run(deck("Made-up quiz", reveal("A made-up keeper", ["+20/-15", "+15/-10", "+10/-5", "+5/0"], (6.6, 2.2, 2.6, 3.8)), "Answer", "Asha"))[0][0]
    assert q["question_format"] == "IMAGE_REVEAL"


@pytest.mark.parametrize("text,kept", [("From the world of sports", "From the world of sports"),
                                       ("Which made-up town is this? SPORTS", "Which made-up town is this?"),
                                       ("Which made-up town is this? 7. Sports", "Which made-up town is this?")])
def test_4_last_word_is_cut_only_when_it_is_a_label(text, kept):
    assert QuestionExtractor()._parse_question_and_options(text)[0] == kept


def test_5_reveal_answered_by_the_next_slide():
    covers = ["3: +10", "4: +5", "1: +20", "2: +15"]
    qs, _ = run(deck("Made-up quiz", reveal("2. From a made-up school", covers), ("Asha / Ravi", pic("full")), "Team 4",
                     q_text := f"{LONG}. Which town was it?", "Answer", "Avon"))
    assert [(q["question_text"], q["answer"], held(q)) for q in qs] == [("From a made-up school", "Asha / Ravi", False), (q_text, "Avon", False)]


# ------------------------------------------------------------------------------------ 6: answer in front of the question

def test_6_answer_slide_in_front_of_the_question():
    q = run(deck("Made-up quiz", ("Asha Example", pic("face")), "Answer", ("4. Identify the made-up person behind this voice", pic("voice", "audio"))))[0][0]
    assert (q["question_text"], q["answer"]) == ("Identify the made-up person behind this voice", "Asha Example")
    assert (q["question_audio"], q["question_images"], q["answer_images"]) == (["/m/voice"], [], ["/m/face"])
    assert q["source_slide_range"] == "Slide 2-4"


def test_6_a_short_prompt_with_a_normal_answer_is_not_turned_round():
    q = run(deck("Made-up quiz", ("Red Tower, Port Example", pic("p")), "Answer", "Asha Example"))[0][0]
    assert "Red Tower" in q["question_text"] and q["answer"] == "Asha Example"


# ------------------------------------------------------------------------------------ 7: pictures

def flat(tmp_path, name, colour, size=(225, 225), mark=None):
    im = Image.new("RGB", size, colour)
    if mark:
        im.paste(mark, (90, 40, 130, 190))
    im.save(tmp_path / name)
    return str(tmp_path / name)


def test_7_small_flat_pictures_are_kept_and_spacers_are_not(parse, tmp_path):  # noqa: F811
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[6])
    logo, block = flat(tmp_path, "logo.png", (90, 30, 160), mark=(255, 255, 255)), flat(tmp_path, "block.png", (255, 165, 0))
    white = flat(tmp_path, "white.png", (255, 255, 255))
    for i, (path, w) in enumerate([(logo, 2), (block, 1), (white, 2)]):
        s.shapes.add_picture(path, Inches(3 * i), Inches(1), Inches(w), Inches(w))
    tiny = prs.slides.add_slide(prs.slide_layouts[6])
    tiny.shapes.add_picture(logo, 0, 0, Inches(0.3), Inches(0.3))
    slides, _ = parse(prs)
    assert [bool(x["media_url"]) for x in slides[0]["shapes"]] == [True, True, False]


def test_7_picture_with_an_odd_file_name(parse, tmp_path):  # noqa: F811
    from pptx.opc.packuri import PackURI
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[6])
    shape = s.shapes.add_picture(picture(tmp_path), 0, 0, Inches(3), Inches(3))
    s.part.related_part(shape._element.blip_rId).partname = PackURI("/ppt/media/image1.org&utm_campaign=parser")
    slides, media = parse(prs)
    assert slides[0]["shapes"][0]["media_url"].endswith("/image1.jpg") and (media / "image1.jpg").exists()


@pytest.mark.parametrize("size,alt,flagged", [(3, "Made-up logo", True), (1, "Made-up logo", False), (2.6, "Video camera with solid fill", False)])
def test_7_svg_only_picture_is_reported(parse, tmp_path, size, alt, flagged):  # noqa: F811
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[6])
    el = s.shapes.add_picture(picture(tmp_path), 0, 0, Inches(size), Inches(size))._element
    blip = next(el.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}blip"))
    r = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
    rid = blip.attrib.pop(r)
    blip.makeelement("{http://schemas.microsoft.com/office/drawing/2016/SVG/main}svgBlip", {r: rid})
    from lxml import etree
    etree.SubElement(blip, "{http://schemas.microsoft.com/office/drawing/2016/SVG/main}svgBlip").set(r, rid)
    el.nvPicPr.cNvPr.set("descr", alt)
    assert bool(parse(prs)[0][0]["shapes"][0].get("unreadable_picture")) is flagged


def test_7_question_with_an_unreadable_picture_is_held():
    q = f"{LONG}. Which town was it?"
    assert held(run(deck("Made-up quiz", (q, {**pic("x"), "media_url": None, "unreadable_picture": True}), "Answer", "Avon"))[0][0])


# ------------------------------------------------------------------------------------ letter sums, List It marks

def test_letter_sums_follow_the_pictures():
    labels = [at(box(t), x, 5.5) for t, x in (("B+3", 4), ("M+2", 7), ("O-1", 1), ("C-1", 10))]
    q = run(deck("Made-up quiz", ("_ _ _ _", *labels), "Answer", "Moss"))[0][0]
    assert q["question_text"].endswith("O-1 B+3 M+2 C-1")


def test_ticks_and_crosses_are_not_pictures_of_a_list_it_question():
    options = [at(box(f"Town {i}"), 1 + 3 * (i % 3), 2 + i // 3, id=10 + i) for i in range(9)]
    marks = [at({**pic("tick" if i < 6 else "cross"), "overlay_class": "tick" if i < 6 else "cross"}, 1 + 3 * (i % 3), 2 + i // 3, id=30 + i)
             for i in range(9)]
    s = slide(2, box("Made-up harbour towns", 10), *options, *marks)
    s["interactive_animations"] = [{"cls": "entr", "trigger_id": 10 + i, "target_id": 30 + i, "order": i} for i in range(9)]
    q = run([slide(1, "Made-up quiz"), s])[0][0]
    assert q["question_format"] == "LIST_IT" and q["answer"].count(",") == 5 and q["question_images"] == []


# ------------------------------------------------------------------------------------ 10: held for no reason

def test_10_a_short_title_may_end_in_dots():
    row = lambda a: {"question_text": "Identify this made-up song from its tune.", "answer": a, "question_format": "STANDARD_QA"}
    assert "TRUNCATED_TEXT" not in anomaly_codes(row("La la la…"))
    assert "TRUNCATED_TEXT" in anomaly_codes(row("The keeper wrote a long diary about the storms and the ships that…"))


def test_10_one_wording_for_two_videos_is_two_questions():
    ask = "Which made-up idea is being explained in this short video?"
    rows = [{"question_text": ask, "answer": a, "question_videos": [v]} for a, v in (("Tides", "/m/1"), ("Fog", "/m/2"))]
    assert repeated_in_deck(rows) == []
    assert repeated_in_deck([{**r, "question_videos": ["/m/1"]} for r in rows]) == [0, 1]          # same clip, two answers: wrong
    survey = [{**r, "question_text": "How easy was it for you to answer this made-up question today"} for r in rows]
    assert repeated_in_deck(survey) == [0, 1]


def test_10_a_short_answer_that_stops_mid_phrase_is_still_held():
    assert "TRUNCATED_TEXT" in anomaly_codes({"question_text": "Who said this in the made-up play?", "answer": "It was the…", "question_format": "STANDARD_QA"})


def test_2_choices_after_a_question_that_ends_in_a_full_stop():
    text = "This made-up keeper built three towers by the harbour. Identify the keeper.\nAsha Example\nRavi Example\nMeera Example"
    q = run(deck("Made-up quiz", ("5.", box(text)), "Answer", ("5.", {**box(text), "bold_lines": ["Meera Example"]})))[0][0]
    assert (q["question_format"], q["answer"], len(q["options"]), held(q)) == ("MCQ", "Meera Example", 3, False)
