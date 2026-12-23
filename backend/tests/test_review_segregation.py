"""Tests for Needs Review segregation, format hardening, and pipeline extraction guards."""
import os

import pytest
from fastapi.testclient import TestClient

os.environ["REQUIRE_POSTGRES"] = "0"
os.environ["DATABASE_URL"] = "sqlite:///:memory:"

from backend.app.database import Base, SessionLocal
from backend.app.main import app
from backend.app.models.document import Document
from backend.app.models.qshala_tag import QshalaTag
from backend.app.models.question import Question
from backend.app.services.ingestion.question_extractor import QuestionExtractor
from backend.app.services.ingestion.question_formats import detect_and_structure_format
from backend.app.services.ingestion.slide_roles import ANSWER_MARKER, DECOR, RULES, analyze_deck, classify_slide
from backend.app.services.review_queue import trusted_question_clause
from backend.app.services.tagging import qshala_rules, qshala_tagger


@pytest.fixture(autouse=True)
def setup_db():
    db = SessionLocal()
    try:
        Base.metadata.create_all(bind=db.get_bind())
        db.query(QshalaTag).delete()
        db.query(Question).delete()
        db.query(Document).delete()
        db.add(
            Document(
                id="doc-segregation-test",
                filename="test.pptx",
                title="Test Deck",
                file_type="pptx",
                storage_path="/tmp/test.pptx",
                processing_status="COMPLETED",
            )
        )
        db.commit()
    finally:
        db.close()
    yield


def _add_question(
    db,
    qid: str,
    *,
    fmt: str = "STANDARD_QA",
    ans: str = "Valid Answer",
    fnr: bool = False,
    dup: str = "UNIQUE",
    subtopic_l2: str = "Companies and Startups",
    fit: str = "good",
    conf: float = 0.9,
    tag_status: str = "confirmed",
    add_tag: bool = True,
):
    q = Question(
        id=qid,
        document_id="doc-segregation-test",
        content_hash=f"hash-{qid}",
        question_text=f"Sample question {qid}?",
        answer=ans,
        topic="Business",
        subtopic=subtopic_l2,
        question_format=fmt,
        question_type=fmt,
        format_needs_review=fnr,
        duplicate_status=dup,
    )
    db.add(q)
    if add_tag:
        db.add(
            QshalaTag(
                question_id=qid,
                taxonomy_version="v6",
                model_version="gemini-test",
                source="LLM",
                topic_l1="Business",
                subtopic_l2=subtopic_l2,
                fit=fit,
                confidence=conf,
                status=tag_status,
            )
        )
    db.commit()


def test_review_segregation_and_format_vs_tag_buckets():
    db = SessionLocal()
    try:
        # 1. Clean trusted question
        _add_question(db, "q-trusted")
        # 2. Format/content issues
        _add_question(db, "q-fnr", fnr=True)
        _add_question(db, "q-c4", fmt="CONNECT_4", fnr=True)
        _add_question(db, "q-empty-ans", ans="   ")
        # 3. Tag-only issues (Potpourri format label confirmed by LLM must NOT leak into trusted!)
        _add_question(db, "q-potpourri", subtopic_l2="Potpourri", fit="good", conf=0.9, tag_status="confirmed")
        _add_question(db, "q-weak-tag", fit="weak", conf=0.5, tag_status="draft")
        _add_question(db, "q-no-tag", add_tag=False)
        # 4. Possible duplicate
        _add_question(db, "q-dup", dup="POSSIBLE_DUPLICATE")

        trusted_ids = {r[0] for r in db.query(Question.id).filter(trusted_question_clause()).all()}
        assert trusted_ids == {"q-trusted"}
    finally:
        db.close()

    client = TestClient(app)
    counts = client.get("/api/v1/questions/needs-review/count").json()
    assert counts["format_count"] == 3
    assert counts["tag_count"] == 3
    assert counts["count"] == 6

    fmt_ids = {q["id"] for q in client.get("/api/v1/questions/needs-review?kind=format").json()}
    tag_ids = {q["id"] for q in client.get("/api/v1/questions/needs-review?kind=tag").json()}
    assert fmt_ids == {"q-fnr", "q-c4", "q-empty-ans"}
    assert tag_ids == {"q-potpourri", "q-weak-tag", "q-no-tag"}


def test_slide_roles_rejects_promo_and_caps_multi_slide_run():
    promo = {"slide_number": 1, "extracted_text": "Social Media Share your experience of the quiz - Use #varsity"}
    assert classify_slide(promo, set(), set()).role == DECOR

    # 10 separate numbered questions followed by one ANSWER marker must not merge all 10 into one unit;
    # Wave 3 splits distinct question stems into 10 individual units flagged for paired-answer review.
    slides = [{"slide_number": i + 1, "extracted_text": f"Q{i + 1}. Which Indian startup was founded in {2010 + i}?"} for i in range(10)]
    slides.append({"slide_number": 11, "extracted_text": "ANSWERS"})
    slides.append({"slide_number": 12, "extracted_text": "Flipkart"})
    analysis = analyze_deck(slides)
    assert len(analysis.units) == 10
    assert all(len(u.content_slides) == 1 for u in analysis.units)
    assert all(u.needs_review is True for u in analysis.units)


def test_stepped_payload_has_no_placeholder_and_legacy_extractor_uses_canonical_formats():
    fmt, payload = detect_and_structure_format(
        question_text="First company to launch UPI auto-pay?",
        answer="Razorpay",
        deck_round_format="STEPPED_CLUE",
    )
    assert fmt == "STEPPED_CLUE"
    assert all("additional context clue" not in (c.get("text") or "").lower() for c in payload["clues"])
    assert payload["extraction"]["needs_review"] is True

    ex = QuestionExtractor()
    q_fmt, q_pay = ex._infer_qtype_and_payload(
        "Connect", "Connect 1", "What connects these logos?", "What connects these logos?", None, ["https://img/1.png"], "Tata"
    )
    assert q_fmt == "CONNECT"
    assert q_pay["type"] == "CONNECT"
    assert isinstance(q_pay.get("extraction"), dict)


def test_qshala_tagger_route_rejects_format_labels():
    rules = qshala_rules.RuleSignals()
    status, conf, reason = qshala_tagger._route(rules, {"fit": "good", "subtopic_l2": "Potpourri", "india_international": "NA"})
    assert status == "draft"
    assert conf <= 0.45
    assert "format/round label" in reason
