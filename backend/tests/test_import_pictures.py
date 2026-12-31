"""Import stage D: which pictures and clips belong to a question, cut pictures, and words inside diagrams.

All wording and pictures are made up. The numbers in the test names are the causes in docs/IMPORT_FAULT_CAUSES.md."""
from pathlib import Path

import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from backend.app.services.ingestion.pptx_parser import PPTXParser
from backend.app.services.ingestion.slide_roles import is_timer_shape, noise_media
from test_answer_finder import LONG, deck, one, pic, run


def q(i):
    return f"{LONG}, part {i}. Which made-up town was it?"


# ------------------------------------------------------------------------------------ 3: used often is not decoration

def test_3_picture_shown_three_times_in_one_question_is_kept():
    qs, _ = run(deck("Made-up quiz", (q(1), pic("p1")), (pic("p1"),), "Answer", ("Avon Town", pic("p1"))))
    assert qs[0]["question_images"] == ["/m/p1"] and qs[0]["answer"] == "Avon Town"


def test_3_picture_used_in_two_questions_is_kept_in_both():
    qs, _ = run(deck("Made-up quiz", (q(1), pic("p")), "Answer", ("Avon", pic("p")), (q(2), pic("p")), "Answer", ("Brook", pic("p"))))
    assert [x["question_images"] for x in qs] == [["/m/p"], ["/m/p"]]


def test_logo_on_every_question_is_decoration():
    rows = []
    for i in range(1, 5):
        rows += [(q(i), pic("logo"), pic(f"p{i}")), "Answer", f"Town {i}"]
    slides = deck("Made-up quiz", *rows)
    assert noise_media(slides) == {"logo"}
    assert [x["question_images"] for x in run(slides)[0]] == [[f"/m/p{i}"] for i in range(1, 5)]


def test_logo_in_a_deck_without_answer_slides_is_decoration():
    rows = []
    for i in range(1, 9):
        rows += [(q(i), pic("logo")), (f"Town {i}", pic("logo"))]
    assert noise_media(deck("Made-up quiz", *rows)) == {"logo"}


def test_art_on_the_answer_slides_is_decoration():
    rows = []
    for i in range(1, 4):
        rows += [q(i), ("Answer", pic("drum")), f"Town {i}"]
    assert noise_media(deck("Made-up quiz", *rows)) == {"drum"}


def test_written_round_shows_its_pictures_twice_and_keeps_them():
    rows = [(f"{i}. {q(i)}", pic(f"p{i}")) for i in (1, 2, 3)] + ["Answers!"]
    for i in (1, 2, 3):
        rows += [(f"{i}. {q(i)}", pic(f"p{i}")), (f"Town {i}", pic(f"p{i}"))]
    assert [x["question_images"] for x in run(deck("Made-up quiz", *rows))[0]] == [["/m/p1"], ["/m/p2"], ["/m/p3"]]


# ------------------------------------------------------------------------------------ 26: media from other slides, timers

@pytest.mark.parametrize("name,timer", [("Timer 1min 1", True), ("QT 2 mins timer", True), ("COUNTDOWN TIMER", True),
                                        ("90 Seconds Timer Countdown", True), ("Old timepiece", False), ("Picture 4", False)])
def test_26_timers_by_any_name(name, timer):
    assert is_timer_shape({"name": name}) is timer


def test_26_heading_slide_picture_is_not_the_questions():
    qs, _ = run(deck("Made-up quiz", ("Travel trends", pic("banner")), (q(1), pic("p1")), "Answer", "Avon Town"))
    assert qs[0]["question_images"] == ["/m/p1"]
    qs, _ = run(deck("Made-up quiz", ("Travel trends", pic("banner")), q(1), "Answer", "Avon Town"))
    assert qs[0]["question_images"] == ["/m/banner"]            # nothing else to show: better kept than lost


def test_26_recorded_narration_is_not_a_clue():
    voice = {**pic("v", "audio"), "name": "Audio 12", "w": 400000, "h": 400000}
    song = {**pic("s", "audio"), "name": "Audio 12", "w": 1800000, "h": 1800000}
    assert one((q(1), voice))["question_audio"] == []
    assert one((q(1), song))["question_audio"] == ["/m/s"]


def test_picture_squeezed_to_nothing_is_not_shown():
    flat = {**pic("flat"), "w": 3000000, "h": 1000}
    assert one((q(1), flat, {**pic("p1"), "w": 3000000, "h": 2000000}))["question_images"] == ["/m/p1"]


def test_parts_of_one_question_are_told_apart():
    qs, _ = run(deck("Made-up quiz", ("3a.", q(1), pic("a")), ("3b.", q(2), pic("b")), "Answer", "Brook"))
    assert [x["question_images"] for x in qs if x["answer"] == "Brook"] == [["/m/b"]]


# ------------------------------------------------------------------------------------ 13, 28: pictures cut on the slide

@pytest.fixture
def parse(tmp_path):
    def go(prs):
        path = tmp_path / "deck.pptx"
        prs.save(path)
        p = PPTXParser(str(path), "made-up", write_to_disk=True)
        p.output_media_dir, p.frontend_media_dir = tmp_path / "media", tmp_path / "none"
        p.output_media_dir.mkdir(exist_ok=True)
        return p.parse(), p.output_media_dir
    return go


def picture(tmp_path, name="photo.jpg", size=(400, 300)):
    im = Image.effect_noise(size, 90).convert("RGB")
    im.paste((255, 0, 0), (0, size[1] * 3 // 4, size[0], size[1]))          # the caption that gives the answer away
    im.save(tmp_path / name)
    return str(tmp_path / name)


def test_28_picture_is_stored_as_the_slide_shows_it(parse, tmp_path):
    prs = Presentation()
    s1, s2 = (prs.slides.add_slide(prs.slide_layouts[6]) for _ in range(2))
    path = picture(tmp_path)
    s1.shapes.add_picture(path, Inches(1), Inches(1), Inches(4), Inches(2.25)).crop_bottom = 0.25
    s2.shapes.add_picture(path, Inches(1), Inches(1), Inches(4), Inches(3))
    slides, media = parse(prs)
    shown, whole = ([x["media_url"] for x in s["shapes"] if x["type"] == "PICTURE"][0] for s in slides)
    assert shown != whole
    with Image.open(media / Path(shown).name) as im:
        assert im.size == (400, 225)
        r, g, b = im.convert("RGB").getpixel((200, 220))
        assert not (r > 200 and g < 60 and b < 60)
    with Image.open(media / Path(whole).name) as im:
        assert im.size == (400, 300)
    assert slides[0]["image_paths"] == [shown] and slides[1]["image_paths"] == [whole]


def test_28_a_hairline_cut_keeps_the_original(parse, tmp_path):
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[6])
    s.shapes.add_picture(picture(tmp_path), Inches(1), Inches(1), Inches(4), Inches(3)).crop_top = 0.01
    slides, media = parse(prs)
    assert [f.name for f in media.iterdir()] == [Path(slides[0]["image_paths"][0]).name]
    assert "_cut" not in slides[0]["image_paths"][0]


# ------------------------------------------------------------------------------------ 36: words inside a diagram

def test_36_words_in_a_diagram_are_read(parse):
    from lxml import etree
    from pptx.opc.package import Part
    from pptx.opc.packuri import PackURI
    a, d = "http://schemas.openxmlformats.org/drawingml/2006/main", "http://schemas.openxmlformats.org/drawingml/2006/diagram"
    r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pts = "".join(f'<d:pt modelId="{i}"{t}><d:t><a:p><a:r><a:t>{w}</a:t></a:r></a:p></d:t></d:pt>'
                  for i, (w, t) in enumerate([("Built on a made-up rock", ""), ("Lit in a storm", ""), ("layout only", ' type="pres"')]))
    blob = f'<d:dataModel xmlns:d="{d}" xmlns:a="{a}"><d:ptLst>{pts}</d:ptLst></d:dataModel>'.encode()
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[6])
    part = Part(PackURI("/ppt/diagrams/data1.xml"), "application/vnd.openxmlformats-officedocument.drawingml.diagramData+xml", prs.part.package, blob)
    rid = s.part.relate_to(part, r + "/diagramData")
    s.shapes._spTree.append(etree.fromstring(
        f'<p:graphicFrame xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="{a}" xmlns:r="{r}">'
        '<p:nvGraphicFramePr><p:cNvPr id="9" name="Diagram 8"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>'
        '<p:xfrm><a:off x="914400" y="914400"/><a:ext cx="4000000" cy="2000000"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="{d}"><d:relIds xmlns:d="{d}" r:dm="{rid}" r:lo="{rid}" r:qs="{rid}" r:cs="{rid}"/>'
        '</a:graphicData></a:graphic></p:graphicFrame>'))
    slides, _ = parse(prs)
    assert "Built on a made-up rock" in slides[0]["extracted_text"] and "Lit in a storm" in slides[0]["extracted_text"]
    assert "layout only" not in slides[0]["extracted_text"]
    assert [x["text"] for x in slides[0]["shapes"] if x.get("diagram")] == ["Built on a made-up rock\nLit in a storm"]


def test_36_word_card_in_front_of_a_question_is_not_part_of_it():
    from test_answer_finder import box
    card = {**box("Avon\nBrook\nCedar\nDover\nElm\nFjord\nGrove\nHeath\nIsle\nJetty\nKey\nLagoon\nMoor\nConnect"), "diagram": True}
    qs, _ = run(deck("Made-up quiz", (card,), q(1), "Answer", "Avon Town"))
    assert [(x["question_text"], x["answer"]) for x in qs] == [(q(1), "Avon Town")]
    qs, _ = run(deck("Made-up quiz", ("1.", card), ("1.", q(1)), "Answer", "Avon Town"))
    assert [(x["question_text"], x["answer"]) for x in qs] == [(q(1), "Avon Town")]
    qs, _ = run(deck("Made-up quiz", (card,), "Answer", "Fjord"))
    assert qs[0]["answer"] == "Fjord" and "Lagoon" in qs[0]["question_text"]
