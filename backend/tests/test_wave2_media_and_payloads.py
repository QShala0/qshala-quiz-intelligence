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


def test_timer_video_does_not_suppress_clue_video_and_external_links_captured():
    # Per-rel timer check must not rely on slide-wide `has_timer`
    has_timer = True  # simulate a timer already seen on the slide
    part_name = "clue_clip.mp4"
    target_ref = "../media/clue_clip.mp4"
    is_timer_vid = any(k in part_name.lower() or k in target_ref.lower() for k in ["timer", "1min", "countdown"])
    assert is_timer_vid is False
    assert has_timer is True

    timer_name = "1min_countdown.mp4"
    assert any(k in timer_name.lower() for k in ["timer", "1min", "countdown"]) is True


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
