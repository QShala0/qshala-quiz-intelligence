"""Wave 11 (P1-7): clip videos embedded the way PowerPoint writes them.

PowerPoint stores an embedded clip as a picture shape whose <a:videoFile r:link> points at an EXTERNAL "video"
relationship with the literal target "NULL", while the real file hangs off <p14:media r:embed>. Decks ingested
before 23 Dec 2026 lost these clips (the shape was read as a still poster). These tests pin that the parser now
keeps the real clip, never emits a bogus "NULL" clip, and that the question gets the clip on its question side.
"""
import io
import zipfile

import pytest

from backend.app.services.ingestion.pptx_parser import PPTXParser, is_external_video_url

_P14 = "http://schemas.microsoft.com/office/powerpoint/2010/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


@pytest.mark.parametrize("target,rel_type,expected", [
    ("NULL", f"{_REL}/video", False),
    ("", f"{_REL}/video", False),
    ("file:///C:/clips/ad.mp4", f"{_REL}/video", False),
    ("../media/media3.mp4", f"{_REL}/video", False),
    ("https://www.youtube.com/watch?v=abc", f"{_REL}/hyperlink", True),
    ("https://youtu.be/abc", "", True),
    ("https://vimeo.com/123", f"{_REL}/hyperlink", True),
    ("https://example.com/clip.mp4", f"{_REL}/video", True),
    ("https://example.com/page", f"{_REL}/hyperlink", False),
])
def test_is_external_video_url(target, rel_type, expected):
    assert is_external_video_url(target, rel_type) is expected


def _png_bytes(size=120):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (size, size), (200, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _powerpoint_style_clip_deck(path):
    """Three slides: question with an embedded clip (r:link -> external NULL, p14:media r:embed -> mp4),
    an "Answer" divider, and the answer."""
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    blank = prs.slide_layouts[6]
    s1 = prs.slides.add_slide(blank)
    s1.shapes.add_textbox(Inches(0.5), Inches(0.3), Inches(9), Inches(1)).text = \
        "4. Which bank, that has a chatbot named SOnA, came out with this ad?"
    poster = io.BytesIO(_png_bytes())
    s1.shapes.add_picture(poster, Inches(2), Inches(2), Inches(4), Inches(3))
    s2 = prs.slides.add_slide(blank)
    s2.shapes.add_textbox(Inches(3), Inches(3), Inches(3), Inches(1)).text = "ANSWER"
    s3 = prs.slides.add_slide(blank)
    s3.shapes.add_textbox(Inches(3), Inches(3), Inches(4), Inches(1)).text = "South Indian Bank"
    prs.save(path)

    with zipfile.ZipFile(path) as zin:
        entries = {n: zin.read(n) for n in zin.namelist()}
    rels_key = "ppt/slides/_rels/slide1.xml.rels"
    entries[rels_key] = entries[rels_key].decode().replace("</Relationships>", (
        f'<Relationship Id="rId90" Type="http://schemas.microsoft.com/office/2007/relationships/media" Target="../media/media42.mp4"/>'
        f'<Relationship Id="rId91" Type="{_REL}/video" Target="NULL" TargetMode="External"/>'
        "</Relationships>")).encode()
    slide_xml = entries["ppt/slides/slide1.xml"].decode()
    pic_start = slide_xml.index("<p:pic>")
    nvpr = slide_xml.index("<p:nvPr/>", pic_start)
    slide_xml = slide_xml[:nvpr] + (
        '<p:nvPr><a:videoFile r:link="rId91"/><p:extLst><p:ext uri="{DAA4B4D4-6D96-4645-8D3D-8E5D9CEC1A8A}">'
        f'<p14:media xmlns:p14="{_P14}" r:embed="rId90"/></p:ext></p:extLst></p:nvPr>'
    ) + slide_xml[nvpr + len("<p:nvPr/>"):]
    entries["ppt/slides/slide1.xml"] = slide_xml.encode()
    ct = entries["[Content_Types].xml"].decode()
    if 'Extension="mp4"' not in ct:
        entries["[Content_Types].xml"] = ct.replace("</Types>", '<Default Extension="mp4" ContentType="video/mp4"/></Types>').encode()
    entries["ppt/media/media42.mp4"] = b"\x00\x00\x00\x18ftypmp42" + b"7" * 8192
    with zipfile.ZipFile(path, "w") as zout:
        for n, data in entries.items():
            zout.writestr(n, data)


@pytest.fixture
def clip_deck(tmp_path, monkeypatch):
    path = tmp_path / "clip_deck.pptx"
    _powerpoint_style_clip_deck(path)
    stored = []

    def _store(self, zip_name, wanted):     # no disk, no R2: record what would be stored
        stored.append(zip_name)
        return wanted, f"/stub/{wanted}", None

    monkeypatch.setattr(PPTXParser, "_store_media", _store)
    return path, stored


def test_null_video_link_is_not_a_clip_and_real_clip_is_kept(clip_deck):
    path, _stored = clip_deck
    slides = PPTXParser(str(path), "doc-wave11", write_to_disk=False).parse()
    q = slides[0]
    assert "NULL" not in q["video_paths"]
    assert all((v.get("rel_url") or "") != "NULL" for v in q["video_items"])
    assert q["video_paths"] == ["/stub/media42.mp4"]
    media = [sh for sh in q["shapes"] if sh.get("type") == "MEDIA"]
    assert media and media[0].get("zip_name") == "ppt/media/media42.mp4"
    assert not media[0].get("external_url")


def test_question_gets_clip_on_question_side(clip_deck):
    from backend.app.services.ingestion.question_extractor import QuestionExtractor
    from backend.app.services.ingestion.slide_classifier import SlideClassifier

    path, _stored = clip_deck
    slides = PPTXParser(str(path), "doc-wave11", write_to_disk=False).parse()
    for s, t in zip(slides, SlideClassifier().classify_deck(slides)):
        s["slide_type"] = t
    qs = QuestionExtractor().extract_from_slides(slides, doc_title="Wave 11 clip deck", doc_year=2026)
    bank = [q for q in qs if "south indian bank" in (q.get("answer") or "").lower()]
    assert bank, [(q.get("question_text"), q.get("answer")) for q in qs]
    q = bank[0]
    assert q["question_videos"] == ["/stub/media42.mp4"]
    assert "/stub/media42.mp4" in q["video_refs"]
    assert "NULL" not in (q.get("video_refs") or [])
    assert not (q.get("answer_videos") or [])


# ------------------------------------------------------------------ remediate_wave11.propose (pure rules)

from backend.scripts.remediate_wave11 import propose  # noqa: E402

BASE = "https://r2.example/slides/doc/media"


def _v(file, nslides=1, r2=True):
    return {"file": file, "nslides": nslides, "r2": r2, "mb": 1.0}


def test_propose_question_and_answer_side_split():
    scan = [{"pos": 44, "vids": [_v("media16.mp4", 2)]}, {"pos": 45, "vids": []},
            {"pos": 46, "vids": [_v("media16.mp4", 2)]}]
    p = propose("Slide 44-46", {44: "QUESTION", 45: "ANSWER_TRANSITION", 46: "ANSWER"}, scan, BASE)
    assert p["status"] == "recoverable"
    assert p["question_videos"] == [f"{BASE}/media16.mp4"]
    assert p["answer_videos"] == [f"{BASE}/media16.mp4"]
    assert p["video_refs"] == [f"{BASE}/media16.mp4"]


def test_propose_skips_furniture_timer_and_unstored_clips():
    scan = [{"pos": 10, "vids": [_v("media2.mp4", 10), _v("timer_60s.mp4"), _v("media9.mp4", r2=False)]},
            {"pos": 11, "vids": []}, {"pos": 12, "vids": []}]
    p = propose("Slide 10-12", {10: "QUESTION", 11: "ANSWER_TRANSITION", 12: "ANSWER"}, scan, BASE)
    assert p["status"] == "clip_not_in_r2"
    assert p["question_videos"] == [] and p["not_in_r2"] == ["media9.mp4"]
    assert p["skipped_furniture"] == ["media2.mp4", "timer_60s.mp4"]


def test_propose_answer_side_only_and_no_clip():
    scan = [{"pos": 1, "vids": []}, {"pos": 2, "vids": []}, {"pos": 3, "vids": [_v("media1.mp4")]}]
    types = {1: "QUESTION", 2: "ANSWER_TRANSITION", 3: "ANSWER"}
    assert propose("Slide 1-3", types, scan, BASE)["status"] == "answer_side_only"
    assert propose("Slide 1-2", {1: "QUESTION", 2: "ANSWER"}, scan[:2], BASE)["status"] == "no_clip_in_source"


def test_propose_refuses_wide_or_broken_ranges():
    assert propose("Slide 3-12", {}, [], BASE)["status"] == "range_too_wide_needs_person"
    assert propose("Slide 9-3", {}, [], BASE)["status"] == "bad_range"
    assert propose("", {}, [], BASE)["status"] == "no_range"
