"""Wave 5B Part 2 Neon Remediation (Dry-Run by default via SET TRANSACTION READ ONLY; --apply to persist):
1. Sync Question.topic / Question.subtopic drift against latest active QshalaTag
2. Sync quizzes.question_count against live GeneratedQuestion counts
3. Clear stale SharePointFile.match_document_id pointers to trashed/non-existent documents
4. Purge expired (>30d) trash_* snapshot tables
5. Normalize provenance_decks bare strings -> dicts, prune trashed document_ids, and recompute occurrence_count
6. Flag 'Example Question ...' LIVE rows to slot='EXAMPLE' (preserving existing UUIDs & FKs)
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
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
    from sqlalchemy import func, text
    from sqlalchemy.orm import defer
    from backend.app.models.document import Document
    from backend.app.models.qshala_tag import QshalaTag
    from backend.app.models.question import Question
    from backend.app.models.question_meta import QuestionRepeat
    from backend.app.models.quiz import GeneratedQuestion, Quiz
    from backend.app.models.sharepoint import SharePointFile
    from backend.app.services import trash as _trash

    if not apply:
        try:
            db.execute(text("SET TRANSACTION READ ONLY"))
        except Exception:
            pass

    active_doc_ids = {r[0] for r in db.query(Document.id).all()}
    questions = db.query(Question).options(defer(Question.embedding)).all()
    q_by_id = {q.id: q for q in questions}

    # Latest active tag per question (confirmed > draft, newest created_at/id)
    latest_tags: Dict[str, QshalaTag] = {}
    all_tags = (
        db.query(QshalaTag)
        .filter(QshalaTag.status.in_(("confirmed", "draft")))
        .order_by(QshalaTag.created_at.desc(), QshalaTag.id.desc())
        .all()
    )
    for t in all_tags:
        prev = latest_tags.get(t.question_id)
        if prev is None or (prev.status != "confirmed" and t.status == "confirmed"):
            latest_tags[t.question_id] = t

    topic_drifts = []
    for q in questions:
        tag = latest_tags.get(q.id)
        if not tag or not tag.topic_l1:
            continue
        if (q.topic or "") != tag.topic_l1 or (tag.subtopic_l2 and (q.subtopic or "") != tag.subtopic_l2):
            topic_drifts.append((q, tag))
            if apply:
                q.topic = tag.topic_l1
                if tag.subtopic_l2:
                    q.subtopic = tag.subtopic_l2

    # Quiz question_count drifts
    gq_counts = dict(
        db.query(GeneratedQuestion.quiz_id, func.count(GeneratedQuestion.id))
        .group_by(GeneratedQuestion.quiz_id)
        .all()
    )
    quiz_drifts = []
    for quiz in db.query(Quiz).all():
        actual = int(gq_counts.get(quiz.id, 0))
        if (quiz.question_count or 0) != actual:
            quiz_drifts.append((quiz, actual))
            if apply:
                quiz.question_count = actual

    # Stale SharePointFile.match_document_id pointers to trashed/missing docs
    stale_sp_files = []
    for sp in db.query(SharePointFile).filter(SharePointFile.match_document_id.isnot(None)).all():
        if sp.match_document_id not in active_doc_ids:
            stale_sp_files.append(sp)
            if apply:
                sp.match_document_id = None

    # Expired (> retention_days) trash snapshots
    from sqlalchemy import inspect as sa_inspect
    has_trash_idx = "trash_index" in set(sa_inspect(db.connection()).get_table_names())
    expired_trash = []
    if has_trash_idx:
        cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=_trash.retention_days())
        expired_trash = [
            r[0] for r in db.execute(text("SELECT id FROM trash_index WHERE created_at < :c"), {"c": cutoff}).all()
        ]
    if apply and expired_trash:
        _trash.purge_expired(db)

    # Provenance decks & occurrence_count drifts
    repeat_counts_by_q = defaultdict(int)
    for qid, cnt in db.query(QuestionRepeat.question_id, func.count(QuestionRepeat.id)).group_by(QuestionRepeat.question_id).all():
        repeat_counts_by_q[qid] = int(cnt)

    prov_fixed = 0
    occ_fixed = 0
    trashed_prov_entries_removed = 0
    bare_str_entries_fixed = 0
    for q in questions:
        raw_prov = q.provenance_decks
        if isinstance(raw_prov, list):
            new_prov: List[Dict[str, Any]] = []
            seen_docs = set()
            changed = False
            for entry in raw_prov:
                if isinstance(entry, str):
                    bare_str_entries_fixed += 1
                    changed = True
                    did, sid = entry, None
                elif isinstance(entry, dict):
                    did, sid = entry.get("document_id"), entry.get("slide_id")
                else:
                    changed = True
                    continue
                if not did or did not in active_doc_ids:
                    if did and did not in active_doc_ids:
                        trashed_prov_entries_removed += 1
                    changed = True
                    continue
                if did not in seen_docs:
                    seen_docs.add(did)
                    new_prov.append({"document_id": did, "slide_id": sid})
                else:
                    changed = True
            if changed:
                prov_fixed += 1
                if apply:
                    q.provenance_decks = new_prov

        expected_occ = 1 + repeat_counts_by_q.get(q.id, 0)
        if (q.occurrence_count or 1) != expected_occ:
            occ_fixed += 1
            if apply:
                q.occurrence_count = expected_occ

    # Mis-slotted Example Questions sitting in LIVE
    example_re = re.compile(r"^\s*example\s+question\b", re.I)
    example_live = []
    for q in questions:
        if (q.slot or "LIVE") != "EXAMPLE" and example_re.search(q.question_text or ""):
            example_live.append(q)
            if apply:
                q.slot = "EXAMPLE"

    if apply:
        db.commit()

    return {
        "mode": "APPLY" if apply else "DRY-RUN",
        "topic_tag_drifts": len(topic_drifts),
        "sample_topic_drifts": [(q.id[:8], q.topic, t.topic_l1) for q, t in topic_drifts[:10]],
        "quiz_count_drifts": len(quiz_drifts),
        "stale_sharepoint_links": len(stale_sp_files),
        "expired_trash_snapshots": len(expired_trash),
        "expired_trash_ids": expired_trash,
        "provenance_questions_fixed": prov_fixed,
        "trashed_provenance_entries_removed": trashed_prov_entries_removed,
        "bare_str_provenance_fixed": bare_str_entries_fixed,
        "occurrence_count_drifts": occ_fixed,
        "live_example_questions_reclassified": len(example_live),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 5B Part 2 Neon sync & cleanup")
    parser.add_argument("--apply", action="store_true", help="Apply fixes in place (default: read-only dry-run)")
    args = parser.parse_args()

    _ensure_database_url()
    from backend.app.database import SessionLocal

    db = SessionLocal()
    try:
        res = run_remediation(db, apply=args.apply)
        print(f"=== Wave 5B Part 2 Remediation ({res['mode']}) ===")
        for k in (
            "topic_tag_drifts",
            "quiz_count_drifts",
            "stale_sharepoint_links",
            "expired_trash_snapshots",
            "provenance_questions_fixed",
            "trashed_provenance_entries_removed",
            "bare_str_provenance_fixed",
            "occurrence_count_drifts",
            "live_example_questions_reclassified",
        ):
            print(f"{k}: {res[k]}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
