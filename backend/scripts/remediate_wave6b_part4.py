"""Wave 6B Part 4 Neon Remediation (Dry-Run by default via SET TRANSACTION READ ONLY; --apply to persist):
1. Deduplicate extra (question_id, document_id) rows in question_repeats and sync occurrence_count + provenance_decks
2. Flatten chained duplicate_of_id pointers to their canonical UNIQUE root
3. Resolve NULL/dangling duplicate_of_id POSSIBLE_DUPLICATE and CONFIRMED_DUPLICATE rows against active UNIQUE targets
   (resetting unmatchable orphaned rows to UNIQUE)
4. Re-validate existing POSSIBLE_DUPLICATE pairs with hardened is_plausible_semantic_duplicate() (unflagging false-positive disjoint pairs)
5. Detect & link uncaught cross-deck exact/semantic duplicates inside trusted (CONNECT & >=0.95 high-confidence semantic pairs) as POSSIBLE_DUPLICATE
6. Run canonicalize_question_orm() across all rows to quarantine exact VISUAL_ANSWER_IN_IMAGE leaks (HIGH) to format_review
   and stamp partial VISUAL_ANSWER_PARTIAL_OCR (MEDIUM) as a separate review batch
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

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
    from backend.app.models.document import Document
    from backend.app.models.question import Question
    from backend.app.models.question_meta import QuestionRepeat
    from backend.app.services.deduplication.deduplicator import Deduplicator
    from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm

    if not apply:
        try:
            db.execute(text("SET TRANSACTION READ ONLY"))
        except Exception:
            pass

    active_doc_ids = {r[0] for r in db.query(Document.id).all()}
    questions = db.query(Question).all()
    by_id: Dict[str, Question] = {q.id: q for q in questions}
    repeats = db.query(QuestionRepeat).all()

    stats: Counter = Counter()

    # 1. Deduplicate question_repeats (question_id, document_id) + sync occurrence_count/provenance_decks
    rep_groups: Dict[Tuple[str, str], List[QuestionRepeat]] = defaultdict(list)
    dup_rep_ids_to_delete: List[str] = []
    valid_repeats_by_qid: Dict[str, List[QuestionRepeat]] = defaultdict(list)

    for rep in repeats:
        if rep.question_id not in by_id or rep.document_id not in active_doc_ids:
            dup_rep_ids_to_delete.append(rep.id)
            stats["orphan_repeats_deleted"] += 1
            continue
        rep_groups[(rep.question_id, rep.document_id)].append(rep)

    for (qid, did), lst in rep_groups.items():
        lst.sort(key=lambda r: (str(r.found_at or ""), str(r.id)))
        keep_rep = lst[0]
        valid_repeats_by_qid[qid].append(keep_rep)
        if len(lst) > 1:
            for extra in lst[1:]:
                dup_rep_ids_to_delete.append(extra.id)
                stats["duplicate_repeats_deleted"] += 1

    if dup_rep_ids_to_delete and apply:
        for i in range(0, len(dup_rep_ids_to_delete), 500):
            chunk = dup_rep_ids_to_delete[i : i + 500]
            db.query(QuestionRepeat).filter(QuestionRepeat.id.in_(chunk)).delete(synchronize_session=False)

    # Recompute occurrence_count & clean provenance_decks after repeat dedup
    for q in questions:
        reps = valid_repeats_by_qid.get(q.id, [])
        prov_map: Dict[str, Optional[str]] = {}
        if q.document_id:
            prov_map[q.document_id] = q.slide_id
        for p in q.provenance_decks or []:
            did = p.get("document_id") if isinstance(p, dict) else p
            sid = p.get("slide_id") if isinstance(p, dict) else None
            if isinstance(did, str) and did in active_doc_ids and did not in prov_map:
                prov_map[did] = sid
        for r in reps:
            if r.document_id not in prov_map:
                prov_map[r.document_id] = None
        new_prov = [{"document_id": did, "slide_id": sid} for did, sid in prov_map.items()]
        extra_rep_docs = {r.document_id for r in reps if r.document_id != q.document_id}
        expected_occ = 1 + len(extra_rep_docs)
        if (q.occurrence_count or 1) != expected_occ:
            q.occurrence_count = expected_occ
            stats["occurrence_count_recomputed"] += 1
        if (q.provenance_decks or []) != new_prov:
            q.provenance_decks = new_prov
            stats["provenance_decks_synced"] += 1

    # Prepare normalized active UNIQUE embedding matrix for vector lookups & semantic pair detection
    unique_vec_rows: List[Question] = []
    unique_vecs: List[np.ndarray] = []
    for q in questions:
        if (q.duplicate_status or "UNIQUE") == "UNIQUE" and q.embedding is not None and len(q.embedding) > 0:
            v = np.array(q.embedding, dtype=np.float32)
            n = float(np.linalg.norm(v))
            if n > 0:
                unique_vec_rows.append(q)
                unique_vecs.append(v / n)
    unique_mat = np.vstack(unique_vecs) if unique_vecs else None

    def _find_plausible_unique_target(q: Question, min_thresh: float = 0.92) -> Tuple[Optional[Question], float]:
        # First exact canonical text + answer
        qt_c = Deduplicator.canonicalize_text(q.question_text or "")
        ans_c = Deduplicator.canonicalize_text(q.answer or "")
        if len(qt_c.split()) >= 5 and ans_c:
            for cand in questions:
                if (
                    cand.id != q.id
                    and cand.document_id != q.document_id
                    and (cand.duplicate_status or "UNIQUE") == "UNIQUE"
                    and Deduplicator.canonicalize_text(cand.question_text or "") == qt_c
                    and Deduplicator.canonicalize_text(cand.answer or "") == ans_c
                ):
                    return cand, 1.0
        # Next vector cosine similarity among active UNIQUE rows
        if unique_mat is not None and q.embedding is not None and len(q.embedding) > 0:
            v = np.array(q.embedding, dtype=np.float32)
            nv = float(np.linalg.norm(v))
            if nv > 0:
                sims = unique_mat @ (v / nv)
                cand_idxs = np.where(sims >= min_thresh)[0]
                if len(cand_idxs) > 0:
                    for idx in cand_idxs[np.argsort(sims[cand_idxs])[::-1]]:
                        tgt = unique_vec_rows[idx]
                        if tgt.id == q.id:
                            continue
                        sim = float(sims[idx])
                        if Deduplicator.is_plausible_semantic_duplicate(
                            q.question_text or "", q.answer or "",
                            tgt.question_text or "", tgt.answer or "",
                            sim, min_thresh,
                        ):
                            return tgt, sim
        return None, 0.0

    # 2. Flatten duplicate_of_id chains (up to 6 hops)
    for q in questions:
        st = q.duplicate_status or "UNIQUE"
        if st not in ("POSSIBLE_DUPLICATE", "CONFIRMED_DUPLICATE"):
            continue
        if q.duplicate_of_id and q.duplicate_of_id in by_id:
            curr = by_id[q.duplicate_of_id]
            visited = {q.id, curr.id}
            hops = 0
            while (curr.duplicate_status or "UNIQUE") != "UNIQUE" and curr.duplicate_of_id and curr.duplicate_of_id in by_id and hops < 6:
                nxt = by_id[curr.duplicate_of_id]
                if nxt.id in visited:
                    curr = None
                    break
                visited.add(nxt.id)
                curr = nxt
                hops += 1
            if curr is None or (curr.duplicate_status or "UNIQUE") != "UNIQUE" or curr.id == q.id:
                q.duplicate_of_id = None
                stats["broken_chain_cleared"] += 1
            elif hops > 0 and q.duplicate_of_id != curr.id:
                q.duplicate_of_id = curr.id
                stats["chains_flattened"] += 1

    # 3. Resolve NULL / dangling duplicate_of_id targets on POSSIBLE_DUPLICATE and CONFIRMED_DUPLICATE
    null_target_samples: List[Dict[str, Any]] = []
    for q in questions:
        st = q.duplicate_status or "UNIQUE"
        if st not in ("POSSIBLE_DUPLICATE", "CONFIRMED_DUPLICATE"):
            continue
        if q.duplicate_of_id and q.duplicate_of_id in by_id:
            continue
        tgt, sim = _find_plausible_unique_target(q, Deduplicator.DEFAULT_SEMANTIC_THRESHOLD)
        if tgt is not None:
            q.duplicate_of_id = tgt.id
            q.duplicate_similarity = round(sim, 4)
            stats[f"null_target_relinked_{st}"] += 1
        else:
            q.duplicate_status = "UNIQUE"
            q.duplicate_of_id = None
            q.duplicate_similarity = None
            stats[f"null_target_reset_to_unique_{st}"] += 1
            if len(null_target_samples) < 10:
                null_target_samples.append({"id": q.id, "prev_status": st, "qt": (q.question_text or "")[:55]})

    # 4. Re-validate existing POSSIBLE_DUPLICATE rows with tightened is_plausible_semantic_duplicate()
    disjoint_reset_samples: List[Dict[str, Any]] = []
    for q in questions:
        if q.duplicate_status != "POSSIBLE_DUPLICATE":
            continue
        tgt = by_id.get(q.duplicate_of_id or "")
        if tgt is None:
            q.duplicate_status = "UNIQUE"
            q.duplicate_of_id = None
            q.duplicate_similarity = None
            stats["orphan_possible_reset"] += 1
            continue
        sim = float(q.duplicate_similarity or 0.92)
        # Preserve valid historical 0.85-0.91 duplicates that actually share answers; only reset
        # disjoint-answer, empty-target, or sparse-symbolic false positives.
        if not Deduplicator.is_plausible_semantic_duplicate(
            q.question_text or "", q.answer or "",
            tgt.question_text or "", tgt.answer or "",
            sim, min(sim, 0.85),
        ):
            q.duplicate_status = "UNIQUE"
            q.duplicate_of_id = None
            q.duplicate_similarity = None
            stats["disjoint_possible_reset_to_unique"] += 1
            if len(disjoint_reset_samples) < 12:
                disjoint_reset_samples.append({
                    "id": q.id, "sim": sim,
                    "ans": (q.answer or "")[:30], "tgt_ans": (tgt.answer or "")[:30],
                })

    # 5. Detect & flag uncaught cross-deck duplicates inside trusted
    # 5a. Exact canonical (qt, ans, fmt) Connect/visual/generic duplicates
    trusted_unique = [
        q for q in questions
        if not q.format_needs_review and (q.duplicate_status or "UNIQUE") == "UNIQUE"
    ]
    conn_groups: Dict[Tuple[str, str], List[Question]] = defaultdict(list)
    for q in trusted_unique:
        k_qt = Deduplicator.canonicalize_text(q.question_text or "")
        k_ans = Deduplicator.canonicalize_text(q.answer or "")
        if len(k_qt.split()) >= 5 and len(k_ans) >= 4:
            conn_groups[(k_qt, k_ans)].append(q)

    newly_flagged_dups: List[Dict[str, Any]] = []
    flagged_ids = set()
    for (k_qt, k_ans), grp in conn_groups.items():
        if len(grp) < 2:
            continue
        # Only across distinct documents (same-doc repeats should stay reviewed separately or matched)
        grp.sort(key=lambda x: (str(x.created_at or ""), str(x.id)))
        canon = grp[0]
        for dup in grp[1:]:
            if dup.document_id == canon.document_id:
                continue
            dup.duplicate_status = "POSSIBLE_DUPLICATE"
            dup.duplicate_of_id = canon.id
            dup.duplicate_similarity = 1.0
            flagged_ids.add(dup.id)
            stats["trusted_exact_text_dups_flagged"] += 1
            if len(newly_flagged_dups) < 15:
                newly_flagged_dups.append({"id": dup.id, "of": canon.id, "sim": 1.0, "ans": (dup.answer or "")[:35]})

    # 5b. High-confidence (>= 0.95) semantic duplicates remaining in trusted (excluding already flagged)
    sem_candidates = [
        q for q in trusted_unique
        if q.id not in flagged_ids
        and q.embedding is not None
        and len(q.embedding) > 0
        and (q.embedding_model or "") != "LocalEmbeddingProvider"
    ]
    if sem_candidates:
        sem_vecs = []
        sem_rows: List[Question] = []
        for q in sem_candidates:
            v = np.array(q.embedding, dtype=np.float32)
            nv = float(np.linalg.norm(v))
            if nv > 0:
                sem_vecs.append(v / nv)
                sem_rows.append(q)
        if sem_vecs:
            smat = np.vstack(sem_vecs)
            sims = smat @ smat.T
            np.fill_diagonal(sims, 0.0)
            hi_pairs = np.argwhere(sims >= 0.95)
            # Build oldest-wins canonical link
            pair_list: List[Tuple[float, Question, Question]] = []
            for i, j in hi_pairs:
                if i >= j:
                    continue
                q1, q2 = sem_rows[i], sem_rows[j]
                if q1.document_id == q2.document_id:
                    continue
                s = float(sims[i, j])
                if Deduplicator.is_plausible_semantic_duplicate(
                    q1.question_text or "", q1.answer or "",
                    q2.question_text or "", q2.answer or "",
                    s, 0.95,
                ):
                    if (str(q1.created_at or ""), str(q1.id)) <= (str(q2.created_at or ""), str(q2.id)):
                        pair_list.append((s, q1, q2))
                    else:
                        pair_list.append((s, q2, q1))
            pair_list.sort(key=lambda t: (-t[0], str(t[2].id)))
            for s, canon, dup in pair_list:
                if (
                    dup.id in flagged_ids
                    or canon.id in flagged_ids
                    or (canon.duplicate_status or "UNIQUE") != "UNIQUE"
                    or (dup.duplicate_status or "UNIQUE") != "UNIQUE"
                ):
                    continue
                dup.duplicate_status = "POSSIBLE_DUPLICATE"
                dup.duplicate_of_id = canon.id
                dup.duplicate_similarity = round(s, 4)
                flagged_ids.add(dup.id)
                stats["trusted_semantic_dups_flagged"] += 1
                if len(newly_flagged_dups) < 25:
                    newly_flagged_dups.append({"id": dup.id, "of": canon.id, "sim": round(s, 4), "ans": (dup.answer or "")[:35]})

    # Ensure zero remaining 1-hop chains created during Step 5
    for q in questions:
        st = q.duplicate_status or "UNIQUE"
        if st in ("POSSIBLE_DUPLICATE", "CONFIRMED_DUPLICATE") and q.duplicate_of_id and q.duplicate_of_id in by_id:
            curr = by_id[q.duplicate_of_id]
            visited = {q.id, curr.id}
            hops = 0
            while (curr.duplicate_status or "UNIQUE") != "UNIQUE" and curr.duplicate_of_id and curr.duplicate_of_id in by_id and hops < 6:
                nxt = by_id[curr.duplicate_of_id]
                if nxt.id in visited:
                    break
                visited.add(nxt.id)
                curr = nxt
                hops += 1
            if hops > 0 and (curr.duplicate_status or "UNIQUE") == "UNIQUE" and q.duplicate_of_id != curr.id:
                q.duplicate_of_id = curr.id
                stats["chains_flattened"] += 1

    # 6. Visual Answer-Leak Sweep & Re-Canonicalization
    has_emb_ids = {q.id for q in questions if q.embedding is not None}
    visual_exact_samples: List[Dict[str, Any]] = []
    visual_partial_samples: List[Dict[str, Any]] = []

    for q in questions:
        orig_rev = bool(q.format_needs_review)
        orig_anom = list(q.anomalies_json or [])
        is_reviewed = (
            isinstance(q.format_payload, dict)
            and isinstance(q.format_payload.get("extraction"), dict)
            and q.format_payload["extraction"].get("reviewed") is True
        )
        codes = canonicalize_question_orm(
            q,
            has_embedding=(q.id in has_emb_ids),
            preserve_human_release=is_reviewed,
        )
        if list(q.anomalies_json or []) != orig_anom:
            stats["anomalies_json_updated"] += 1
        if "VISUAL_ANSWER_IN_IMAGE" in codes and not orig_rev and q.format_needs_review:
            stats["visual_exact_ocr_quarantined"] += 1
            if len(visual_exact_samples) < 15:
                visual_exact_samples.append({"id": q.id, "ans": (q.answer or "")[:40], "qt": (q.question_text or "")[:55]})
        if "VISUAL_ANSWER_PARTIAL_OCR" in codes:
            stats["visual_partial_ocr_flagged_medium"] += 1
            if len(visual_partial_samples) < 15:
                visual_partial_samples.append({"id": q.id, "ans": (q.answer or "")[:40], "qt": (q.question_text or "")[:55]})

    if apply:
        db.commit()
    else:
        db.rollback()

    return {
        "mode": "apply" if apply else "dry_run",
        "total_scanned": len(questions),
        "stats": dict(stats),
        "null_target_samples": null_target_samples,
        "disjoint_reset_samples": disjoint_reset_samples,
        "newly_flagged_dups": newly_flagged_dups,
        "visual_exact_samples": visual_exact_samples,
        "visual_partial_samples": visual_partial_samples,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 6B Part 4 remediation")
    parser.add_argument("--apply", action="store_true", help="Persist changes to database (default: dry-run)")
    parser.add_argument("--dry-run", action="store_true", help="Run read-only audit and preview changes")
    args = parser.parse_args()
    apply = bool(args.apply and not args.dry_run)

    _ensure_database_url()
    from backend.app.database import SessionLocal

    db = SessionLocal()
    try:
        report = run_remediation(db, apply=apply)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
