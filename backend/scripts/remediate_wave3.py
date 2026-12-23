"""Wave 3 Bank Remediation: Collateral Cleanup, Bad slide_id Links, Inline Leaks & ZVQ/Uncovered Recovery.

Dry-run by default. Pass --apply to write changes to the database.
Never prints DATABASE_URL or secrets.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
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


_BAD_SLIDE_TYPES = {"TITLE", "SCOREBOARD", "TEAM_INTRO", "RULES", "ANNOUNCEMENT", "AV_TEST"}
_COLLATERAL_DOC_RE = re.compile(
    r"(?:\b-\s*copy\b|\btraining\b|\bonboarding\b|\bptm\b|\borientation\b|\bhandouts?\b"
    r"|\bcollaterals?\b|\btracker\b|\bschedule\b|\bquality\s+report\b|\bsurvey\b"
    r"|\bquestionnaire\b|\bsudokyun\b|\bcrossword\b|\bsafety\s+checklist\b|\btabulation\b|\bcrisis\s+management\b)",
    re.IGNORECASE,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 3 bank remediation (dry-run by default).")
    parser.add_argument("--apply", action="store_true", help="Commit changes to the database.")
    args = parser.parse_args()

    _ensure_database_url()

    from sqlalchemy import text
    from sqlalchemy.orm import defer
    from backend.app.database import SessionLocal, ensure_schema_columns
    from backend.app.models.document import Document, Slide
    from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag, QshalaTagChange
    from backend.app.models.question import Question
    from backend.app.models.question_meta import QuestionEditHistory, QuestionRepeat, QuestionTopicPath
    from backend.app.services import trash
    from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm, sync_document_question_count
    from backend.app.services.ingestion.question_normalizer import normalize_question_text

    ensure_schema_columns(run_repairs=False)
    db = SessionLocal()
    try:
        if not args.apply:
            try:
                db.execute(text("SET TRANSACTION READ ONLY"))
            except Exception:
                pass

        docs: List[Document] = db.query(Document).all()
        questions: List[Question] = db.query(Question).options(defer(Question.embedding)).all()
        has_emb_ids: Set[str] = {r[0] for r in db.query(Question.id).filter(Question.embedding.isnot(None)).all()}
        actual_counts = Counter(q.document_id for q in questions if q.document_id)

        # 1. Identify non-quiz collateral docs (excluding Workshop decks per user policy)
        collateral_docs: List[Document] = []
        for d in docs:
            name_blob = f"{d.filename or ''} {d.title or ''}"
            if "workshop" in name_blob.lower():
                continue
            if _COLLATERAL_DOC_RE.search(name_blob):
                collateral_docs.append(d)

        # 2. Identify duplicate zero-Q ZVQ East Zone deck
        zvq_east_docs = [
            d for d in docs
            if "bangalore east zone" in (d.filename or "").lower() and "zvq 2026" in (d.filename or "").lower()
        ]
        zvq_east_dups_to_trash: List[Document] = []
        if len(zvq_east_docs) > 1:
            zvq_east_docs.sort(
                key=lambda d: (actual_counts.get(d.id, 0), d.slide_count or 0, str(d.uploaded_at or "")),
                reverse=True,
            )
            zvq_east_dups_to_trash = zvq_east_docs[1:]

        trash_docs = {d.id: d for d in collateral_docs + zvq_east_dups_to_trash}

        # 3. Bad slide_id links (TITLE/SCOREBOARD/TEAM_INTRO/RULES/ANNOUNCEMENT)
        slides_rows = db.query(Slide.id, Slide.document_id, Slide.slide_type, Slide.slide_number).all()
        slide_info = {s[0]: (s[1], (s[2] or "").upper(), s[3]) for s in slides_rows}
        doc_slides_by_num: Dict[str, Dict[int, Tuple[str, str]]] = defaultdict(dict)
        for sid, did, st, snum in slides_rows:
            doc_slides_by_num[did][snum] = (sid, (st or "").upper())

        bad_slide_fixes: List[Tuple[Question, Optional[str]]] = []
        for q in questions:
            if q.document_id in trash_docs:
                continue
            if q.slide_id and q.slide_id in slide_info:
                _, st, _ = slide_info[q.slide_id]
                if st in _BAD_SLIDE_TYPES:
                    # Find first non-bad slide in source_slide_range
                    replacement: Optional[str] = None
                    nums = [int(n) for n in re.findall(r"\d+", q.source_slide_range or "")]
                    if len(nums) >= 2 and nums[-1] >= nums[0] and nums[-1] - nums[0] <= 30:
                        for sn in range(nums[0], nums[-1] + 1):
                            cand = doc_slides_by_num.get(q.document_id, {}).get(sn)
                            if cand and cand[1] not in _BAD_SLIDE_TYPES:
                                replacement = cand[0]
                                break
                    bad_slide_fixes.append((q, replacement))

        # 4. Inline metadata leaks & underscore blanks
        text_clean_targets: List[Question] = []
        for q in questions:
            if q.document_id in trash_docs:
                continue
            new_qt = normalize_question_text(q.question_text)
            if new_qt != (q.question_text or ""):
                text_clean_targets.append(q)

        # 5. Video cue decks missing video files
        video_cue_doc_ids: Set[str] = set()
        for q in questions:
            if q.document_id in trash_docs:
                continue
            if (q.question_format == "VIDEO_CLUE" or re.search(r"\b(?:watch|this|following)\s+(?:the\s+)?video\b|\bvideo\s+clue\b", q.question_text or "", re.I)) and not (q.question_videos or []) and not (q.video_refs or []):
                if q.document_id:
                    video_cue_doc_ids.add(q.document_id)

        mode = "APPLY" if args.apply else "DRY-RUN"
        print(f"=== Wave 3 Remediation ({mode}) ===")
        print(f"Collateral + dup ZVQ decks to Trash (30-day restore): {len(trash_docs)} (questions inside: {sum(actual_counts.get(did, 0) for did in trash_docs)})")
        for did, d in sorted(trash_docs.items(), key=lambda kv: kv[1].filename or ""):
            print(f"  - {did[:8]} | q={actual_counts.get(did, 0):2d} | {d.filename}")
        print(f"Bad slide_id links (TITLE/SCOREBOARD/etc.) to repair: {len(bad_slide_fixes)}")
        print(f"Questions with inline leaks / ____ blanks to normalize: {len(text_clean_targets)}")
        print(f"Decks with video cues missing video files (for R2/SharePoint re-ingest): {len(video_cue_doc_ids)}")

        if not args.apply:
            return 0

        # Apply 1: Trash collateral + duplicate ZVQ docs cleanly
        for did, d in trash_docs.items():
            sid = trash.snapshot(db, "deck", f"wave3_collateral: {d.filename[:120]}", did)
            print(f"  Trash snapshot {sid} for {d.filename}")
            qids = [q.id for q in questions if q.document_id == did]
            if qids:
                db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id.in_(qids)).delete(synchronize_session=False)
                db.query(QuestionTopicPath).filter(QuestionTopicPath.question_id.in_(qids)).delete(synchronize_session=False)
                db.query(QuestionEditHistory).filter(QuestionEditHistory.question_id.in_(qids)).delete(synchronize_session=False)
                db.query(QshalaTag).filter(QshalaTag.question_id.in_(qids)).delete(synchronize_session=False)
                db.query(QshalaTagChange).filter(QshalaTagChange.question_id.in_(qids)).delete(synchronize_session=False)
                db.query(QuestionRepeat).filter(QuestionRepeat.question_id.in_(qids)).delete(synchronize_session=False)
                db.query(Question).filter(Question.duplicate_of_id.in_(qids)).update({"duplicate_of_id": None}, synchronize_session=False)
                db.query(Question).filter(Question.id.in_(qids)).delete(synchronize_session=False)
            db.query(Slide).filter(Slide.document_id == did).delete(synchronize_session=False)
            db.query(Document).filter(Document.id == did).delete(synchronize_session=False)

        # Apply 2: Fix bad slide_id links (batched)
        if bad_slide_fixes:
            db.bulk_update_mappings(
                Question,
                [{"id": q.id, "slide_id": repl} for q, repl in bad_slide_fixes],
            )

        # Apply 3: Normalize inline leaks & blanks (batched)
        if text_clean_targets:
            updates = []
            for q in text_clean_targets:
                q.question_text = normalize_question_text(q.question_text)
                anoms = canonicalize_question_orm(q, has_embedding=(q.id in has_emb_ids))
                updates.append({
                    "id": q.id,
                    "question_text": q.question_text,
                    "content_hash": q.content_hash,
                    "anomalies_json": anoms,
                    "guard_version": q.guard_version,
                    "format_needs_review": q.format_needs_review,
                })
            for i in range(0, len(updates), 500):
                db.bulk_update_mappings(Question, updates[i:i + 500])

        db.flush()
        for d in docs:
            if d.id not in trash_docs and (d.question_count or 0) != actual_counts.get(d.id, 0):
                sync_document_question_count(db, d.id)

        db.commit()
        print("Wave 3 remediation committed successfully.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
