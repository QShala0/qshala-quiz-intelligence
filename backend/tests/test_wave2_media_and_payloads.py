"""Tests for Wave 2: clue video recovery, decorative logo filtering, format payload parity, ARRANGE_ORDER, and labels."""
from types import SimpleNamespace
from unittest.mock import MagicMock

from backend.app.services.export.format_slides import export_format_of
from backend.app.services.ingestion.format_extractors import Ctx, extract_arrange, with_shapes
from backend.app.services.ingestion.slide_roles import DeckAnalysis, Unit
from backend.app.services.ingestion.pptx_parser import PPTXParser
from backend.app.services.ingestion.question_extractor import QuestionExtractor
from backend.app.services.ingestion.question_formats import detect_and_structure_format
from backend.app.services.ingestion.question_normalizer import normalize_question_dict


def test_timer_video_does_not_suppress_clue_video_and_external_links_captured(tmp_path):
    """Build a minimal real PPTX containing both a timer video and a clue video + external YouTube rel,
    and verify PPTXParser.parse() keeps the clue video and external link while filtering the timer."""
    from pptx import Presentation
    from pptx.util import Inches
    import zipfile

    pptx_path = tmp_path / "video_test.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    tx = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1))
    tx.text = "Watch the video clue and name the brand."
    prs.save(pptx_path)

    # Inject a timer video, a real clue video, and an external YouTube relationship into slide1.xml.rels
    with zipfile.ZipFile(pptx_path, "r") as zin:
        entries = {name: zin.read(name) for name in zin.namelist()}
    rels_key = "ppt/slides/_rels/slide1.xml.rels"
    rels_xml = entries[rels_key].decode("utf-8")
    extra_rels = (
        '<Relationship Id="rId90" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/video" Target="../media/1min_countdown.mp4"/>'
        '<Relationship Id="rId91" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/video" Target="../media/clue_clip.mp4"/>'
        '<Relationship Id="rId92" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://www.youtube.com/watch?v=dQw4w9WgXcQ" TargetMode="External"/>'
    )
    entries[rels_key] = rels_xml.replace("</Relationships>", extra_rels + "</Relationships>").encode("utf-8")
    ct_xml = entries["[Content_Types].xml"].decode("utf-8")
    if 'Extension="mp4"' not in ct_xml:
        entries["[Content_Types].xml"] = ct_xml.replace("</Types>", '<Default Extension="mp4" ContentType="video/mp4"/></Types>').encode("utf-8")
    entries["ppt/media/1min_countdown.mp4"] = b"0" * 4096
    entries["ppt/media/clue_clip.mp4"] = b"1" * 4096
    with zipfile.ZipFile(pptx_path, "w") as zout:
        for name, data in entries.items():
            zout.writestr(name, data)

    parser = PPTXParser(str(pptx_path), "doc-video-fixture", write_to_disk=False)
    parsed = parser.parse()
    assert len(parsed) == 1
    vid_names = [v.get("filename") or v.get("rel_url") or "" for v in parsed[0]["video_items"]]
    assert any("clue_clip.mp4" in n for n in vid_names)
    assert any("youtube.com" in n for n in vid_names)
    assert not any("1min_countdown.mp4" in n for n in vid_names)


def test_resolve_shape_media_filters_small_icons_and_play_buttons(tmp_path):
    parser = PPTXParser.__new__(PPTXParser)
    parser.document_id = "doc-wave2"
    parser._entry_info = lambda z: SimpleNamespace(file_size=4096)
    parser._image_header = lambda z: ("png", (48, 48)) if "small" in z else ("png", (400, 300))
    parser._store_media = MagicMock(return_value=("big.png", "/static/slides/doc-wave2/big.png", str(tmp_path / "big.png")))

    slides_data = [
        {
            "slide_number": 1,
            "shapes": [
                {"zip_name": "ppt/media/small_icon.png", "media_md5": "m1", "name": "Icon 1"},
                {"zip_name": "ppt/media/play_icon.png", "media_md5": "m2", "name": "Play"},
                {"zip_name": "ppt/media/clue_photo.png", "media_md5": "m3", "name": "Picture 3"},
            ],
        }
    ]
    parser._resolve_shape_media(slides_data)
    assert "media_url" not in slides_data[0]["shapes"][0]
    assert "media_url" not in slides_data[0]["shapes"][1]
    assert slides_data[0]["shapes"][2]["media_url"] == "/static/slides/doc-wave2/big.png"


def test_extract_arrange_infers_order_from_answer_slide_sequence():
    q_slide = {
        "slide_number": 5,
        "extracted_text": "Arrange these events from earliest to latest",
        "shapes": [
            {"type": "TEXT_BOX", "text": "Arrange these events from earliest to latest", "x": 50, "y": 50, "w": 800, "h": 60, "groups": [], "path_ids": []},
            {"type": "TEXT_BOX", "text": "1. Moon Landing", "x": 50, "y": 150, "w": 300, "h": 40, "groups": [], "path_ids": []},
            {"type": "TEXT_BOX", "text": "2. Wright Brothers", "x": 50, "y": 210, "w": 300, "h": 40, "groups": [], "path_ids": []},
            {"type": "TEXT_BOX", "text": "3. Sputnik Launch", "x": 50, "y": 270, "w": 300, "h": 40, "groups": [], "path_ids": []},
            {"type": "TEXT_BOX", "text": "4. Voyager 1", "x": 50, "y": 330, "w": 300, "h": 40, "groups": [], "path_ids": []},
        ],
    }
    ans_slide = {
        "slide_number": 6,
        "extracted_text": "Wright Brothers -> Sputnik Launch -> Moon Landing -> Voyager 1",
        "shapes": [],
    }
    by_no = {5: with_shapes(q_slide), 6: with_shapes(ans_slide)}
    unit = Unit(
        index=0, content_slides=[5], marker_slide=None, answer_slide=6,
        extra_answer_slides=[], self_contained=False, round_key=None,
        round_number=None, round_name=None, section="MAIN", slot="LIVE",
        play_mode=None, team=None, hidden=False,
    )
    analysis = DeckAnalysis(roles={}, units=[unit], rounds=[], noise=set())
    extractor = SimpleNamespace(extract_answer_and_explanation=lambda *a, **kw: ("", ""))
    ctx = Ctx(unit, by_no, analysis, extractor)
    res = extract_arrange(ctx)
    payload = res["format_payload"]
    assert payload["order_source"] == "computed"
    assert payload["correct_order"] == [2, 3, 1, 4]
    assert res["answer"] == "Wright Brothers → Sputnik Launch → Moon Landing → Voyager 1"


def test_canonical_payloads_accepted_by_format_slides():
    fmt, p = detect_and_structure_format(
        "Clue 1 (+20/-15): Capital city. Clue 2 (+15/-10): Seine river. Clue 3 (+10/-5): Eiffel Tower.",
        "Paris",
        "",
        deck_round_format="STEPPED_CLUE",
    )
    assert fmt == "STEPPED_CLUE"
    assert "scoring_ladder_ok" in p
    assert export_format_of(p) == "STEPPED_CLUE"

    qe = QuestionExtractor.__new__(QuestionExtractor)
    li_fmt, li_p = qe._infer_qtype_and_payload(
        "List-It", "", "Pick all countries", "Pick all countries", ["France", "Italy", "Mars"], [], "France; Italy"
    )
    assert li_fmt == "LIST_IT"
    assert export_format_of(li_p) == "LIST_IT"


def test_normalizer_aliases_and_removeprefix():
    q1 = normalize_question_dict({
        "question_text": "Listen to this audio clip and name the singer.",
        "answer": "Arijit Singh",
        "question_format": "AUDIO_CLUE",
    })
    assert q1["question_format"] == "AUDIO"

    q2 = normalize_question_dict({
        "question_text": "What connects these four clues?",
        "answer": "Tata Group",
        "question_format": "CONNECT_4",
    })
    assert q2["question_format"] == "CONNECT"

    assert "/static/slides/abc/s1.png".removeprefix("/static/") == "slides/abc/s1.png"


def test_infer_media_type_and_metadata_values():
    from backend.app.services.question_meta_service import _metadata_values, infer_media_type

    q_img = SimpleNamespace(
        round_number=1, source_year=2025,
        question_videos=[], video_refs=[], answer_videos=[],
        question_audio=[], audio_refs=[], answer_audio=[],
        question_images=["/static/slides/d1/q.png"], image_refs=[], answer_images=[],
    )
    q_vid = SimpleNamespace(
        round_number=1, source_year=2025,
        question_videos=["/static/slides/d1/v.mp4"], video_refs=[], answer_videos=[],
        question_audio=[], audio_refs=[], answer_audio=[],
        question_images=["/static/slides/d1/poster.png"], image_refs=[], answer_images=[],
    )
    q_none = SimpleNamespace(
        round_number=1, source_year=2025,
        question_videos=[], video_refs=[], answer_videos=[],
        question_audio=[], audio_refs=[], answer_audio=[],
        question_images=[], image_refs=[], answer_images=[],
    )

    assert infer_media_type(q_img) == "IMAGE"
    assert infer_media_type(q_vid) == "VIDEO"
    assert infer_media_type(q_none) == "NONE"
    assert _metadata_values(q_img, {"media_type": "NONE"}, None, None)["media_type"] == "IMAGE"
    assert _metadata_values(q_vid, {}, None, None)["media_type"] == "VIDEO"
    assert _metadata_values(q_none, {}, None, None)["media_type"] == "NONE"
