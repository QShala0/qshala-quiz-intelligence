"""Wave 8 Part 6 Neon Remediation (Dry-Run by default via SET TRANSACTION READ ONLY; --apply to persist):
1. Index hygiene: drop redundant ix_questions_embedding_ivfflat (44 MB) and create missing B-tree
   indexes on questions, slides, documents, and retrieval_sources (PostgreSQL only).
2. Backfill missing QshalaQuestionMetadata and DeckMetadata rows.
3. Unify vector space: re-embed LocalEmbeddingProvider, NULL-model, and NULL-embedding questions
   with gemini-embedding-001 (never writing local hash vectors or [0.0]*768 zero vectors).
4. Run batched Gemini v6 tagging (with disambiguation, multimodal transcripts, and savepoints)
   over untagged, topic_generic / part5-recovery-pending, and draft_only rows.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _ensure_secret(name: str) -> Optional[str]:
    if os.environ.get(name):
        return os.environ[name]
    gcloud = "gcloud.cmd" if os.name == "nt" else "gcloud"
    try:
        val = subprocess.check_output(
            [gcloud, "secrets", "versions", "access", "latest", f"--secret={name}"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        val = ""
    if val:
        os.environ[name] = val
    return val or None


def _ensure_env() -> None:
    if not _ensure_secret("DATABASE_URL"):
        raise RuntimeError("Could not load DATABASE_URL from env or gcloud secrets.")
    _ensure_secret("GEMINI_API_KEY")
    os.environ.setdefault("REQUIRE_POSTGRES", "1")
    os.environ.setdefault("STARTUP_MAINTENANCE_MODE", "off")


NEW_INDEXES = [
    ("ix_questions_document_id", "questions", "document_id"),
    ("ix_questions_slide_id", "questions", "slide_id"),
    ("ix_questions_duplicate_of_id", "questions", "duplicate_of_id"),
    ("ix_questions_format_needs_review", "questions", "format_needs_review"),
    ("ix_questions_created_at", "questions", "created_at"),
    ("ix_slides_document_id", "slides", "document_id"),
    ("ix_documents_file_sha256", "documents", "file_sha256"),
    ("ix_documents_sharepoint_file_id", "documents", "sharepoint_file_id"),
    ("ix_retrieval_sources_generated_question_id", "retrieval_sources", "generated_question_id"),
    ("ix_retrieval_sources_historical_question_id", "retrieval_sources", "historical_question_id"),
    ("ix_retrieval_sources_document_id", "retrieval_sources", "document_id"),
    ("ix_retrieval_sources_slide_id", "retrieval_sources", "slide_id"),
]


def _embed_text_for(q: Any) -> str:
    return (
        f"{q.question_text or ''} {q.answer or ''} {q.explanation or ''} "
        f"{getattr(q, 'visual_clues', None) or ''} "
        f"{getattr(q, 'audio_transcript', None) or ''} "
        f"{getattr(q, 'video_transcript', None) or ''}"
    ).strip()[:3000]


def run_remediation(
    db: Any,
    apply: bool = False,
    *,
    embedding_provider: Any = None,
    llm_provider: Any = None,
    skip_drafts: bool = False,
    tag_limit: Optional[int] = None,
) -> Dict[str, Any]:
    from sqlalchemy import inspect as sa_inspect, text
    from sqlalchemy.orm import defer
    from backend.app.config import settings
    from backend.app.models.document import Document
    from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag
    from backend.app.models.question import Question
    from backend.app.models.question_meta import DeckMetadata
    from backend.app.services.ingestion.anomaly_rules import GENERIC_TOPICS
    from backend.app.services.ingestion.deck_metadata import clean_deck_display_title
    from backend.app.services.question_meta_service import infer_media_type
    from backend.app.services.review_queue import _UNTRUSTED_SUBTOPICS
    from backend.app.services.tagging.qshala_batch import tag_questions_batched

    if not apply:
        try:
            db.execute(text("SET TRANSACTION READ ONLY"))
        except Exception:
            pass

    stats: Counter = Counter()
    bind = db.connection()
    dialect = bind.dialect.name
    insp = sa_inspect(bind)
    tables = set(insp.get_table_names())

    # 1. Index hygiene (check in both dry-run and apply; mutate only when apply=True)
    idx_cache: Dict[str, Set[str]] = {}
    for _, tbl, _ in NEW_INDEXES:
        if tbl in tables and tbl not in idx_cache:
            idx_cache[tbl] = {ix["name"] for ix in insp.get_indexes(tbl)}

    if "questions" in idx_cache and "ix_questions_embedding_ivfflat" in idx_cache["questions"]:
        stats["indexes_to_drop"] += 1
        if apply and dialect == "postgresql":
            db.execute(text("DROP INDEX IF EXISTS ix_questions_embedding_ivfflat"))
            stats["indexes_dropped"] += 1

    for name, table, column in NEW_INDEXES:
        if table in idx_cache and name not in idx_cache[table]:
            stats["indexes_to_create"] += 1
            if apply:
                db.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({column})"))
                stats["indexes_created"] += 1

    # 2. Metadata backfill (QshalaQuestionMetadata + DeckMetadata)
    questions: List[Question] = db.query(Question).options(defer(Question.embedding)).all()
    docs: List[Document] = db.query(Document).all()
    existing_q_meta = {r[0] for r in db.query(QshalaQuestionMetadata.question_id).all()}
    existing_d_meta = {r[0] for r in db.query(DeckMetadata.document_id).all()}

    for q in questions:
        if q.id not in existing_q_meta:
            stats["missing_q_metadata"] += 1
            if apply:
                db.add(QshalaQuestionMetadata(question_id=q.id, media_type=infer_media_type(q)))

    for d in docs:
        if d.id not in existing_d_meta:
            stats["missing_deck_metadata"] += 1
            if apply:
                db.add(
                    DeckMetadata(
                        document_id=d.id,
                        quiz_name=clean_deck_display_title(d.title or d.filename or ""),
                        deck_year=d.year,
                        parsed_ok=True,
                    )
                )

    # 3. Re-embed non-gemini-embedding-001 questions (LocalEmbeddingProvider, NULL model, NULL vector)
    no_emb_ids = {r[0] for r in db.query(Question.id).filter(Question.embedding.is_(None)).all()}
    reembed_targets: List[Question] = [
        q for q in questions
        if (q.embedding_model or "") != "gemini-embedding-001" or q.id in no_emb_ids
    ]
    stats["reembed_targets"] = len(reembed_targets)

    if apply and reembed_targets:
        if embedding_provider is None:
            from backend.app.services.ai.gemini_provider import GeminiEmbeddingProvider
            api_key = os.environ.get("GEMINI_API_KEY") or getattr(settings, "GEMINI_API_KEY", None)
            embedding_provider = GeminiEmbeddingProvider(api_key=api_key)
        target_model = getattr(embedding_provider, "model", "gemini-embedding-001") or "gemini-embedding-001"
        texts = [_embed_text_for(q) for q in reembed_targets]
        vectors = asyncio.run(embedding_provider.get_embeddings(texts))
        for q, vec in zip(reembed_targets, vectors):
            if vec is not None and len(vec) == settings.EMBEDDING_DIM and any(v != 0.0 for v in vec):
                q.embedding = vec
                q.embedding_model = target_model
                stats["reembedded_ok"] += 1
            else:
                stats["reembedded_failed"] += 1

    # 4. Batched Gemini v6 tagging over untagged, topic_generic/part5-recovery-pending, and draft_only
    all_tags = db.query(QshalaTag).order_by(QshalaTag.created_at.desc()).all()
    has_any_tag: Set[str] = set()
    confirmed_qids: Set[str] = set()
    latest_active_tag: Dict[str, QshalaTag] = {}
    for t in all_tags:
        has_any_tag.add(t.question_id)
        if t.status == "confirmed":
            confirmed_qids.add(t.question_id)
        if t.status != "superseded" and t.question_id not in latest_active_tag:
            latest_active_tag[t.question_id] = t

    generic_l2_low = set(GENERIC_TOPICS) | set(_UNTRUSTED_SUBTOPICS) | {"trivia & facts"}
    untagged_qs: List[Question] = []
    generic_qs: List[Question] = []
    draft_only_qs: List[Question] = []

    for q in questions:
        if not (q.question_text or "").strip() or not (q.answer or "").strip():
            continue
        if q.id not in has_any_tag:
            untagged_qs.append(q)
            continue
        if q.id in confirmed_qids:
            continue
        lt = latest_active_tag.get(q.id)
        if lt is None:
            untagged_qs.append(q)
        elif (lt.model_version == "part5-recovery-pending") or ((lt.subtopic_l2 or "").strip().lower() in generic_l2_low):
            generic_qs.append(q)
        elif lt.status in ("draft", "needs_review"):
            draft_only_qs.append(q)

    stats["tag_targets_untagged"] = len(untagged_qs)
    stats["tag_targets_generic"] = len(generic_qs)
    stats["tag_targets_draft_only"] = len(draft_only_qs)

    tag_targets: List[Question] = list(untagged_qs) + list(generic_qs)
    if not skip_drafts:
        tag_targets.extend(draft_only_qs)
    if tag_limit is not None and tag_limit >= 0:
        tag_targets = tag_targets[:tag_limit]
    stats["tag_targets_selected"] = len(tag_targets)

    if apply and tag_targets:
        if llm_provider is None:
            from backend.app.services.ai.gemini_provider import GeminiLLMProvider
            api_key = os.environ.get("GEMINI_API_KEY") or getattr(settings, "GEMINI_API_KEY", None)
            llm_provider = GeminiLLMProvider(api_key=api_key)
        # Supersede stale non-confirmed draft/needs_review tags on targets so latest tag stays clean
        target_ids = {q.id for q in tag_targets}
        for t in all_tags:
            if t.question_id in target_ids and t.status in ("draft", "needs_review"):
                t.status = "superseded"
        db.flush()

        tag_model = getattr(settings, "QSHALA_TAGGER_MODEL", None) or "gemini-3.5-flash-lite"
        tag_res = asyncio.run(
            tag_questions_batched(
                db,
                tag_targets,
                provider=llm_provider,
                model=tag_model,
                actor="wave8_part6",
            )
        )
        stats["tagged_confirmed"] = int(tag_res.get("confirmed", 0))
        stats["tagged_draft"] = int(tag_res.get("draft", 0))
        stats["tag_chunks"] = int(tag_res.get("chunks", 0))
        stats["tag_failed_chunks"] = int(tag_res.get("failed_chunks", 0))

    if apply:
        db.commit()
    else:
        db.rollback()

    return dict(stats)


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 8 Part 6 remediation script.")
    parser.add_argument("--apply", action="store_true", help="Commit changes (default is read-only dry-run).")
    parser.add_argument("--skip-drafts", action="store_true", help="Only re-tag untagged and generic/part5 rows.")
    parser.add_argument("--tag-limit", type=int, default=None, help="Cap number of questions sent to batch tagging.")
    args = parser.parse_args()

    _ensure_env()
    from backend.app.database import SessionLocal

    with SessionLocal() as db:
        result = run_remediation(db, apply=args.apply, skip_drafts=args.skip_drafts, tag_limit=args.tag_limit)
    print(json.dumps({"apply": args.apply, "stats": result}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
