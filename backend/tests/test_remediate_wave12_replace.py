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
