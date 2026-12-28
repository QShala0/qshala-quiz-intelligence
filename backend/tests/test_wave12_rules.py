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
