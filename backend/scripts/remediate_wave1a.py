"""Wave 1A Bank Remediation: Answer Leaks in LIST_IT/ARRANGE_ORDER & Deduplication Hash/Cluster Repair.

Dry-run by default. Pass --apply to write changes to the database.
Never prints DATABASE_URL or secrets.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# Ensure repo root is on sys.path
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


def _norm_text(s: Optional[str]) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", (s or "").lower())).strip()


def _strip_list_it_leak(question_text: str, answer: str, payload: Optional[dict]) -> Tuple[str, bool]:
    """Strip leaked answer items appended to LIST_IT question_text."""
    q = (question_text or "").strip()
    ans = (answer or "").strip()
    if not q:
        return q, False

    if isinstance(payload, dict):
        prompt = (payload.get("prompt") or "").strip()
        if prompt and len(prompt) >= 8 and q != prompt:
            if q.lower().startswith(prompt.lower()):
                return prompt, True

    if ans:
        for sep in (": ", ":\n", "\n", " - ", " — "):
            suffix = f"{sep}{ans}"
            if q.lower().endswith(suffix.lower()):
                cleaned = q[: -len(suffix)].strip()
                if len(cleaned) >= 10:
                    return cleaned, True

        # Check if comma-separated answer items were appended after ':'
        if ":" in q:
            head, tail = q.rsplit(":", 1)
            tail_norm = _norm_text(tail)
            ans_norm = _norm_text(ans)
            if tail_norm and ans_norm and (tail_norm == ans_norm or ans_norm in tail_norm) and len(head.strip()) >= 12:
                return head.strip(), True

    return q, False


def _row_dict_for_anomalies(q: Any, overrides: Optional[dict] = None) -> dict:
    d = {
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
    if overrides:
        d.update(overrides)
    return d


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 1A bank remediation (dry-run by default).")
    parser.add_argument("--apply", action="store_true", help="Commit changes to the database.")
    args = parser.parse_args()

    _ensure_database_url()

    from sqlalchemy import func, text
    from backend.app.database import SessionLocal
    from backend.app.models.document import Document
    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    from backend.app.models.question import Question
    from backend.app.models.question_meta import QuestionRepeat
    from backend.app.services import trash
    from backend.app.services.deduplication.deduplicator import Deduplicator
    from backend.app.services.ingestion.anomaly_rules import detect_anomalies
    from backend.app.services.question_meta_service import add_repeat
    from backend.app.services.review_queue import well_tagged_ids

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

        qmeta_rows = db.query(QshalaQuestionMetadata).all()
        qmeta_by_qid: Dict[str, dict] = {
            m.question_id: {
                "round_number": m.round_number,
                "question_in_round": m.question_in_round,
                "question_number": m.question_number,
            }
            for m in qmeta_rows
        }

        def _bucket(q_id: str, fmt_hold: bool, q_text: str, ans: str, dup_status: Optional[str]) -> str:
            if dup_status == "POSSIBLE_DUPLICATE":
                return "possible_duplicate"
            if fmt_hold or not (q_text or "").strip() or not (ans or "").strip():
                return "format_review"
            if q_id not in well_tagged:
                return "tag_review"
            return "trusted"

        before_counts = defaultdict(int)
        for q in questions:
            before_counts[_bucket(q.id, bool(q.format_needs_review), q.question_text, q.answer, q.duplicate_status)] += 1

        # Simulated / pending state per question
        sim_text: Dict[str, str] = {q.id: q.question_text or "" for q in questions}
        sim_payload: Dict[str, Any] = {q.id: q.format_payload for q in questions}
        sim_hold: Dict[str, bool] = {q.id: bool(q.format_needs_review) for q in questions}
        sim_hash: Dict[str, str] = {q.id: q.content_hash or "" for q in questions}
        sim_dup_status: Dict[str, str] = {q.id: q.duplicate_status or "UNIQUE" for q in questions}

        cleaned_list_it: List[Tuple[str, str, str]] = []
        backfilled_arrange: List[str] = []
        newly_held: List[Tuple[str, List[str], str]] = []
        newly_released: List[Tuple[str, str]] = []
        rehashed_ids: List[str] = []

        # Step 1 & 2: Clean LIST_IT leaks, backfill ARRANGE_ORDER payload.answer, re-run anomaly_rules
        for q in questions:
            changed_text = False
            if q.question_format == "LIST_IT":
                new_q, changed_text = _strip_list_it_leak(sim_text[q.id], q.answer or "", q.format_payload)
                if changed_text:
                    cleaned_list_it.append((q.id, sim_text[q.id][:80], new_q[:80]))
                    sim_text[q.id] = new_q

            if q.question_format == "ARRANGE_ORDER" and isinstance(q.format_payload, dict):
                if "answer" not in q.format_payload and (q.answer or "").strip():
                    new_p = dict(q.format_payload)
                    new_p["answer"] = q.answer
                    sim_payload[q.id] = new_p
                    backfilled_arrange.append(q.id)

            row_d = _row_dict_for_anomalies(
                q,
                overrides={"question_text": sim_text[q.id], "format_payload": sim_payload[q.id]},
            )
            anoms = detect_anomalies(row_d)
            high_codes = [a.code for a in anoms if str(getattr(a, "severity", "")).upper() == "HIGH"]

            if high_codes and not sim_hold[q.id]:
                sim_hold[q.id] = True
                newly_held.append((q.id, high_codes, sim_text[q.id][:80]))
            elif changed_text and sim_hold[q.id] and not high_codes:
                sim_hold[q.id] = False
                newly_released.append((q.id, sim_text[q.id][:80]))

            media_refs = list(dict.fromkeys((q.question_images or []) + (q.image_refs or [])))
            new_h = Deduplicator.compute_hash(
                sim_text[q.id],
                q.answer or "",
                media_refs=media_refs,
                question_format=q.question_format,
            )
            if new_h != sim_hash[q.id]:
                sim_hash[q.id] = new_h
                rehashed_ids.append(q.id)

        # Step 3: Exact content_hash duplicate groups
        by_hash: Dict[str, List[Question]] = defaultdict(list)
        for q in questions:
            by_hash[sim_hash[q.id]].append(q)

        def _rank_key(q: Question) -> Tuple[int, int, int, str]:
            is_trusted = 0 if _bucket(q.id, sim_hold[q.id], sim_text[q.id], q.answer or "", sim_dup_status[q.id]) == "trusted" else 1
            is_unique = 0 if sim_dup_status[q.id] == "UNIQUE" else 1
            is_tagged = 0 if q.id in well_tagged else 1
            return (is_trusted, is_unique, is_tagged, str(q.created_at or ""), q.id)

        to_delete_ids: Set[str] = set()
        exact_groups_resolved = 0
        repeats_to_add: List[Tuple[Question, Question]] = []

        for h, grp in by_hash.items():
            if len(grp) <= 1:
                continue
            exact_groups_resolved += 1
            grp_sorted = sorted(grp, key=_rank_key)
            canon = grp_sorted[0]
            for dup in grp_sorted[1:]:
                to_delete_ids.add(dup.id)
                if dup.document_id != canon.document_id:
                    repeats_to_add.append((canon, dup))

        # Step 4: Conflicting-answer clusters (same normalized question_text + media signature, different answer)
        by_q_sig: Dict[str, List[Question]] = defaultdict(list)
        for q in questions:
            if q.id in to_delete_ids:
                continue
            qn = Deduplicator.canonicalize_text(sim_text[q.id])
            if not qn:
                continue
            media_refs = sorted({str(r).strip() for r in ((q.question_images or []) + (q.image_refs or [])) if str(r).strip()})
            fmt_up = (q.question_format or "").upper()
            is_generic_visual = (
                qn in Deduplicator._GENERIC_VISUAL_PROMPTS
                or len(qn.split()) < 6
                or fmt_up in ("CONNECT", "CONNECT_4", "IMAGE_REVEAL")
            )
            if is_generic_visual and not media_refs:
                # Generic visual prompt with no media attached cannot reliably collide across distinct answers
                continue
            sig = f"{qn}||{'|'.join(media_refs)}" if (is_generic_visual and media_refs) else qn
            by_q_sig[sig].append(q)

        conflict_clusters = 0
        flagged_conflict_ids: List[Tuple[str, str, str]] = []
        for sig, grp in by_q_sig.items():
            if len(grp) <= 1:
                continue
            distinct_answers = {_norm_text(q.answer) for q in grp if _norm_text(q.answer)}
            if len(distinct_answers) <= 1:
                continue
            conflict_clusters += 1
            grp_sorted = sorted(grp, key=_rank_key)
            canon = grp_sorted[0]
            for sec in grp_sorted[1:]:
                if sim_dup_status[sec.id] != "POSSIBLE_DUPLICATE":
                    sim_dup_status[sec.id] = "POSSIBLE_DUPLICATE"
                    flagged_conflict_ids.append((sec.id, canon.id, sim_text[sec.id][:70]))

        # Step 5: Document.question_count drift check
        doc_counts_actual: Dict[str, int] = defaultdict(int)
        for q in questions:
            if q.id not in to_delete_ids and q.document_id:
                doc_counts_actual[q.document_id] += 1
        docs: List[Document] = db.query(Document).all()
        drifted_docs = [
            (d.id, d.title, d.question_count or 0, doc_counts_actual.get(d.id, 0))
            for d in docs
            if (d.question_count or 0) != doc_counts_actual.get(d.id, 0)
        ]

        after_counts = defaultdict(int)
        for q in questions:
            if q.id in to_delete_ids:
                continue
            after_counts[_bucket(q.id, sim_hold[q.id], sim_text[q.id], q.answer or "", sim_dup_status[q.id])] += 1

        # Print report
        mode = "APPLY" if args.apply else "DRY-RUN"
        print(f"=== Wave 1A Remediation ({mode}) ===")
        print(f"Total active questions: {len(questions)} -> {len(questions) - len(to_delete_ids)}")
        print(f"LIST_IT question_text cleaned: {len(cleaned_list_it)}")
        print(f"ARRANGE_ORDER payload.answer backfilled: {len(backfilled_arrange)}")
        print(f"Content hashes recomputed: {len(rehashed_ids)}")
        print(f"Exact duplicate groups resolved: {exact_groups_resolved} (rows to trash+delete: {len(to_delete_ids)}, repeats to link: {len(repeats_to_add)})")
        print(f"Conflicting-answer clusters: {conflict_clusters} (rows newly flagged POSSIBLE_DUPLICATE: {len(flagged_conflict_ids)})")
        print(f"Document.question_count drifted decks: {len(drifted_docs)}")
        print()
        print("--- Needs Review Impact (Before -> After) ---")
        for k in ("trusted", "format_review", "tag_review", "possible_duplicate"):
            b = before_counts[k]
            a = after_counts[k]
            diff = a - b
            sign = "+" if diff > 0 else ""
            print(f"  {k:20s}: {b:5d} -> {a:5d} ({sign}{diff})")
        print(f"  Newly held (format_needs_review=True): {len(newly_held)}")
        for qid, codes, snip in newly_held[:5]:
            print(f"    - {qid[:8]} {codes} | {snip}")
        print(f"  Newly released (format_needs_review=False): {len(newly_released)}")
        for qid, snip in newly_released[:5]:
            print(f"    - {qid[:8]} | {snip}")
        if cleaned_list_it:
            print("  Sample cleaned LIST_IT rows:")
            for qid, old_s, new_s in cleaned_list_it[:5]:
                print(f"    - {qid[:8]} | '{old_s}' -> '{new_s}'")
        if flagged_conflict_ids:
            print("  Sample conflicting-answer rows flagged POSSIBLE_DUPLICATE:")
            for sec_id, canon_id, snip in flagged_conflict_ids[:5]:
                print(f"    - {sec_id[:8]} (of {canon_id[:8]}) | {snip}")

        if not args.apply:
            return 0

        # Apply changes transactionally
        q_by_id = {q.id: q for q in questions}
        for qid, _, _ in cleaned_list_it:
            q_by_id[qid].question_text = sim_text[qid]
        for qid in backfilled_arrange:
            q_by_id[qid].format_payload = sim_payload[qid]
        for q in questions:
            if q.id not in to_delete_ids:
                q.format_needs_review = sim_hold[q.id]
                q.content_hash = sim_hash[q.id]
                q.duplicate_status = sim_dup_status[q.id]

        # Flag duplicate_of_id for conflicting-answer secondaries
        for sec_id, canon_id, _ in flagged_conflict_ids:
            q_by_id[sec_id].duplicate_of_id = canon_id
            q_by_id[sec_id].duplicate_similarity = 1.0

        # Link repeats before deleting duplicate copies
        for canon, dup in repeats_to_add:
            rep = add_repeat(
                db,
                canon,
                dup.document_id,
                qmeta_by_qid.get(dup.id),
                dup.source_slide_range,
                match_type="EXACT",
                actor="wave1a_remediation",
            )
            if rep is not None:
                canon.occurrence_count = (canon.occurrence_count or 1) + 1
                decks = list(canon.provenance_decks or [])
                if dup.document_id and dup.document_id not in decks:
                    decks.append(dup.document_id)
                canon.provenance_decks = decks

        if to_delete_ids:
            del_list = sorted(to_delete_ids)
            sid = trash.snapshot_questions(db, label="wave1a_exact_dedup", question_ids=del_list)
            print(f"Trash snapshot created: {sid}")
            # Clear self-referential duplicate_of_id pointing to deleted rows
            db.query(Question).filter(Question.duplicate_of_id.in_(del_list)).update(
                {"duplicate_of_id": None}, synchronize_session=False
            )
            db.query(QuestionRepeat).filter(QuestionRepeat.question_id.in_(del_list)).delete(synchronize_session=False)
            db.query(Question).filter(Question.id.in_(del_list)).delete(synchronize_session=False)

        for doc_id, _, _, actual in drifted_docs:
            db.query(Document).filter(Document.id == doc_id).update({"question_count": actual}, synchronize_session=False)

        db.commit()
        print("Wave 1A remediation committed successfully.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
