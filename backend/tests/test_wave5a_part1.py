"""Regression tests for Wave 5A Part 1: trust/save gates, export safety, and payload answer-media scrubbing."""
import asyncio
import io
import uuid

import pytest
from fastapi.testclient import TestClient
from pptx import Presentation
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.database import Base, SessionLocal
from backend.app.main import app
from backend.app.models.document import Document
from backend.app.models.qshala_tag import QshalaTag
from backend.app.models.question import Question
from backend.app.services.export.exporter import QuizExporter, _set_run_font
from backend.app.services.export import format_slides
from backend.app.services.ingestion.canonical_gate import canonicalize_question_record
from backend.app.services.retrieval.hybrid_retriever import HybridRetriever
from backend.app.services.ai.local_provider import LocalEmbeddingProvider


def test_hybrid_retriever_excludes_untrusted_duplicates_examples_and_failed_docs():
    eng = create_engine("sqlite:///:memory:", echo=False)
    Base.metadata.create_all(bind=eng)
    Session = sessionmaker(bind=eng)
    db = Session()
    try:
        emb = asyncio.run(LocalEmbeddingProvider().get_embedding("indian space research organisation isro"))
        db.add(Document(id="doc-ok", filename="ok.pptx", title="OK", file_type="pptx", storage_path="x", processing_status="COMPLETED"))
        db.add(Document(id="doc-fail", filename="fail.pptx", title="Fail", file_type="pptx", storage_path="y", processing_status="FAILED"))
        db.flush()

        def add_q(qid, doc_id="doc-ok", **kw):
            defaults = dict(
                id=qid, document_id=doc_id, question_text="Which Indian agency launched Chandrayaan-3?",
                answer="ISRO", topic="Space", grade_min=4, grade_max=10, embedding=emb,
                duplicate_status="UNIQUE", format_needs_review=False, slot="LIVE",
            )
            defaults.update(kw)
            db.add(Question(**defaults))

        add_q("q-good")
        add_q("q-rev", format_needs_review=True)
        add_q("q-pdup", duplicate_status="POSSIBLE_DUPLICATE")
        add_q("q-cdup", duplicate_status="CONFIRMED_DUPLICATE")
        add_q("q-ex", slot="EXAMPLE")
        add_q("q-res", slot="RESERVE")
        add_q("q-faildoc", doc_id="doc-fail")
        db.commit()

        retriever = HybridRetriever(db)
        retriever.embedding_provider = LocalEmbeddingProvider()
        res = asyncio.run(retriever.search(query="Chandrayaan", limit=20))
        ids = {r["question"].id for r in res}
        assert ids == {"q-good"}

        fres = retriever.fetch_by_filters(topic="Space", limit=20)
        assert {r["question"].id for r in fres} == {"q-good"}

        all_res = asyncio.run(retriever.search(query="Chandrayaan", limit=20, include_untrusted=True))
        assert {"q-good", "q-rev", "q-pdup", "q-cdup", "q-ex", "q-res", "q-faildoc"}.issubset(
            {r["question"].id for r in all_res}
        )
    finally:
        db.close()


def test_prompt_quiz_save_rejects_untrusted_duplicate_example_and_incomplete_doc():
    client = TestClient(app)
    db = SessionLocal()
    doc_ok, doc_proc = str(uuid.uuid4()), str(uuid.uuid4())
    q_dup, q_ex, q_proc, q_untagged = [str(uuid.uuid4()) for _ in range(4)]
    try:
        db.add(Document(id=doc_ok, filename="ok.pptx", title="OK", file_type="pptx", storage_path="x", processing_status="COMPLETED"))
        db.add(Document(id=doc_proc, filename="proc.pptx", title="Proc", file_type="pptx", storage_path="y", processing_status="PROCESSING"))
        db.flush()
        for qid, did, ds, slot in [
            (q_dup, doc_ok, "POSSIBLE_DUPLICATE", "LIVE"),
            (q_ex, doc_ok, "UNIQUE", "EXAMPLE"),
            (q_proc, doc_proc, "UNIQUE", "LIVE"),
            (q_untagged, doc_ok, "UNIQUE", "LIVE"),
        ]:
            db.add(Question(
                id=qid, document_id=did, topic="Space", question_text=f"Question {qid}?",
                answer="Answer", duplicate_status=ds, slot=slot, format_needs_review=False,
            ))
            if qid != q_untagged:
                db.add(QshalaTag(question_id=qid, status="confirmed", source="human", topic_l1="Science & Tech", subtopic_l2="Space", fit="good", confidence=0.95))
        db.commit()

        for bad_id in (q_dup, q_ex, q_proc, q_untagged):
            r = client.post("/api/v1/prompt-quiz/save", json={"prompt": "space", "question_ids": [bad_id]})
            assert r.status_code == 400, f"Expected 400 for {bad_id}, got {r.status_code}: {r.text}"
    finally:
        db.close()


def test_exporter_handles_missing_latin_font_and_format_slide_edge_cases():
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    tb = slide.shapes.add_textbox(0, 0, 1000000, 500000)
    run = tb.text_frame.paragraphs[0].add_run()
    run.text = "Hello"
    rPr = run._r.get_or_add_rPr()
    for latin in list(rPr):
        if latin.tag.endswith("latin"):
            rPr.remove(latin)
    # Must not raise AttributeError when a:latin is missing
    _set_run_font(run, "Causten Round")

    # Format slide edge cases + show_answer_divider=False + opaque IMAGE_REVEAL fallback cover
    prs_fmt = Presentation()
    blank = prs_fmt.slide_layouts[6]
    ok_rev = format_slides.add_format_question(
        prs_fmt, blank,
        payload={
            "type": "IMAGE_REVEAL",
            "extraction": {"confidence": 0.95, "needs_review": False, "route": "accept", "reasons": []},
            "prompt": "Identify the monument",
            "full_image": None,
            "timer_seconds": 30,
            "reveal_steps": [{"step": 1, "cover": "/static/slides/nonexistent/cover1.png", "position": "top-left", "correct": 20, "wrong": "bad"}],
            "answer": "Taj Mahal",
        },
        question_text="Identify the monument", answer="Taj Mahal", explanation="", options=None,
        meta={"show_answer_divider": False}, idx=1, resolve=lambda _u: None,
    )
    assert ok_rev is True
    assert len(prs_fmt.slides) == 2  # no divider slide added when show_answer_divider=False

    # >4 ARRANGE_ORDER items, 0-image CONNECT, and MCQ with option letters
    for idx, payload in enumerate([
        {
            "type": "ARRANGE_ORDER",
            "extraction": {"confidence": 0.95, "needs_review": False, "route": "accept", "reasons": []},
            "prompt": "Order 6 events", "direction": "asc", "timer_seconds": None,
            "scoring": {"all_correct": 4, "two_correct": 2, "one_correct": 1},
            "items": [{"label": i + 1, "text": f"Item {i + 1}", "value": str(2000 + i)} for i in range(6)],
            "correct_order": [1, 2, 3, 4, 5, 6], "order_source": "computed",
        },
        {
            "type": "CONNECT",
            "extraction": {"confidence": 0.95, "needs_review": False, "route": "accept", "reasons": []},
            "items": [{"order": 1, "image": "/missing/1.png"}, {"order": 2, "image": "/missing/2.png"}],
            "text_hint": "Common thread", "item_labels": [], "scoring": {"correct": 5, "wrong": 0}, "answer": "Link",
        },
        {
            "type": "MCQ",
            "extraction": {"confidence": 0.95, "needs_review": False, "route": "accept", "reasons": []},
            "prompt": "Capital of India?", "options": [{"letter": "A", "text": "New Delhi"}, {"letter": "B", "text": "Mumbai"}],
            "correct_letter": "A", "letters_inferred": False, "star": False,
        },
    ], start=2):
        assert format_slides.add_format_question(
            prs_fmt, blank, payload=payload, question_text="Q", answer="Ans", explanation="", options=None,
            meta={"show_answer_divider": False}, idx=idx, resolve=lambda _u: None,
        ) is True

    buf = io.BytesIO()
    prs_fmt.save(buf)
    assert len(buf.getvalue()) > 5000


def test_canonicalize_question_record_scrubs_answer_media_from_format_payload():
    q = {
        "question_format": "CONNECT",
        "question_text": "Connect these images",
        "answer": "ISRO",
        "question_images": ["https://cdn.example/q1.png"],
        "answer_images": ["https://cdn.example/ans.png"],
        "answer_videos": ["https://cdn.example/ans.mp4"],
        "format_payload": {
            "type": "CONNECT",
            "extraction": {"confidence": 0.95, "needs_review": False, "route": "accept", "reasons": []},
            "items": [
                {"order": 1, "image": "https://cdn.example/q1.png"},
                {"order": 2, "image": "https://cdn.example/ans.png"},
            ],
            "image_url": "https://cdn.example/ans.png",
            "video_url": "https://cdn.example/ans.mp4",
        },
    }
    canonicalize_question_record(q)
    fp = q["format_payload"]
    assert "image_url" not in fp
    assert "video_url" not in fp
    assert [it["image"] for it in fp["items"]] == ["https://cdn.example/q1.png"]
