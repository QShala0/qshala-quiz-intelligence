"""Pure helpers of remediate_wave12_live.py (no database)."""
from backend.scripts import remediate_wave12_live as r


def test_strip_letter():
    assert r.strip_letter("B. 1930") == "1930"
    assert r.strip_letter("A. Independent Monetary Policy (Setting Interest Rates)") == \
        "Independent Monetary Policy (Setting Interest Rates)"
    assert r.strip_letter("C. Krishniah Chetty Jewellers") == "Krishniah Chetty Jewellers"   # only ever on the pinned rows
    assert r.strip_letter("1930") == "1930"


def test_strip_nav_repeats_and_stops_at_the_question():
    assert r.strip_nav("JUMP TO PRELIM AV POTPOURRI AV POTPOURRI AV Bill Phillips built MONIAC") == "Bill Phillips built MONIAC"
    assert r.strip_nav("PRELIM AV Which racquet sport is this?") == "Which racquet sport is this?"
    assert r.strip_nav("Which prelim av question?") == "Which prelim av question?"


def test_mcq_payload_is_canonical():
    p = r.mcq_payload({"round_name": "Industry Insights", "star": True}, "Which movie?", ["A1", "B1", "C1", "D1"], "D", False)
    assert p["type"] == "MCQ" and p["prompt"] == "Which movie?" and p["correct_letter"] == "D"
    assert [o["letter"] for o in p["options"]] == ["A", "B", "C", "D"] and p["options"][3]["text"] == "D1"
    assert p["extraction"]["needs_review"] is False and p["round_name"] == "Industry Insights" and p["star"] is True
    assert p["letters_inferred"] is True
