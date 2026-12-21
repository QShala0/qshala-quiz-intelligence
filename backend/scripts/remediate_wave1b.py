"""Wave 1B Bank Remediation: Answer-Image Leaks, Mega-CONNECTs & Trust Gate Leaks.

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


def _row_dict_for_anomalies(q: Any) -> dict:
    return {
        "id": q.id,
        "question_text": q.question_text,
        "answer": q.answer,
        "explanation": q.explanation,
        "question_format": q.question_format,
        "format_payload": q.format_payload,
        "topic": q.topic,
        "topic_label": q.topic_label,
        "image_refs": q.image_refs,
        "question_images": q.question_images,
        "answer_images": q.answer_images,
        "audio_refs": q.audio_refs,
        "video_refs": q.video_refs,
        "source_slide_range": q.source_slide_range,
        "embedding": q.embedding,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 1B bank remediation (dry-run by default).")
    parser.add_argument("--apply", action="store_true", help="Commit changes to the database.")
    args = parser.parse_args()

    _ensure_database_url()

    from sqlalchemy import text
    from backend.app.database import SessionLocal
    from backend.app.models.question import Question
    from backend.app.services.ingestion.anomaly_rules import detect_anomalies
    from backend.app.services.review_queue import trusted_question_clause, well_tagged_ids

    db = SessionLocal()
    try:
        if not args.apply:
            try:
                db.execute(text("SET TRANSACTION READ ONLY"))
            except Exception:
                pass

        questions: List[Question] = db.query(Question).order_by(Question.created_at, Question.id).all()
        wt_subq = well_tagged_ids()
        well_tagged: Set[str] = {row[0] for row in db.query(Question.id).filter(Question.id.in_(wt_subq)).all()}
        sql_trusted_after_code = {row[0] for row in db.query(Question.id).filter(trusted_question_clause()).all()}

        def _bucket(q: Question, fmt_hold: bool) -> str:
            if q.duplicate_status == "POSSIBLE_DUPLICATE":
                return "possible_duplicate"
            if q.duplicate_status == "CONFIRMED_DUPLICATE":
                return "confirmed_duplicate"
            if fmt_hold or q.question_format == "CONNECT_4" or not (q.question_text or "").strip() or not (q.answer or "").strip():
                return "format_review"
            if q.id not in well_tagged:
                return "tag_review"
            return "trusted"

        # Before counts (reflecting old trust gate where CONFIRMED_DUPLICATE & CONNECT_4 were not filtered unless held)
        before_counts = defaultdict(int)
        for q in questions:
            if q.duplicate_status == "POSSIBLE_DUPLICATE":
                before_counts["possible_duplicate"] += 1
            elif q.format_needs_review or not (q.question_text or "").strip() or not (q.answer or "").strip():
                before_counts["format_review"] += 1
            elif q.id not in well_tagged:
                before_counts["tag_review"] += 1
            else:
                before_counts["trusted"] += 1

        newly_held: List[Tuple[str, List[str], str, str]] = []
        held_by_code: Dict[str, int] = defaultdict(int)
        sim_hold: Dict[str, bool] = {q.id: bool(q.format_needs_review) for q in questions}

        for q in questions:
            anoms = detect_anomalies(_row_dict_for_anomalies(q))
            high_codes = [a.code for a in anoms if str(getattr(a, "severity", "")).upper() == "HIGH"]
            if high_codes and not sim_hold[q.id]:
                sim_hold[q.id] = True
                newly_held.append((q.id, high_codes, q.question_format or "", (q.question_text or "")[:75]))
                for c in high_codes:
                    held_by_code[c] += 1

        after_counts = defaultdict(int)
        for q in questions:
            after_counts[_bucket(q, sim_hold[q.id])] += 1

        confirmed_dup_count = sum(1 for q in questions if q.duplicate_status == "CONFIRMED_DUPLICATE")
        imageless_visual = [
            q for q in questions
            if (q.question_format or "") in ("IMAGE_REVEAL", "CONNECT", "CONNECT_4")
            and not (q.question_images or [])
            and (q.answer_images or [])
        ]
        mega_connects = [
            q for q in questions
            if (q.question_format or "") in ("CONNECT", "CONNECT_4")
            and isinstance(q.format_payload, dict)
            and len(q.format_payload.get("items") or []) > 10
        ]

        mode = "APPLY" if args.apply else "DRY-RUN"
        print(f"=== Wave 1B Remediation ({mode}) ===")
        print(f"Total active questions: {len(questions)}")
        print(f"Imageless visual Qs (question_images=[], answer_images>0): {len(imageless_visual)} (already held: {sum(1 for q in imageless_visual if q.format_needs_review)}, now held: {sum(1 for q in imageless_visual if sim_hold[q.id])})")
        print(f"Mega-CONNECT Qs (items > 10): {len(mega_connects)} (already held: {sum(1 for q in mega_connects if q.format_needs_review)}, now held: {sum(1 for q in mega_connects if sim_hold[q.id])})")
        print(f"Newly held with format_needs_review=True: {len(newly_held)}")
        if held_by_code:
            print("  Newly held breakdown by HIGH anomaly code:")
            for code, cnt in sorted(held_by_code.items(), key=lambda kv: -kv[1]):
                print(f"    - {code}: {cnt}")
        print(f"CONFIRMED_DUPLICATE rows excluded from Trusted: {confirmed_dup_count}")
        print(f"SQL trusted_question_clause() count (with code gate): {len(sql_trusted_after_code)}")
        print()
        print("--- Needs Review Impact (Before -> After) ---")
        for k in ("trusted", "format_review", "tag_review", "possible_duplicate", "confirmed_duplicate"):
            b = before_counts[k]
            a = after_counts[k]
            diff = a - b
            sign = "+" if diff > 0 else ""
            print(f"  {k:20s}: {b:5d} -> {a:5d} ({sign}{diff})")

        if newly_held:
            print("  Sample newly held rows:")
            for qid, codes, fmt, snip in newly_held[:10]:
                print(f"    - {qid[:8]} [{fmt}] {codes} | {snip}")

        if not args.apply:
            return 0

        q_by_id = {q.id: q for q in questions}
        for qid, _, _, _ in newly_held:
            q_by_id[qid].format_needs_review = True

        db.commit()
        print("Wave 1B remediation committed successfully.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
