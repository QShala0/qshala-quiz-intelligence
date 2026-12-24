"""Tests for Wave 8 Part 6: vector fallback guard, zero-vector guard, batch savepoints/disambiguation, migration, and remediation."""
from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, inspect as sa_inspect
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("REQUIRE_POSTGRES", "0")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from backend.app.database import Base
from backend.app.models.document import Document
from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag
from backend.app.models.question import Question
from backend.app.models.question_meta import DeckMetadata
from backend.app.services.ai import gemini_provider as gp
from backend.app.services.ai.gemini_provider import GeminiEmbeddingProvider
from backend.app.services.tagging import qshala_batch
from backend.scripts.remediate_wave8_part6 import run_remediation


@pytest.fixture()
def db_session(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'p6_test.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    Local = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    db = Local()
    try:
        yield db
    finally:
        db.close()
        eng.dispose()


def test_get_embeddings_without_api_key_respects_fallback_flag(monkeypatch):
    monkeypatch.setattr(gp, "ALLOW_LOCAL_EMBEDDING_FALLBACK", False)
    prov = GeminiEmbeddingProvider(api_key="")
    res = asyncio.run(prov.get_embeddings(["hello world", "second text"]))
    assert res == [None, None]

    monkeypatch.setattr(gp, "ALLOW_LOCAL_EMBEDDING_FALLBACK", True)
    res_fb = asyncio.run(prov.get_embeddings(["hello world"]))
    assert len(res_fb) == 1 and res_fb[0] is not None and len(res_fb[0]) == 768


def test_batch_tagger_wires_disambiguation_transcripts_and_savepoint(db_session):
    db_session.add(
        Document(
            id="doc-p6-batch", filename="b.pptx", title="Batch Deck", file_type="pptx",
            storage_path="/tmp/b.pptx", processing_status="COMPLETED",
        )
    )
    q1 = Question(
        id="q-p6-1", document_id="doc-p6-batch", content_hash="hp6-1",
        question_text="Who founded Zerodha in 2010?",
        answer="Nithin Kamath",
        topic="General Knowledge",
        question_format="STANDARD_QA", question_type="STANDARD_QA",
        audio_transcript="Clip discusses Nithin Kamath",
        duplicate_status="UNIQUE",
    )
    db_session.add(q1)
    db_session.commit()

    captured_prompts = []

    class FakeLLM:
        async def generate_json_schema(self, prompt, **kwargs):
            captured_prompts.append(prompt)
            return {
                "results": [
                    {
                        "n": 0,
                        "topics": [{"theme": "Finance", "subtopic_l2": "Investing and Funds", "keywords": ["zerodha"]}],
                        "fit": "good",
                        "india_international": "IN",
                        "search_summary": "Zerodha founder Nithin Kamath.",
                    }
                ]
            }, {"in": 100, "out": 30}

    stats = asyncio.run(
        qshala_batch.tag_questions_batched(db_session, [q1], provider=FakeLLM(), model="gemini-test")
    )
    db_session.commit()
    assert stats["confirmed"] == 1
    assert captured_prompts and "AUDIO TRANSCRIPT: Clip discusses Nithin Kamath" in captured_prompts[0]
    tag = db_session.query(QshalaTag).filter(QshalaTag.question_id == "q-p6-1", QshalaTag.status == "confirmed").first()
    assert tag is not None
    # Verify outer doc still intact (savepoint did not clobber outer transaction)
    assert db_session.query(Document).filter(Document.id == "doc-p6-batch").first() is not None


def test_migration_0019_creates_expected_indexes(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'mig_test.db'}")
    Base.metadata.create_all(bind=eng)
    spec = importlib.util.spec_from_file_location(
        "mig0019",
        Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0019_wave8_indexes_and_drop_ivfflat.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.down_revision == "0018_prompt_history"
    assert ("ix_questions_format_needs_review", "questions", "format_needs_review") in mod.NEW_INDEXES
    assert ("ix_documents_file_sha256", "documents", "file_sha256") in mod.NEW_INDEXES
    assert ("ix_retrieval_sources_document_id", "retrieval_sources", "document_id") in mod.NEW_INDEXES
    eng.dispose()


def test_remediate_wave8_part6_dry_run_apply_and_idempotency(db_session):
    db_session.add(
        Document(
            id="doc-p6-1", filename="ZVQ Finals 2026.pptx", title="ZVQ Finals 2026", file_type="pptx",
            storage_path="/tmp/z.pptx", processing_status="COMPLETED", year=2026,
        )
    )
    q1 = Question(
        id="q-p6-untagged", document_id="doc-p6-1", content_hash="h6-1",
        question_text="Who founded Infosys in 1981?", answer="Narayana Murthy",
        topic="General Knowledge", embedding_model="LocalEmbeddingProvider",
        embedding=[0.1] * 768, duplicate_status="UNIQUE",
    )
    q2 = Question(
        id="q-p6-pending", document_id="doc-p6-1", content_hash="h6-2",
        question_text="Which city hosts the Wimbledon Championships?", answer="London",
        topic="General Knowledge", embedding_model=None, embedding=None, duplicate_status="UNIQUE",
    )
    db_session.add_all([q1, q2])
    db_session.add(
        QshalaTag(
            id="t-p6-pending", question_id="q-p6-pending", taxonomy_version="v6",
            model_version="part5-recovery-pending", source="RULE",
            topic_l1="General Knowledge & Potpourri", subtopic_l2="Trivia & Facts",
            fit="partial", confidence=0.4, status="needs_review",
        )
    )
    db_session.commit()

    class FakeEmbed:
        model = "gemini-embedding-001"

        async def get_embeddings(self, texts):
            return [[0.25] * 768 for _ in texts]

    class FakeLLM:
        async def generate_json_schema(self, prompt, **kwargs):
            return {
                "results": [
                    {
                        "n": 0,
                        "topics": [{"theme": "Business", "subtopic_l2": "Company Origins", "keywords": ["infosys"]}],
                        "fit": "good",
                        "india_international": "IN",
                        "search_summary": "Infosys founder.",
                    },
                    {
                        "n": 1,
                        "topics": [{"theme": "Finance", "subtopic_l2": "Banks and Banking", "keywords": ["rbi"]}],
                        "fit": "good",
                        "india_international": "IN",
                        "search_summary": "Banking question.",
                    },
                ]
            }, {"in": 120, "out": 40}

    dry = run_remediation(db_session, apply=False)
    assert dry["missing_q_metadata"] == 2
    assert dry["missing_deck_metadata"] == 1
    assert dry["reembed_targets"] == 2
    assert dry["tag_targets_untagged"] == 1
    assert dry["tag_targets_generic"] == 1

    res = run_remediation(db_session, apply=True, embedding_provider=FakeEmbed(), llm_provider=FakeLLM())
    assert res["reembedded_ok"] == 2
    assert res["tagged_confirmed"] >= 1
    assert db_session.query(QshalaQuestionMetadata).count() == 2
    assert db_session.query(DeckMetadata).count() == 1

    q1_db = db_session.query(Question).filter(Question.id == "q-p6-untagged").first()
    q2_db = db_session.query(Question).filter(Question.id == "q-p6-pending").first()
    assert q1_db.embedding_model == "gemini-embedding-001"
    assert q2_db.embedding_model == "gemini-embedding-001"

    # Second dry-run must show 0 remaining metadata/reembed/untagged/generic targets
    rerun = run_remediation(db_session, apply=False)
    assert rerun.get("missing_q_metadata", 0) == 0
    assert rerun.get("missing_deck_metadata", 0) == 0
    assert rerun.get("reembed_targets", 0) == 0
    assert rerun.get("tag_targets_untagged", 0) == 0
    assert rerun.get("tag_targets_generic", 0) == 0
