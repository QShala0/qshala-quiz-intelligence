"""Wave 4 Bank Remediation: Targeted Gemini Flash-Lite Re-Tagging of Weak/Generic/Untagged Rows.

Targets ONLY genuinely broken/weak/generic/untagged rows (~750 rows instead of 2,552 draft_only),
leaving already-trusted fit=good drafts intact.
Dry-run by default. Pass --apply --ai to execute Gemini tagging and commit to PostgreSQL.
Never prints DATABASE_URL or secrets.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Set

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


def _ensure_gemini_key() -> None:
    if os.environ.get("GEMINI_API_KEY"):
        return
    gcloud = "gcloud.cmd" if os.name == "nt" else "gcloud"
    try:
        key = subprocess.check_output(
            [gcloud, "secrets", "versions", "access", "latest", "--secret=GEMINI_API_KEY"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if key:
            os.environ["GEMINI_API_KEY"] = key
    except Exception:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 4 targeted re-tagging (dry-run by default).")
    parser.add_argument("--apply", action="store_true", help="Write changes to the database.")
    parser.add_argument("--ai", action="store_true", help="Required with --apply to invoke Gemini Flash-Lite.")
    parser.add_argument("--limit", type=int, default=0, help="Optional cap on questions to re-tag.")
    args = parser.parse_args()

    _ensure_database_url()
    if args.apply and args.ai:
        _ensure_gemini_key()

    from sqlalchemy import text
    from sqlalchemy.orm import defer
    from backend.app.config import settings
    from backend.app.database import SessionLocal
    from backend.app.models.qshala_tag import QshalaTag
    from backend.app.models.question import Question
    from backend.app.services.ingestion.anomaly_rules import GENERIC_TOPICS
    from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm
    from backend.app.services.question_meta_service import apply_latest_tags_to_meta
    from backend.app.services.tagging.qshala_batch import tag_questions_batched
    from backend.app.services.tagging.qshala_tagger import QshalaTagger

    db = SessionLocal()
    try:
        if not args.apply:
            try:
                db.execute(text("SET TRANSACTION READ ONLY"))
            except Exception:
                pass

        questions: List[Question] = db.query(Question).options(defer(Question.embedding)).all()
        has_emb_ids: Set[str] = {r[0] for r in db.query(Question.id).filter(Question.embedding.isnot(None)).all()}
        tags = db.query(
            QshalaTag.question_id, QshalaTag.status, QshalaTag.source, QshalaTag.fit,
            QshalaTag.verification_notes, QshalaTag.created_at,
        ).all()

        human_confirmed: Set[str] = {
            qid for qid, st, src, _, _, _ in tags if st == "confirmed" and src == "HUMAN"
        }
        latest_tag: Dict[str, tuple] = {}
        confirmed_any: Set[str] = set()
        for qid, st, src, fit, notes, cat in tags:
            if st == "confirmed":
                confirmed_any.add(qid)
            prev = latest_tag.get(qid)
            if prev is None or (cat and prev[4] and cat > prev[4]):
                latest_tag[qid] = (st, src, fit, notes or "", cat)

        targets: List[Question] = []
        reason_counts: Counter = Counter()

        for q in questions:
            if q.id in human_confirmed:
                continue
            if not (q.question_text or "").strip() or not (q.answer or "").strip():
                continue

            topic_low = (q.topic or "").strip().lower()
            lt = latest_tag.get(q.id)
            if lt is None:
                targets.append(q)
                reason_counts["untagged"] += 1
            elif topic_low in GENERIC_TOPICS or not topic_low:
                targets.append(q)
                reason_counts["topic_generic"] += 1
            elif q.id not in confirmed_any:
                _, _, fit, notes, _ = lt
                if fit in ("weak", "none", None):
                    targets.append(q)
                    reason_counts[f"draft_fit_{fit}"] += 1
                elif "mismatch" in notes.lower() or "failed" in notes.lower():
                    targets.append(q)
                    reason_counts["draft_mismatch_or_failed"] += 1

        if args.limit > 0:
            targets = targets[:args.limit]

        mode = "APPLY+AI" if (args.apply and args.ai) else "DRY-RUN"
        print(f"=== Wave 4 Targeted Re-Tagging ({mode}) ===")
        print(f"Total active questions: {len(questions)}")
        print(f"Target questions for Gemini re-tagging: {len(targets)}")
        print(f"  Breakdown: {dict(reason_counts)}")
        print(f"  Estimated chunks (size=20): {(len(targets) + 19) // 20}")

        if not (args.apply and args.ai):
            if args.apply and not args.ai:
                print("Pass --ai together with --apply to invoke Gemini Flash-Lite.")
            return 0

        tagger = QshalaTagger()
        model = tagger.model or settings.GEMINI_MODEL or "gemini-3.5-flash-lite"
        stats = asyncio.run(
            tag_questions_batched(
                db, targets, provider=tagger.provider, model=model, actor="wave4_retag",
            )
        )
        print(f"Tagging stats: {stats}")
        apply_latest_tags_to_meta(db, [q.id for q in targets])
        for q in targets:
            canonicalize_question_orm(q, has_embedding=(q.id in has_emb_ids))
        db.commit()
        print("Wave 4 re-tagging committed successfully.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
