"""Phase A Bank Remediation: Canonical Write Gate, Hash Sync, Format Data Cleanup & Media Type Sync.

Dry-run by default. Pass --apply to write changes to the database.
Never prints DATABASE_URL or secrets.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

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


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase A bank remediation (dry-run by default).")
    parser.add_argument("--apply", action="store_true", help="Commit changes to the database.")
    args = parser.parse_args()

    _ensure_database_url()

    from sqlalchemy import text
    from sqlalchemy.orm import defer
    from backend.app.database import SessionLocal, ensure_schema_columns
    from backend.app.models.document import Document
    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    from backend.app.models.question import Question
    from backend.app.models.question_meta import QuestionRepeat
    from backend.app.services import trash
    from backend.app.services.ingestion.canonical_gate import (
        GUARD_VERSION,
        canonicalize_question_record,
        sync_document_question_count,
    )
    from backend.app.services.question_meta_service import add_repeat
    from backend.app.services.review_queue import well_tagged_ids
    from backend.scripts.remediate_wave1a import _strip_list_it_leak

    ensure_schema_columns(run_repairs=False)
    db = SessionLocal()
    try:
        if not args.apply:
            try:
                db.execute(text("SET TRANSACTION READ ONLY"))
            except Exception:
                pass

        questions: List[Question] = (
            db.query(Question)
            .options(defer(Question.embedding))
            .order_by(Question.created_at, Question.id)
            .all()
        )
        has_emb_ids: Set[str] = {r[0] for r in db.query(Question.id).filter(Question.embedding.isnot(None)).all()}
        wt_subq = well_tagged_ids()
        well_tagged: Set[str] = {r[0] for r in db.query(Question.id).filter(Question.id.in_(wt_subq)).all()}
        meta_by_qid: Dict[str, QshalaQuestionMetadata] = {
            m.question_id: m for m in db.query(QshalaQuestionMetadata).all()
        }

        def _bucket(q_id: str, fmt_hold: bool, q_text: str, ans: str, dup_status: Optional[str]) -> str:
            if dup_status == "POSSIBLE_DUPLICATE":
                return "possible_duplicate"
            if dup_status == "CONFIRMED_DUPLICATE":
                return "confirmed_duplicate"
            if fmt_hold or not (q_text or "").strip() or not (ans or "").strip():
                return "format_review"
            if q_id not in well_tagged:
                return "tag_review"
            return "trusted"

        before_counts = defaultdict(int)
        for q in questions:
            before_counts[_bucket(q.id, bool(q.format_needs_review), q.question_text, q.answer, q.duplicate_status)] += 1

        sim: Dict[str, Dict[str, Any]] = {}
        rehashed = 0
        list_it_cleaned = 0
        fd_cleared = 0
        newly_held = 0
        media_updates: List[Tuple[str, str, str]] = []

        for q in questions:
            qt = q.question_text or ""
            if q.question_format == "LIST_IT":
                new_q, changed = _strip_list_it_leak(qt, q.answer or "", q.format_payload)
                if changed:
                    qt = new_q
                    list_it_cleaned += 1

            row_d: Dict[str, Any] = {
                "id": q.id,
                "question_text": qt,
                "answer": q.answer or "",
                "options": q.options,
                "explanation": q.explanation,
                "question_format": q.question_format or "STANDARD_QA",
                "format_payload": q.format_payload,
                "topic": q.topic,
                "subtopic": q.subtopic,
                "question_images": q.question_images or [],
                "answer_images": q.answer_images or [],
                "image_refs": q.image_refs or [],
                "question_audio": q.question_audio or [],
                "audio_refs": q.audio_refs or [],
                "question_videos": q.question_videos or [],
                "video_refs": q.video_refs or [],
                "source_slide_range": q.source_slide_range,
            }
            canonicalize_question_record(
                row_d,
                topic=q.topic,
                subtopic=q.subtopic,
                has_embedding=(q.id in has_emb_ids),
            )
            if row_d["content_hash"] != (q.content_hash or ""):
                rehashed += 1

            # Clear stale/conflicting format_data when canonical format_payload exists or types disagree
            clear_fd = False
            if isinstance(q.format_data, dict):
                fd_type = q.format_data.get("type")
                fp_type = row_d["format_payload"].get("type") if isinstance(row_d["format_payload"], dict) else None
                if (fp_type and fd_type and fd_type != fp_type) or (
                    isinstance(row_d["format_payload"], dict) and isinstance(row_d["format_payload"].get("extraction"), dict)
                ):
                    clear_fd = True
                    fd_cleared += 1

            hold = bool(q.format_needs_review) or bool((row_d.get("_ingest") or {}).get("needs_review"))
            if hold and not q.format_needs_review:
                newly_held += 1

            m = meta_by_qid.get(q.id)
            if m is not None and "media_type" not in (m.manual_fields or []):
                cur_mt = (m.media_type or "NONE").strip().upper()
                new_mt = row_d["media_type"]
                if cur_mt != new_mt:
                    media_updates.append((q.id, cur_mt, new_mt))

            sim[q.id] = {
                "row": row_d,
                "hold": hold,
                "clear_fd": clear_fd,
            }

        # Check if canonical hashing reveals any new exact duplicate groups
        by_hash: Dict[str, List[Question]] = defaultdict(list)
        for q in questions:
            by_hash[sim[q.id]["row"]["content_hash"]].append(q)

        def _rank_key(q: Question) -> Tuple[int, int, int, str, str]:
            r = sim[q.id]["row"]
            is_trusted = 0 if _bucket(q.id, sim[q.id]["hold"], r["question_text"], r["answer"], q.duplicate_status) == "trusted" else 1
            is_unique = 0 if (q.duplicate_status or "UNIQUE") == "UNIQUE" else 1
            is_tagged = 0 if q.id in well_tagged else 1
            return (is_trusted, is_unique, is_tagged, str(q.created_at or ""), q.id)

        to_delete: Set[str] = set()
        rehome_map: Dict[str, Question] = {}
        repeats_to_add: List[Tuple[Question, Question]] = []
        exact_groups = 0
        for h, grp in by_hash.items():
            if len(grp) <= 1:
                continue
            exact_groups += 1
            grp_sorted = sorted(grp, key=_rank_key)
            canon = grp_sorted[0]
            for dup in grp_sorted[1:]:
                to_delete.add(dup.id)
                rehome_map[dup.id] = canon
                if dup.document_id != canon.document_id:
                    repeats_to_add.append((canon, dup))

        after_counts = defaultdict(int)
        for q in questions:
            if q.id in to_delete:
                continue
            r = sim[q.id]["row"]
            after_counts[_bucket(q.id, sim[q.id]["hold"], r["question_text"], r["answer"], q.duplicate_status)] += 1

        mode = "APPLY" if args.apply else "DRY-RUN"
        print(f"=== Phase A Remediation ({mode}) ===")
        print(f"Total active questions: {len(questions)} -> {len(questions) - len(to_delete)}")
        print(f"Canonical content_hash updated: {rehashed}")
        print(f"LIST_IT leaks stripped: {list_it_cleaned}")
        print(f"Stale/conflicting format_data cleared: {fd_cleared}")
        print(f"Newly held (format_needs_review=True): {newly_held}")
        print(f"Question-only media_type synced: {len(media_updates)}")
        print(f"Exact duplicate groups after canonical hash: {exact_groups} (to delete: {len(to_delete)}, repeats: {len(repeats_to_add)})")
        print("--- Needs Review Impact (Before -> After) ---")
        for k in ("trusted", "format_review", "tag_review", "possible_duplicate", "confirmed_duplicate"):
            b, a = before_counts[k], after_counts[k]
            diff = a - b
            sign = "+" if diff > 0 else ""
            print(f"  {k:20s}: {b:5d} -> {a:5d} ({sign}{diff})")

        if not args.apply:
            return 0

        q_by_id = {q.id: q for q in questions}
        q_updates: List[Dict[str, Any]] = []
        for q in questions:
            if q.id in to_delete:
                continue
            s = sim[q.id]
            r = s["row"]
            upd: Dict[str, Any] = {
                "id": q.id,
                "question_text": r["question_text"],
                "question_format": r["question_format"],
                "question_images": r["question_images"],
                "answer_images": r["answer_images"],
                "image_refs": r["image_refs"],
                "format_payload": r["format_payload"],
                "content_hash": r["content_hash"],
                "format_needs_review": s["hold"],
                "anomalies_json": (r.get("_ingest") or {}).get("anomalies") or [],
                "guard_version": GUARD_VERSION,
            }
            if s["clear_fd"]:
                upd["format_data"] = None
            q_updates.append(upd)

        for i in range(0, len(q_updates), 500):
            db.bulk_update_mappings(Question, q_updates[i:i + 500])

        meta_updates = [
            {"question_id": qid, "media_type": new_mt}
            for qid, _, new_mt in media_updates
            if qid not in to_delete and qid in meta_by_qid
        ]
        for i in range(0, len(meta_updates), 500):
            db.bulk_update_mappings(QshalaQuestionMetadata, meta_updates[i:i + 500])

        for canon, dup in repeats_to_add:
            m = meta_by_qid.get(dup.id)
            meta_d = {
                "round_number": m.round_number,
                "question_in_round": m.question_in_round,
                "question_number": m.question_number,
            } if m else None
            rep = add_repeat(
                db, canon, dup.document_id, meta_d, dup.source_slide_range,
                match_type="EXACT", actor="phase_a_remediation",
            )
            if rep is not None:
                canon.occurrence_count = (canon.occurrence_count or 1) + 1
                decks = list(canon.provenance_decks or [])
                if dup.document_id and dup.document_id not in decks:
                    decks.append(dup.document_id)
                canon.provenance_decks = decks

        if to_delete:
            del_list = sorted(to_delete)
            sid = trash.snapshot_questions(db, label="phase_a_canonical_dedup", question_ids=del_list)
            print(f"Trash snapshot created: {sid}")
            # Re-home QuestionRepeat rows pointing to deleted duplicates before deleting
            for dup_id, canon in rehome_map.items():
                db.query(QuestionRepeat).filter(QuestionRepeat.question_id == dup_id).update(
                    {"question_id": canon.id}, synchronize_session=False
                )
            db.query(Question).filter(Question.duplicate_of_id.in_(del_list)).update(
                {"duplicate_of_id": None}, synchronize_session=False
            )
            db.query(Question).filter(Question.id.in_(del_list)).delete(synchronize_session=False)

        db.flush()
        actual_doc_counts: Dict[str, int] = defaultdict(int)
        for q in questions:
            if q.id not in to_delete and q.document_id:
                actual_doc_counts[q.document_id] += 1
        for d in db.query(Document).all():
            if (d.question_count or 0) != actual_doc_counts.get(d.id, 0):
                sync_document_question_count(db, d.id)

        db.commit()
        print("Phase A remediation committed successfully.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
