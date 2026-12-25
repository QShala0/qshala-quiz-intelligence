"""Wave 9: media-cue leak rule, logged/sticky-hold fixes, round-label subtopics, clue-slide classification,
layout_json on every ingest path, the stricter audit, and the pure planners in remediate_wave9.py."""
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.question import Question
from backend.app.models.question_meta import QuestionEditHistory
from backend.app.services.ingestion.anomaly_rules import SCRIPT_HOLD_CODES, detect_anomalies
from backend.app.services.ingestion.canonical_gate import (
    canonicalize_question_orm,
    set_format_review,
    stale_hold_reason,
)
from backend.app.services.ingestion.pipeline import build_layout_json
from backend.app.services.ingestion.slide_classifier import SlideClassifier
from backend.app.services.tagging.qshala_tagger import drop_round_subtopics

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import audit_bank_invariants as audit  # noqa: E402
import remediate_wave9 as w9  # noqa: E402


def _codes(row):
    return {a.code: a.severity for a in detect_anomalies(row)}


# ------------------------------------------------------------------ MEDIA_CUE_NO_MEDIA

def test_video_cue_without_video_is_high():
    row = {"question_text": "Which financial scam is being explained in this video?", "answer": "Ponzi scheme",
           "question_format": "STANDARD_QA", "question_images": ["/s/a.png"], "topic": "Business"}
    assert _codes(row).get("MEDIA_CUE_NO_MEDIA") == "HIGH"


def test_video_cue_with_video_is_fine():
    row = {"question_text": "Which financial scam is being explained in this video?", "answer": "Ponzi scheme",
           "question_format": "STANDARD_QA", "question_videos": ["/s/a.mp4"], "topic": "Business"}
    assert "MEDIA_CUE_NO_MEDIA" not in _codes(row)


def test_clip_cue_is_satisfied_by_audio():
    row = {"question_text": "Identify the singer in this clip.", "answer": "Lata Mangeshkar",
           "question_format": "STANDARD_QA", "question_audio": ["/s/a.mp3"], "topic": "Music"}
    assert "MEDIA_CUE_NO_MEDIA" not in _codes(row)


def test_ad_cue_needs_some_media():
    bare = {"question_text": "Which bank came out with this ad?", "answer": "SBI", "question_format": "STANDARD_QA",
            "topic": "Business"}
    assert _codes(bare).get("MEDIA_CUE_NO_MEDIA") == "HIGH"
    with_pic = dict(bare, question_images=["/s/ad.png"])
    assert "MEDIA_CUE_NO_MEDIA" not in _codes(with_pic)


def test_video_clue_format_without_video_is_high():
    row = {"question_text": "Name the movie.", "answer": "Sholay", "question_format": "VIDEO_CLUE", "topic": "Film"}
    assert _codes(row).get("MEDIA_CUE_NO_MEDIA") == "HIGH"


# ------------------------------------------------------------------ holds: logging, script codes, stale check

def _doc_and_question(db, **qkw):
    doc_id = f"w9-doc-{uuid.uuid4().hex[:8]}"
    db.add(Document(id=doc_id, filename="w9.pptx", title="W9", file_type="pptx", storage_path="x",
                    processing_status="COMPLETED"))
    db.flush()
    q = Question(id=str(uuid.uuid4()), document_id=doc_id, content_hash=uuid.uuid4().hex, topic="Business",
                 question_format="STANDARD_QA", **qkw)
    db.add(q)
    db.flush()
    return doc_id, q


def test_format_review_change_is_logged_and_script_codes_survive_canonicalize():
    db = SessionLocal()
    try:
        _, q = _doc_and_question(db, question_text="Which payments company made this video for its users?",
                                 answer="PhonePe", format_needs_review=False)
        canonicalize_question_orm(q)
        db.flush()
        assert q.format_needs_review is True
        hist = db.query(QuestionEditHistory).filter(QuestionEditHistory.question_id == q.id,
                                                    QuestionEditHistory.field == "format_needs_review").all()
        assert len(hist) == 1 and "MEDIA_CUE_NO_MEDIA" in hist[0].new_value and hist[0].kind == "SYSTEM"

        q.anomalies_json = (q.anomalies_json or []) + ["UNSUPPORTED_MEDIA_EXTENSION"]
        canonicalize_question_orm(q)
        assert "UNSUPPORTED_MEDIA_EXTENSION" in q.anomalies_json  # kept while held

        assert set_format_review(q, True) is False  # no change, no new history row
    finally:
        db.rollback()
        db.close()


def test_stale_hold_reason():
    base = dict(question_text="Who founded Infosys in 1981 with six others?", answer="Narayana Murthy",
                question_format="STANDARD_QA", topic="Business", format_needs_review=True, anomalies_json=[],
                duplicate_status="UNIQUE")
    assert stale_hold_reason(SimpleNamespace(**base)) is None
    assert stale_hold_reason(SimpleNamespace(**dict(base, format_needs_review=False))) == "not_held"
    assert stale_hold_reason(SimpleNamespace(**dict(base, anomalies_json=["UNMAPPED_DOC_RECOVERED"]))).startswith("script:")
    assert stale_hold_reason(SimpleNamespace(**dict(base, duplicate_status="POSSIBLE_DUPLICATE"))).startswith("duplicate:")
    assert stale_hold_reason(SimpleNamespace(**dict(base, answer=""))).startswith("high:")
    assert {"STUB_QUESTION_TEXT", "SUSPECT_PAIRING", "NO_ANSWER_SLIDE"} <= SCRIPT_HOLD_CODES


# ------------------------------------------------------------------ tagging: round labels are not subtopics

def test_drop_round_subtopics():
    paths = [{"l1": "Sports", "l2": "Kahoot/Rapid Fire"}, {"l1": "Sports", "l2": "Cricket"}]
    kept, round_only = drop_round_subtopics(paths)
    assert [p["l2"] for p in kept] == ["Cricket"] and round_only is False
    only = [{"l1": "Culture", "l2": "List 'em down"}]
    kept, round_only = drop_round_subtopics(only)
    assert kept == only and round_only is True
    kept, round_only = drop_round_subtopics([{"l1": "Business", "l2": "Federal Reserve"}])
    assert len(kept) == 1 and round_only is False  # substring "reserve" must not count


# ------------------------------------------------------------------ ingestion: clue slides and layout_json

def test_clue_slide_saying_it_is_is_a_question_not_an_answer():
    slides = [
        {"slide_number": 1, "title": "", "extracted_text": "THREE CLUES\nROUND 3", "speaker_notes": ""},
        {"slide_number": 2, "title": "", "extracted_text": "Clue 1: +20/-15\n\nBuilt on 38 acres on the Aravalli ridge.",
         "speaker_notes": ""},
        {"slide_number": 3, "title": "", "extracted_text": "Clue 2: +15/-10\n\nIt is now a hub of 89 offices and shops.",
         "speaker_notes": ""},
        {"slide_number": 4, "title": "", "extracted_text": "Clue – 3\n+10/-5\n\nNamed after a prime minister.",
         "speaker_notes": ""},
        {"slide_number": 5, "title": "", "extracted_text": "ANSWER", "speaker_notes": ""},
        {"slide_number": 6, "title": "", "extracted_text": "Nehru Place", "speaker_notes": ""},
    ]
    types = SlideClassifier().classify_deck(slides)
    assert types[1:4] == ["QUESTION", "QUESTION", "QUESTION"]
    assert types[4] == "ANSWER_TRANSITION" and types[5] == "ANSWER"


def test_build_layout_json_keeps_shapes_and_animations():
    s = {"hidden": True, "shapes": [{"id": 3, "type": "pic", "x": 1, "secret": "dropped"}],
         "animations": [{"cls": "entr", "shape": 3}], "interactive_animations": []}
    lj = build_layout_json(s, "QUESTION")
    assert lj["slide_role"] == "QUESTION" and lj["hidden"] is True
    assert lj["shapes"] == [{"id": 3, "type": "pic", "x": 1}]
    assert lj["animations"] == [{"cls": "entr", "shape": 3}]


# ------------------------------------------------------------------ audit --strict

def _report(**over):
    rep = {
        "tagging_and_counts": {"high_unflagged_in_trusted": 0, "drifted_question_count": 0, "no_embedding": 0,
                               "stale_format_holds": 0},
        "dedup_and_provenance": {"hash_drift_q_only": 0, "dup_groups_no_repeat": 0, "stale_dup_pointers": 0},
        "format_and_payload": {"format_data_vs_payload_drift": 0},
        "media_and_visual": {"media_cue_no_media_trusted": 0, "logo_affected_qs": 0, "media_type_mismatch_q_only": 0,
                             "qa_image_overlap": 0},
        "slide_boundary_and_coverage": {"bad_slide_id_links": {}},
    }
    for key, val in over.items():
        sec, name = key.split("__")
        rep[sec][name] = val
    return rep


def test_strict_failures():
    assert audit.strict_failures(_report()) == []
    failed = audit.strict_failures(_report(dedup_and_provenance__stale_dup_pointers=13,
                                           media_and_visual__media_cue_no_media_trusted=9))
    assert "dedup_and_provenance.stale_dup_pointers=13" in failed
    assert "media_and_visual.media_cue_no_media_trusted=9" in failed


# ------------------------------------------------------------------ remediate_wave9 planners (pure)

def _q(**kw):
    base = dict(id="q1", document_id="d1", question_text="", answer="", question_format="STANDARD_QA",
                format_payload=None, question_images=[], answer_images=[], slide_id=None, answer_slide_id=None,
                source_slide_range=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _slide(n, st, text, sid=None, notes="", imgs=None):
    return SimpleNamespace(id=sid or f"s{n}", slide_number=n, slide_type=st, extracted_text=text,
                           speaker_notes=notes, image_paths=imgs or [])


def test_plan_format_fix_rules():
    bare_reveal = _q(question_format="IMAGE_REVEAL", format_payload={"type": "IMAGE_REVEAL", "badge": "x"},
                     question_images=["/a.png"], answer="Pluto", question_text="Dwarf planet")
    assert w9.plan_format_fix(bare_reveal, {})[0] == "image_reveal_to_visual_clue"

    one_pic = _q(question_format="CONNECT", format_payload={"type": "CONNECT", "items": []},
                 question_images=["/a.png"], answer="Crocs", source_slide_range="Slide 4-5",
                 question_text="If one were to visit this company's website, what would you find?")
    assert w9.plan_format_fix(one_pic, {})[0] == "one_picture_connect_to_visual_clue"
    real_connect = _q(**dict(vars(one_pic), question_text="Connect these to a former Chief Justice of India?"))
    assert w9.plan_format_fix(real_connect, {}) is None
    long_span = _q(**dict(vars(one_pic), source_slide_range="Slide 4-12"))
    assert w9.plan_format_fix(long_span, {}) is None

    grid = _q(question_format="CONNECT", format_payload={"type": "CONNECT", "items": [{"order": 1}]},
              answer="Paris", question_text="S I R A P Z Y X W V U T Q O N M BUILD The capital of France")
    assert w9.plan_format_fix(grid, {})[0] == "letter_grid_to_standard_qa"


def test_rebuild_list_it_from_slide_and_notes():
    qs = _slide(8, "QUESTION", "Toys in Toy Story\n\n|  | \n |  |\n\nFork\n\nTeddy Bear\n\nSlinky\n\nBarbie", sid="sq")
    an = _slide(9, "ANSWER", "", sid="sa", notes="Forky – Toy Story 4\nSlinky – Toy Story 1\nhttps://x")
    q = _q(question_format="LIST_IT", format_payload={"type": "LIST_IT", "answers": []}, slide_id="sq",
           answer_slide_id="sa", answer="Forky – Toy Story 4")
    kind, new = w9.plan_format_fix(q, {"sq": qs, "sa": an})
    assert kind == "legacy_list_it_rebuilt"
    assert new["question_text"] == "Toys in Toy Story"
    assert [o["text"] for o in new["format_payload"]["options"] if o["correct"]] == ["Fork", "Slinky"]
    assert isinstance(new["format_payload"]["extraction"], dict)


def test_plan_stepped_rebuilds_clue_read_as_answer():
    deck = {
        23: _slide(23, "ANSWER", "EBITDA"),
        24: _slide(24, "QUESTION", "Built on 38 acres of land on the Aravalli ridge, it was planned in 1962."),
        25: _slide(25, "ANSWER", "Clue 2: +15/-10\n\nStarting off with 89 offices and shops, it is now huge."),
        26: _slide(26, "QUESTION", "Clue 3: +10/-5\n\nNamed after the prime minister of India when it was planned."),
        27: _slide(27, "ANSWER_TRANSITION", "ANSWER"),
        28: _slide(28, "ANSWER", "Nehru Place\n\nA commercial hub in South Delhi."),
    }
    q = _q(question_format="STEPPED_CLUE", slide_id="s24", answer="Clue 2: +15/-10")
    status, new = w9.plan_stepped(q, deck, {s.id: n for n, s in deck.items()})
    assert status == "rebuildable"
    assert new["answer"] == "Nehru Place" and len(new["format_payload"]["clues"]) == 3
    assert new["source_slide_range"] == "Slide 24-28"
    assert "Clue 2" not in new["format_payload"]["clues"][1]["text"]


def test_plan_stepped_refuses_when_clue_1_is_missing():
    deck = {
        10: _slide(10, "QUESTION", "Aadhaar"),
        11: _slide(11, "QUESTION", "Clue – 2\n+15/-10\n\nHe is remembered as the patron saint of civil servants."),
        12: _slide(12, "QUESTION", "Clue – 3\n+10/-5\n\nHe was the first Deputy Prime Minister of India."),
        13: _slide(13, "ANSWER", "Sardar Vallabhbhai Patel"),
    }
    q = _q(question_format="STEPPED_CLUE", slide_id="s11")
    status, new = w9.plan_stepped(q, deck, {s.id: n for n, s in deck.items()})
    assert status == "clue_1_not_found" and new is None
