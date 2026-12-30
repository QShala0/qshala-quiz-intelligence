"""Wave 12: the format filter reads only the canonical column; theme-only LVC rounds are served and flagged.

Neutral fixture text only: this repo is public.
"""
import sys
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend.app.main import app
from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag
from backend.app.models.question import Question
from backend.app.services.ingestion import lvc
from backend.app.services.ingestion.anomaly_rules import detect_anomalies

client = TestClient(app)
API = "/api/v1"


def _seed(fmt, qtype, meta_fmt=None):
    db = SessionLocal()
    doc_id, q_id = str(uuid.uuid4()), str(uuid.uuid4())
    db.add(Document(id=doc_id, filename="f.pptx", title="f", year=2022, file_type="pptx",
                    storage_path="x", file_size_bytes=1, processing_status="COMPLETED"))
    db.add(Question(id=q_id, document_id=doc_id, question_text="Which one?", answer="A", topic="Sports",
                    question_format=fmt, question_type=qtype))
    db.add(QshalaTag(question_id=q_id, taxonomy_version="v6", source="LLM", status="draft",
                     topic_l1="Sports", subtopic_l2="Cricket", fit="weak", confidence=0.5))
    if meta_fmt:
        db.add(QshalaQuestionMetadata(question_id=q_id, question_format=meta_fmt))
    db.commit()
    db.close()
    return doc_id, q_id


def _cleanup(*pairs):
    db = SessionLocal()
    try:
        for doc_id, q_id in pairs:
            db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == q_id).delete(synchronize_session=False)
            db.query(QshalaTag).filter(QshalaTag.question_id == q_id).delete(synchronize_session=False)
            db.query(Question).filter(Question.id == q_id).delete(synchronize_session=False)
            db.query(Document).filter(Document.id == doc_id).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _ids(qs):
    return {r["id"] for r in client.get(f"{API}/questions/needs-review?limit=200{qs}").json()}


def test_format_filter_ignores_legacy_question_type_and_meta_copy():
    video = _seed("VIDEO_CLUE", "VIDEO_CLUE")
    badge_only = _seed("VISUAL_CLUE", "VIDEO_CLUE")          # legacy badge hint, canonically a picture question
    stale_meta = _seed("STANDARD_QA", "STANDARD_QA", meta_fmt="VISUAL_CLUE")
    try:
        only_video = _ids("&question_format=VIDEO_CLUE")
        assert video[1] in only_video and badge_only[1] not in only_video
        only_visual = _ids("&question_format=VISUAL_CLUE")
        assert badge_only[1] in only_visual and stale_meta[1] not in only_visual
        assert stale_meta[1] in _ids("&question_format=STANDARD_QA")
        # the row still carries its legacy type for the frontend's video badge
        row = next(r for r in client.get(f"{API}/questions/needs-review?limit=200&question_format=VISUAL_CLUE").json()
                   if r["id"] == badge_only[1])
        assert row["question_type"] == "VIDEO_CLUE"
    finally:
        _cleanup(video, badge_only, stale_meta)


def _payload(answers):
    clues = [{"n": i + 1, "images": [f"/m/c{i}.png"], "text": "", "answer": a if isinstance(a, str) else "",
              "answer_images": ["/m/a.png"] if a is True else []} for i, a in enumerate(answers)]
    return {"type": "LVC", "theme_answer": "The theme", "sets": [{"set_no": 1, "points": 30, "clues": clues}],
            "extraction": {"confidence": 0.9, "needs_review": False, "route": "accept", "reasons": []}}


def test_per_clue_answer_coverage_classes():
    assert lvc.per_clue_answers(_payload(["a", "b", "c", "d"])) == "TEXT"
    assert lvc.per_clue_answers(_payload(["a", "b", "", ""])) == "MOSTLY_TEXT"
    assert lvc.per_clue_answers(_payload([True, True, "", "a"])) == "PICTURE_ONLY"
    assert lvc.per_clue_answers(_payload(["", "", "", "a"])) == "NONE"
    assert lvc.per_clue_answers({"type": "LVC", "sets": []}) is None
    assert lvc.per_clue_answers(None) is None


def test_long_lvc_round_is_not_held_as_merged_slides():
    row = {"question_format": "LVC", "question_text": "Long Visual Connect: what connects these 9 clues?",
           "answer": "The theme", "source_slide_range": "Slide 60-96", "format_payload": _payload([""] * 9),
           "topic": "General"}
    assert "SLIDES_MERGED" not in {a.code for a in detect_anomalies(row)}


def test_theme_only_round_exports_with_a_notice_on_its_opening_slide(tmp_path):
    from PIL import Image
    from pptx import Presentation
    from backend.app.services.export import format_slides

    def resolve(u):
        p = tmp_path / (u.strip("/").replace("/", "_"))
        if not p.exists():
            Image.new("RGB", (120, 90), (30, 90, 160)).save(p)
        return p

    def export(payload):
        prs = Presentation()
        assert format_slides.add_format_question(prs, prs.slide_layouts[6], payload=payload, question_text="q",
                                                 answer="The theme", explanation="", options=None, meta={}, idx=1,
                                                 resolve=resolve)
        return [s.notes_slide.notes_text_frame.text if s.has_notes_slide else "" for s in prs.slides]

    theme_only = export(_payload([""] * 4))
    assert "not available" in theme_only[0]
    assert any(n.startswith(format_slides.MARKER) for n in theme_only)          # the restore blob is untouched
    full = export(_payload(["a", "b", "c", "d"]))
    assert "not available" not in full[0] and "pictures only" not in full[0]
