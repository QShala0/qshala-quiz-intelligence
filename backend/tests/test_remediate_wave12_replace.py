"""Gate 8 replace planner (dry run only): slide matching, initials and the refusals. Neutral text only."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import remediate_wave12_replace as g8


def test_slide_span_reads_ranges_and_falls_back():
    assert g8.slide_span("Slide 23-99") == (23, 99)
    assert g8.slide_span("Slide 7") == (7, 7)
    assert g8.slide_span("Slide 9-4") == (4, 9)
    assert g8.slide_span(None, 5) == (5, 5)


def test_overlap_counts_shared_slides():
    assert g8.overlap((22, 30), (25, 40)) == 6
    assert g8.overlap((1, 3), (4, 6)) == 0


def test_initial_flags():
    assert g8.initial_flags("A. Smithson", None)                        # an initial, not an option letter
    assert not g8.initial_flags("Smithson", ["A. one", "B. two"])
    assert g8.initial_flags("Smithson", None, stored_answer="B. Smithson")  # letter stripped with no options
    assert g8.initial_flags("x", ["A. C. Smithson", "B. other"])


def test_apply_and_in_repo_outputs_are_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["x", "plan", "--cache", str(tmp_path), "--targets", "t.json",
                                      "--out", str(tmp_path / "o.json"), "--apply"])
    with pytest.raises(SystemExit, match="dry-run only"):
        g8.main()
    monkeypatch.setattr(sys, "argv", ["x", "plan", "--cache", str(g8.REPO_ROOT / "c"), "--targets", "t.json",
                                      "--out", str(tmp_path / "o.json")])
    with pytest.raises(SystemExit, match="outside the repo"):
        g8.main()


def _plan(rows, replace=120, release=58):
    rows = list(rows)
    return {"rows": rows, "summary": {"groups": {"REPLACE": replace}, "would_release": release,
                                      "format_columns_in_step_after": True}}


def test_guards_pass_on_a_clean_plan_and_trip_on_each_rule():
    ok = {"id": "aaaa0001", "group": "REPLACE", "release": True}
    v2 = _plan([])
    assert g8.check_guards(_plan([ok]), v2, ["fb81fb58"], 10) == []
    assert g8.check_guards(_plan([ok], replace=131), v2, [], 10)                          # REPLACE drifted
    assert g8.check_guards(_plan([ok], release=47), v2, [], 10)                           # released drifted
    assert g8.check_guards(_plan([dict(ok, media_missing_in_r2=1)]), v2, [], 10)
    assert g8.check_guards(_plan([dict(ok, id="fb81fb58-x")]), v2, ["fb81fb58"], 10)
    # a picture may show the answer (owner rule, 31 Dec 2026): such a row may be released
    assert g8.check_guards(_plan([dict(ok, visual_answer_in_image=True)]), v2, [], 10) == []
    bad = _plan([ok]); bad["summary"]["format_columns_in_step_after"] = False
    assert g8.check_guards(bad, v2, [], 10)
    # rows that are never written do not trip the per-row guards
    assert g8.check_guards(_plan([{"id": "fb81fb58-y", "group": "NO_SOURCE"},
                                  {"id": "b", "group": "MEDIA_MISSING", "media_missing_in_r2": 2}]), v2, ["fb81fb58"], 10) == []


def test_only_the_approved_groups_are_written():
    assert g8._applies({"group": "REPLACE"}) and g8._applies({"group": "LVC"}) and g8._applies({"group": "TRASH"})
    assert g8._applies({"group": "SAME", "release": True}) and not g8._applies({"group": "SAME", "release": False})
    for grp in ("SPLIT", "MEDIA_MISSING", "NO_SOURCE", "NO_MATCH", "REPAIRED_ELSEWHERE", "GONE"):
        assert not g8._applies({"group": grp, "release": True})


def test_stored_codes_reads_plain_codes_and_dicts():
    class Q:
        anomalies_json = ["VISUAL_ANSWER_IN_IMAGE", {"code": "TOPIC_MISSING"}, 3]
    assert g8.stored_codes(Q()) == {"VISUAL_ANSWER_IN_IMAGE", "TOPIC_MISSING"}


def test_proposal_formats_follow_formats_and_rounds():
    # an extraction cached before PR 108: the round was the format
    p = {"question_format": "POTPOURRI", "question_images": ["https://x/q.png"], "format_payload": {"type": "POTPOURRI"}}
    g8.normalize_proposal_format(p, None)
    assert p["round_type"] == "POTPOURRI" and p["question_format"] == "VISUAL_CLUE"
    assert p["format_payload"]["type"] == "VISUAL_CLUE"
    # STEPPED_CLUE is only ever read: written as THREE_CLUE
    p = {"question_format": "STEPPED_CLUE", "format_payload": {"type": "STEPPED_CLUE", "clues": []}}
    g8.normalize_proposal_format(p, None)
    assert p["question_format"] == "THREE_CLUE" and p["format_payload"]["type"] == "THREE_CLUE"
    # a re-extraction that names no round keeps the stored row's round
    p = {"question_format": "STANDARD_QA", "format_payload": None}
    g8.normalize_proposal_format(p, "BUZZER")
    assert p["round_type"] == "BUZZER" and p["question_format"] == "STANDARD_QA"
    assert "round_type" in g8.STATE_COLS
