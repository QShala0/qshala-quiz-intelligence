"""Deterministic local test fixture seeding >= 8 Needs Review questions spanning
distinct format, answer, media, extraction, and topic-tag review reasons.

All question text, answers, and deck titles are 100% invented for testing and
before/after UI verification (safe for the public repository).
"""
from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from sqlalchemy.orm import Session

from backend.app.models.document import Document
from backend.app.models.held_deck import HeldDeck, HeldDeckCandidate
from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag
from backend.app.models.question import Question
from backend.app.models.question_meta import DeckMetadata

SEED_DOC_ID = "00000000-0000-4000-8000-00000000nr01"
SEED_HELD_DECK_IDS = (
    "00000000-0000-4000-8000-00000000hd01",
    "00000000-0000-4000-8000-00000000hd02",
)


def seed_needs_review_fixture(db: Session, *, include_held_decks: bool = True) -> List[str]:
    """Insert 9 invented Needs Review rows covering format, answer, media, tag, and unknown-reason cases."""
    now = datetime.now(timezone.utc)

    # Clear any prior fixture rows cleanly
    db.query(QshalaTag).filter(QshalaTag.question_id.like("00000000-0000-4000-8000-00000000nq%")).delete(
        synchronize_session=False
    )
    db.query(QshalaQuestionMetadata).filter(
        QshalaQuestionMetadata.question_id.like("00000000-0000-4000-8000-00000000nq%")
    ).delete(synchronize_session=False)
    db.query(Question).filter(Question.id.like("00000000-0000-4000-8000-00000000nq%")).delete(
        synchronize_session=False
    )
    db.query(DeckMetadata).filter(DeckMetadata.document_id == SEED_DOC_ID).delete(synchronize_session=False)
    db.query(Document).filter(Document.id == SEED_DOC_ID).delete(synchronize_session=False)

    doc = Document(
        id=SEED_DOC_ID,
        filename="Invented_Sample_Quiz_2026.pptx",
        title="Invented Sample Quiz 2026",
        year=2026,
        file_type="pptx",
        storage_path="fixtures/invented_sample_quiz_2026.pptx",
        source="MANUAL",
        file_size_bytes=20480,
        slide_count=20,
        question_count=9,
        processing_status="COMPLETED",
        uploaded_at=now - timedelta(hours=2),
    )
    db.add(doc)
    db.flush()

    db.add(
        DeckMetadata(
            document_id=SEED_DOC_ID,
            quiz_name="Invented Sample Quiz 2026",
            deck_year=2026,
            language="English",
            primary_audience="School",
            source_presentation="Invented Sample Quiz 2026",
            parsed_ok=True,
        )
    )

    specs = [
        {
            "id": "00000000-0000-4000-8000-00000000nq01",
            "question_text": "Which synthetic noble gas glows violet-blue inside a laboratory discharge tube?",
            "answer": "",
            "format": "STANDARD_QA",
            "topic": "Science",
            "subtopic": "Chemistry",
            "fnr": True,
            "anomalies": ["ANSWER_EMPTY"],
            "payload": None,
            "tag": dict(topic_l1="Science", subtopic_l2="Chemistry", status="confirmed", fit="good", conf=0.92),
        },
        {
            "id": "00000000-0000-4000-8000-00000000nq02",
            "question_text": "In this invented experiment, which coastal observatory tracks seasonal tides?",
            "answer": "Slide 14",
            "format": "STANDARD_QA",
            "topic": "Geography",
            "subtopic": "Oceans and Coasts",
            "fnr": True,
            "anomalies": ["ANSWER_PLACEHOLDER"],
            "payload": None,
            "tag": dict(topic_l1="Geography", subtopic_l2="Oceans and Coasts", status="confirmed", fit="good", conf=0.91),
        },
        {
            "id": "00000000-0000-4000-8000-00000000nq03",
            "question_text": "Select the invented prime meridian city marked on the sample grid.",
            "answer": "Delta Port",
            "options": ["Alpha Bay", "Beta Ridge", "Gamma Harbor"],
            "format": "MCQ",
            "topic": "Geography",
            "subtopic": "World Cities",
            "fnr": True,
            "anomalies": ["MCQ_ANSWER_MISMATCH"],
            "payload": {"type": "MCQ", "options": ["Alpha Bay", "Beta Ridge", "Gamma Harbor"]},
            "tag": dict(topic_l1="Geography", subtopic_l2="World Cities", status="confirmed", fit="good", conf=0.89),
        },
        {
            "id": "00000000-0000-4000-8000-00000000nq04",
            "question_text": "Watch this video clip showing an invented bridge resonance test. What failed?",
            "answer": "Cable tension clamp",
            "format": "VIDEO_CLUE",
            "topic": "Technology",
            "subtopic": "Engineering",
            "fnr": True,
            "anomalies": ["MEDIA_CUE_NO_MEDIA"],
            "payload": None,
            "tag": dict(topic_l1="Technology", subtopic_l2="Engineering", status="confirmed", fit="good", conf=0.90),
        },
        {
            "id": "00000000-0000-4000-8000-00000000nq05",
            "question_text": "Arrange these invented space probes by launch decade from earliest to latest.",
            "answer": "Orion I",
            "format": "ARRANGE_ORDER",
            "topic": "Science",
            "subtopic": "Space Exploration",
            "fnr": True,
            "anomalies": ["ARRANGE_ORDER_INCOMPLETE"],
            "payload": {"type": "ARRANGE_ORDER", "items": [{"label": "Orion I"}]},
            "tag": dict(topic_l1="Science", subtopic_l2="Space Exploration", status="confirmed", fit="good", conf=0.88),
        },
        {
            "id": "00000000-0000-4000-8000-00000000nq06",
            "question_text": "Connect the four invented botanical stamps displayed across the sample slide.",
            "answer": "Evergreen pines",
            "format": "CONNECT",
            "topic": "Nature",
            "subtopic": "Botany",
            "fnr": True,
            "anomalies": ["IMAGE_FORMAT_NO_IMAGES"],
            "payload": {
                "type": "CONNECT",
                "extraction": {
                    "confidence": 0.54,
                    "needs_review": True,
                    "reasons": ["Confidence below threshold for Connect clues"],
                },
            },
            "tag": dict(topic_l1="Nature", subtopic_l2="Botany", status="confirmed", fit="good", conf=0.93),
        },
        {
            "id": "00000000-0000-4000-8000-00000000nq07",
            "question_text": "Which invented stringed instrument uses twelve sympathetic resonator wires?",
            "answer": "Silver zither",
            "format": "STANDARD_QA",
            "topic": "Potpourri",
            "subtopic": "Potpourri",
            "fnr": False,
            "anomalies": [],
            "payload": None,
            "tag": dict(topic_l1="Arts", subtopic_l2="Potpourri", status="confirmed", fit="good", conf=0.87),
        },
        {
            "id": "00000000-0000-4000-8000-00000000nq08",
            "question_text": "Which invented mountain railway crossed the Copper Pass in 1924?",
            "answer": "Highland Spur",
            "format": "STANDARD_QA",
            "topic": "History",
            "subtopic": "Railways",
            "fnr": False,
            "anomalies": [],
            "payload": None,
            "tag": dict(topic_l1="History", subtopic_l2="Railways", status="draft", fit="weak", conf=0.41),
        },
        {
            # Deliberately lacks anomaly/extraction/tag explanation so Reason column renders "—"
            "id": "00000000-0000-4000-8000-00000000nq09",
            "question_text": "Name the invented lighthouse keeper awarded a brass compass in 1951.",
            "answer": "Clara Vance",
            "format": "STANDARD_QA",
            "topic": "History",
            "subtopic": "Maritime",
            "fnr": True,
            "anomalies": [],
            "payload": None,
            "tag": dict(topic_l1="History", subtopic_l2="Maritime", status="confirmed", fit="good", conf=0.95),
        },
    ]

    seeded_ids: List[str] = []
    for idx, spec in enumerate(specs):
        qid = spec["id"]
        q = Question(
            id=qid,
            document_id=SEED_DOC_ID,
            content_hash=f"seed-nr-{idx + 1}",
            question_text=spec["question_text"],
            answer=spec["answer"],
            options=spec.get("options"),
            topic=spec["topic"],
            subtopic=spec["subtopic"],
            topics=[spec["topic"]],
            tags=[spec["subtopic"]],
            question_format=spec["format"],
            question_type=spec["format"],
            format_payload=spec.get("payload"),
            format_needs_review=spec["fnr"],
            anomalies_json=spec["anomalies"],
            provenance_decks=[{"document_id": SEED_DOC_ID, "slide_id": None}],
            source_slide_range=f"Slide {idx * 2 + 1}-{idx * 2 + 2}",
            duplicate_status="UNIQUE",
            created_at=now - timedelta(minutes=len(specs) - idx),
        )
        db.add(q)
        db.flush()

        t = spec["tag"]
        db.add(
            QshalaTag(
                question_id=qid,
                taxonomy_version="v6",
                model_version="gemini-fixture",
                source="LLM",
                topic_l1=t["topic_l1"],
                subtopic_l2=t["subtopic_l2"],
                fit=t["fit"],
                confidence=t["conf"],
                status=t["status"],
                verification_notes="fixture" if t["fit"] == "good" else "low confidence fit mismatch",
            )
        )
        db.add(
            QshalaQuestionMetadata(
                question_id=qid,
                question_number=idx + 1,
                question_format=spec["format"],
                source_presentation="Invented Sample Quiz 2026",
                deck_year=2026,
            )
        )
        seeded_ids.append(qid)

    if include_held_decks:
        db.query(HeldDeckCandidate).filter(HeldDeckCandidate.held_deck_id.in_(SEED_HELD_DECK_IDS)).delete(
            synchronize_session=False
        )
        db.query(HeldDeck).filter(HeldDeck.id.in_(SEED_HELD_DECK_IDS)).delete(synchronize_session=False)
        for d_idx, hd_id in enumerate(SEED_HELD_DECK_IDS):
            hd = HeldDeck(
                id=hd_id,
                filename=f"Invented_Held_Deck_{d_idx + 1}.pptx",
                source_sha256=(chr(ord("e") + d_idx)) * 64,
                quarantine_r2_key=f"quarantine/{(chr(ord('e') + d_idx)) * 64}/Invented_Held_Deck_{d_idx + 1}.pptx",
                parser_version="2026-12.2",
                gate_version="gate-v1",
                reason_code="BULK_FAULT" if d_idx == 0 else "NO_ANSWER_LAYER",
                reason_text=(
                    "45% or more extracted questions failed structural checks."
                    if d_idx == 0
                    else "Deck had question slides with zero matching answer slides."
                ),
                slide_count=18,
                candidate_count=2,
                status="held",
                held_at=now - timedelta(days=d_idx * 16 + 1),
            )
            db.add(hd)
            db.flush()
            db.add(
                HeldDeckCandidate(
                    id=f"00000000-0000-4000-8000-000000c{d_idx + 1}001",
                    held_deck_id=hd_id,
                    position=0,
                    slide_range="Slide 1-2",
                    question_text=f"Invented held question 1 for deck {d_idx + 1}?",
                    answer_text="Sample answer",
                    payload={"question_format": "STANDARD_QA"},
                    fault_codes=["LOW_CONFIDENCE_FORMAT"],
                    salvageable=True,
                )
            )
            db.add(
                HeldDeckCandidate(
                    id=f"00000000-0000-4000-8000-000000c{d_idx + 1}002",
                    held_deck_id=hd_id,
                    position=1,
                    slide_range="Slide 3-4",
                    question_text=f"Invented held question 2 for deck {d_idx + 1}?",
                    answer_text="",
                    payload={"question_format": "STANDARD_QA"},
                    fault_codes=["ANSWER_EMPTY"],
                    salvageable=False,
                )
            )

    db.commit()
    return seeded_ids


def main() -> None:
    import backend.app.main  # noqa: F401
    from backend.app.database import Base, SessionLocal, engine
    from backend.app.services.auth.seeds import seed_auth

    if os.environ.get("REQUIRE_POSTGRES", "").strip() == "1":
        raise SystemExit("seed_needs_review fixture is for local test SQLite DB only, never production.")

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_auth(db)
        ids = seed_needs_review_fixture(db)
        print(f"Seeded {len(ids)} Needs Review questions and {len(SEED_HELD_DECK_IDS)} held decks.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
