"""Wave 5A Part 1 Neon Remediation: scrub leaked answer_images/answer_videos & stale posters from format_payload,
sync canonical invariants in place (preserving Question.id UUIDs), and report any non-trusted RetrievalSource rows.

Strictly read-only in --dry-run (default) via SET TRANSACTION READ ONLY.
Use --apply to persist changes cleanly in place.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _ensure_database_url() -> None:
    if os.environ.get("DATABASE_URL"):
        return
    gcloud = "gcloud.cmd" if os.name == "nt" else "gcloud"
    url = subprocess.check_output(
        [gcloud, "secrets", "versions", "access", "latest", "--secret=DATABASE_URL"],
        text=True,
        stderr=subprocess.DEVNULL,
    ).strip()
    if not url:
        raise RuntimeError("Could not load DATABASE_URL from env or gcloud secrets.")
    os.environ["DATABASE_URL"] = url
    os.environ.setdefault("REQUIRE_POSTGRES", "1")
    os.environ.setdefault("STARTUP_MAINTENANCE_MODE", "off")


def run_remediation(db: Any, apply: bool = False) -> Dict[str, Any]:
    from sqlalchemy import text
    from sqlalchemy.orm import defer
    from backend.app.models.document import Document
    from backend.app.models.question import Question
    from backend.app.models.quiz import RetrievalSource
    from backend.app.services.ingestion.canonical_gate import (
        _scrub_payload_answer_media,
        canonicalize_question_orm,
    )
    from backend.app.services.review_queue import trusted_question_clause

    if not apply:
        try:
            db.execute(text("SET TRANSACTION READ ONLY"))
        except Exception:
            pass

    questions = db.query(Question).options(defer(Question.embedding)).all()
    has_emb_ids = {r[0] for r in db.query(Question.id).filter(Question.embedding.isnot(None)).all()}

    payload_leaks: List[Dict[str, Any]] = []
    newly_held_imageless: List[str] = []

    for q in questions:
        fp = q.format_payload if isinstance(q.format_payload, dict) else None
        if not fp:
            continue
        q_imgs = list(q.question_images or [])
        a_imgs = list(q.answer_images or [])
        a_vids = list(q.answer_videos or [])
        cleaned = _scrub_payload_answer_media(fp, a_imgs, a_vids, q_imgs)
        if cleaned != fp:
            payload_leaks.append({
                "id": q.id,
                "format": q.question_format,
                "had_image_url": "image_url" in fp and "image_url" not in cleaned,
                "had_video_url": "video_url" in fp and "video_url" not in cleaned,
                "had_full_image": fp.get("full_image") != cleaned.get("full_image"),
                "items_removed": len(fp.get("items") or []) - len(cleaned.get("items") or []) if isinstance(fp.get("items"), list) else 0,
                "was_trusted": not q.format_needs_review,
            })
            if apply:
                was_review = bool(q.format_needs_review)
                q.format_payload = cleaned
                canonicalize_question_orm(q, has_embedding=(q.id in has_emb_ids))
                if not was_review and q.format_needs_review:
                    newly_held_imageless.append(q.id)

    # Audit RetrievalSource rows pointing to non-trusted or non-LIVE or non-COMPLETED questions
    trusted_qids = {
        r[0]
        for r in db.query(Question.id)
        .join(Document, Question.document_id == Document.id)
        .filter(
            Document.processing_status == "COMPLETED",
            (Question.slot.in_(("LIVE", "RESERVE")) | Question.slot.is_(None)),
            trusted_question_clause(),
        )
        .all()
    }
    untrusted_sources = []
    for src in db.query(RetrievalSource).filter(RetrievalSource.historical_question_id.isnot(None)).all():
        if src.historical_question_id not in trusted_qids:
            untrusted_sources.append({
                "source_id": src.id,
                "generated_question_id": src.generated_question_id,
                "historical_question_id": src.historical_question_id,
                "document_title": src.document_title,
            })

    if apply and payload_leaks:
        db.commit()

    return {
        "mode": "APPLY" if apply else "DRY-RUN",
        "payload_leaks_found": len(payload_leaks),
        "sample_payload_leaks": payload_leaks[:15],
        "newly_held_imageless_visual": len(newly_held_imageless),
        "newly_held_ids": newly_held_imageless,
        "untrusted_retrieval_sources": len(untrusted_sources),
        "sample_untrusted_sources": untrusted_sources[:10],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 5A Part 1: Scrub format_payload answer media & stale posters")
    parser.add_argument("--apply", action="store_true", help="Persist payload scrubs to DB (default: read-only dry-run)")
    args = parser.parse_args()

    _ensure_database_url()
    from backend.app.database import SessionLocal

    db = SessionLocal()
    try:
        summary = run_remediation(db, apply=args.apply)
        print(f"=== Wave 5A Part 1 Remediation ({summary['mode']}) ===")
        print(f"format_payload leaks / stale posters scrubbed: {summary['payload_leaks_found']}")
        for row in summary["sample_payload_leaks"]:
            print(f"  - {row['id'][:8]} | fmt={row['format']} | img_url={row['had_image_url']} vid_url={row['had_video_url']} items_rm={row['items_removed']}")
        print(f"Newly held imageless visual questions -> format_review: {summary['newly_held_imageless_visual']}")
        print(f"Existing saved RetrievalSource rows pointing to non-trusted historical Qs (audit only): {summary['untrusted_retrieval_sources']}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
