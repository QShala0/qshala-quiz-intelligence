"""Read-only 6-Dimension Bank Invariant Audit for QShala Quiz Intelligence.

Measures:
  1. Text & Answer Integrity
  2. Media & Visual Role Integrity
  3. Structural & Format Payload Integrity
  4. Slide Boundary & Coverage Integrity
  5. Cross-Bank Deduplication & Provenance Integrity
  6. Tagging, Metadata, Embeddings & Count Integrity

Strictly read-only (SET TRANSACTION READ ONLY). Supports --json and --strict.
Never prints DATABASE_URL or secrets.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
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


def _strs(vals: Any) -> List[str]:
    return [v.strip() for v in (vals or []) if isinstance(v, str) and v.strip()]


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", (s or "").lower())).strip()


def run_audit(db: Any) -> Dict[str, Any]:
    from sqlalchemy import text
    from sqlalchemy.orm import defer
    from backend.app.models.document import Document, Slide
    from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag
    from backend.app.models.question import Question
    from backend.app.models.question_meta import QuestionRepeat
    from backend.app.services.deduplication.deduplicator import Deduplicator
    from backend.app.services.ingestion.anomaly_rules import detect_anomalies
    from backend.app.services.ingestion.canonical_gate import stale_hold_reason
    from backend.app.services.question_meta_service import infer_media_type
    from backend.app.services.review_queue import trusted_question_clause, well_tagged_ids

    try:
        db.execute(text("SET TRANSACTION READ ONLY"))
    except Exception:
        pass

    docs = db.query(Document).all()
    questions = db.query(Question).options(defer(Question.embedding)).all()
    has_emb_ids = {r[0] for r in db.query(Question.id).filter(Question.embedding.isnot(None)).all()}
    wt_ids = {r[0] for r in db.query(Question.id).filter(Question.id.in_(well_tagged_ids())).all()}
    sql_trusted_ids = {r[0] for r in db.query(Question.id).filter(trusted_question_clause()).all()}

    all_tag_qids = {r[0] for r in db.query(QshalaTag.question_id).distinct().all()}
    confirmed_tag_qids = {r[0] for r in db.query(QshalaTag.question_id).filter(QshalaTag.status == "confirmed").distinct().all()}
    draft_only_qids = all_tag_qids - confirmed_tag_qids
    untagged_qids = {q.id for q in questions} - all_tag_qids

    meta_by_qid = {m.question_id: m for m in db.query(QshalaQuestionMetadata).all()}
    repeat_rows = db.query(QuestionRepeat.question_id, QuestionRepeat.document_id, QuestionRepeat.slide_range).all()
    repeat_qids = {r[0] for r in repeat_rows}

    slides = db.query(Slide.id, Slide.document_id, Slide.slide_type, Slide.slide_number, Slide.extracted_text).all()
    slide_type_by_id = {s[0]: (s[2] or "") for s in slides}

    def _cover(target: set, document_id: Any, rng: Any) -> None:
        nums = [int(n) for n in re.findall(r"\d+", rng or "")]
        if len(nums) >= 2 and nums[-1] >= nums[0] and nums[-1] - nums[0] <= 40:
            for sn in range(nums[0], nums[-1] + 1):
                target.add((document_id, sn))
        elif len(nums) == 1:
            target.add((document_id, nums[0]))

    covered_doc_nums = set()
    for q in questions:
        _cover(covered_doc_nums, q.document_id, q.source_slide_range)
    # A slide whose question was folded into a question from another deck is recorded as a repeat, not a new row.
    covered_by_repeat = set()
    for _qid, rdoc, rrange in repeat_rows:
        _cover(covered_by_repeat, rdoc, rrange)
    # Text already stored in some question (dedup kept the other deck's copy, or a link was never filled in).
    bank_text = "\n".join(_norm(f"{q.question_text or ''} {q.answer or ''}") for q in questions)

    linked_q = {q.slide_id for q in questions if q.slide_id}
    linked_a = {q.answer_slide_id for q in questions if q.answer_slide_id}
    q_slides_total = q_slides_unmapped_raw = q_slides_unmapped = q_slides_by_repeat = q_slides_by_text = 0
    for sid, did, st, snum, stext in slides:
        if (st or "").upper() == "QUESTION":
            q_slides_total += 1
            if sid in linked_q or sid in linked_a or (did, snum) in covered_doc_nums:
                continue
            q_slides_unmapped_raw += 1
            if (did, snum) in covered_by_repeat:
                q_slides_by_repeat += 1
                continue
            key = _norm(stext)[:40]
            if len(key) > 25 and key in bank_text:
                q_slides_by_text += 1
                continue
            q_slides_unmapped += 1

    bad_slide_links = Counter()
    for q in questions:
        if q.slide_id and q.slide_id in slide_type_by_id:
            st = slide_type_by_id[q.slide_id].upper()
            if st in ("TITLE", "SCOREBOARD", "TEAM_INTRO", "RULES", "ANNOUNCEMENT", "AV_TEST"):
                bad_slide_links[st] += 1

    actual_counts = Counter(q.document_id for q in questions if q.document_id)
    drifted_question_count = sum(1 for d in docs if (d.question_count or 0) != actual_counts.get(d.id, 0))

    anom_counts = Counter()
    buckets = Counter()
    high_unflagged_in_trusted = 0
    imageless_visual = mega_connect = tiny_connect = bare_image_reveal = short_stepped = orderless_arrange = 0
    list_it_echo = arrange_echo = inline_meta_leak = underscore_blanks = format_data_drift = 0
    media_type_mismatch_q_only = hash_drift_q_only = 0
    video_cue_docs = set()
    media_cue_no_media = media_cue_no_media_trusted = stale_format_holds = qa_image_overlap = 0
    stale_dup_pointers = possible_dup_below_threshold = 0
    doc_img_freq = defaultdict(Counter)

    for q in questions:
        fmt = q.question_format or ""
        p = q.format_payload if isinstance(q.format_payload, dict) else None
        qt = q.question_text or ""
        ans = q.answer or ""

        if q.duplicate_status == "POSSIBLE_DUPLICATE":
            buckets["possible_duplicate"] += 1
        elif q.duplicate_status == "CONFIRMED_DUPLICATE":
            buckets["confirmed_duplicate"] += 1
        elif q.format_needs_review or not qt.strip() or not ans.strip():
            buckets["format_review"] += 1
        elif q.id not in wt_ids:
            buckets["tag_review"] += 1
        else:
            buckets["trusted"] += 1

        row_d = {
            "id": q.id, "question_text": qt, "answer": ans, "explanation": q.explanation,
            "question_format": fmt, "format_payload": p, "options": q.options,
            "topic": q.topic, "subtopic": q.subtopic,
            "question_images": q.question_images, "answer_images": q.answer_images,
            "image_refs": q.image_refs, "visual_clues": getattr(q, "visual_clues", None),
            "question_audio": q.question_audio,
            "question_videos": q.question_videos, "source_slide_range": q.source_slide_range,
            "video_refs": q.video_refs, "audio_refs": q.audio_refs,
        }
        anoms = detect_anomalies(row_d, has_embedding=(q.id in has_emb_ids))
        high_codes = [a.code for a in anoms if a.severity == "HIGH"]
        for a in anoms:
            anom_counts[f"{a.severity}:{a.code}"] += 1
        if high_codes and q.id in sql_trusted_ids:
            high_unflagged_in_trusted += 1
        if "MEDIA_CUE_NO_MEDIA" in high_codes:
            media_cue_no_media += 1
            media_cue_no_media_trusted += q.id in sql_trusted_ids
        if q.format_needs_review and stale_hold_reason(q, high_codes) is None:
            stale_format_holds += 1
        if set(_strs(q.question_images)) & set(_strs(q.answer_images)):
            qa_image_overlap += 1
        if q.duplicate_of_id and q.duplicate_status not in ("POSSIBLE_DUPLICATE", "CONFIRMED_DUPLICATE"):
            stale_dup_pointers += 1
        if q.duplicate_status == "POSSIBLE_DUPLICATE" and q.duplicate_similarity is not None and q.duplicate_similarity < 0.92:
            possible_dup_below_threshold += 1

        if fmt in ("IMAGE_REVEAL", "CONNECT", "CONNECT_4") and not (q.question_images or []) and (q.answer_images or []):
            imageless_visual += 1
        if fmt in ("CONNECT", "CONNECT_4") and p and isinstance(p.get("items"), list):
            if len(p["items"]) > 10:
                mega_connect += 1
            if len(p["items"]) < 2:
                tiny_connect += 1
        if fmt == "IMAGE_REVEAL" and (not p or not (p.get("reveal_steps") or [])):
            bare_image_reveal += 1
        if fmt == "STEPPED_CLUE" and p and isinstance(p.get("clues"), list) and len(p["clues"]) < 2:
            short_stepped += 1
        if fmt == "ARRANGE_ORDER" and p and (not p.get("correct_order") or p.get("order_source") == "none"):
            orderless_arrange += 1
        if fmt == "LIST_IT" and ans and len(ans) >= 6 and _norm(ans) in _norm(qt):
            list_it_echo += 1
        if fmt == "ARRANGE_ORDER" and p and isinstance(p.get("items"), list) and len(ans) >= 6 and _norm(ans) in _norm(qt):
            arrange_echo += 1
        if re.search(r"(\[\s*slide\s*\d+\s*\]|\[\s*[+\-]\s*\d+\s*/\s*[+\-]\s*\d+\s*\]|\bpoints?\s*[:\-]\s*\d+)", qt, re.I):
            inline_meta_leak += 1
        if re.search(r"_{3,}", qt) and "_____" not in qt:
            underscore_blanks += 1
        if isinstance(q.format_data, dict) and p:
            if q.format_data.get("type") and p.get("type") and q.format_data.get("type") != p.get("type"):
                format_data_drift += 1
        if (fmt == "VIDEO_CLUE" or re.search(r"\b(?:watch|this|following)\s+(?:the\s+)?video\b|\bvideo\s+clue\b", qt, re.I)) and not (q.question_videos or []) and not (q.video_refs or []):
            if q.document_id:
                video_cue_docs.add(q.document_id)

        if q.document_id:
            seen = {u.strip() for col in (q.question_images, q.answer_images, q.image_refs) for u in (col or []) if isinstance(u, str) and u.strip()}
            for u in seen:
                doc_img_freq[q.document_id][u] += 1

        m = meta_by_qid.get(q.id)
        if m is not None and "media_type" not in (m.manual_fields or []):
            if (m.media_type or "NONE").strip().upper() != infer_media_type(q):
                media_type_mismatch_q_only += 1

        if (q.content_hash or "") != Deduplicator.compute_hash(qt, ans, media_refs=q.question_images or [], question_format=fmt):
            hash_drift_q_only += 1

    rep_urls_by_doc = {did: {u for u, c in cnt.items() if c >= 10} for did, cnt in doc_img_freq.items()}
    logo_affected_qs = sum(
        1 for q in questions
        if rep_urls_by_doc.get(q.document_id or "") and any(
            isinstance(u, str) and u.strip() in rep_urls_by_doc[q.document_id]
            for col in (q.question_images, q.answer_images, q.image_refs) for u in (col or [])
        )
    )

    by_hash = defaultdict(list)
    for q in questions:
        if q.content_hash:
            by_hash[q.content_hash].append(q)
    dup_groups = [g for g in by_hash.values() if len(g) > 1]
    dup_groups_no_repeat = [g for g in dup_groups if not any(q.id in repeat_qids for q in g)]

    return {
        "totals": {
            "documents": len(docs),
            "questions": len(questions),
            "trusted": len(sql_trusted_ids),
            "trusted_pct": round(100.0 * len(sql_trusted_ids) / max(1, len(questions)), 2),
            "buckets": dict(buckets),
        },
        "text_and_answer": {
            "list_it_echo": list_it_echo,
            "arrange_echo": arrange_echo,
            "inline_meta_leak": inline_meta_leak,
            "nonstandard_underscore_blanks": underscore_blanks,
        },
        "media_and_visual": {
            "imageless_visual": imageless_visual,
            "logo_affected_qs": logo_affected_qs,
            "video_cue_missing_video_docs": len(video_cue_docs),
            "media_type_mismatch_q_only": media_type_mismatch_q_only,
            "media_cue_no_media": media_cue_no_media,
            "media_cue_no_media_trusted": media_cue_no_media_trusted,
            "qa_image_overlap": qa_image_overlap,
        },
        "format_and_payload": {
            "payload_no_extraction": anom_counts.get("HIGH:PAYLOAD_NO_EXTRACTION", 0),
            "mega_connect": mega_connect,
            "tiny_connect": tiny_connect,
            "bare_image_reveal": bare_image_reveal,
            "short_stepped": short_stepped,
            "orderless_arrange": orderless_arrange,
            "format_data_vs_payload_drift": format_data_drift,
        },
        "slide_boundary_and_coverage": {
            "slides_merged": anom_counts.get("HIGH:SLIDES_MERGED", 0),
            "bad_slide_id_links": dict(bad_slide_links),
            "question_slides_total": q_slides_total,
            "unmapped_question_slides": q_slides_unmapped,
            "unmapped_question_slides_raw": q_slides_unmapped_raw,
            "covered_by_repeat": q_slides_by_repeat,
            "covered_by_bank_text": q_slides_by_text,
        },
        "dedup_and_provenance": {
            "hash_drift_q_only": hash_drift_q_only,
            "exact_hash_dup_groups": len(dup_groups),
            "dup_groups_no_repeat": len(dup_groups_no_repeat),
            "stale_dup_pointers": stale_dup_pointers,
            "possible_dup_below_threshold": possible_dup_below_threshold,
            "confirmed_duplicate_unmerged": buckets.get("confirmed_duplicate", 0),
        },
        "tagging_and_counts": {
            "high_unflagged_in_trusted": high_unflagged_in_trusted,
            "untagged": len(untagged_qids),
            "draft_only": len(draft_only_qids),
            "confirmed_tag": len(confirmed_tag_qids),
            "topic_generic": anom_counts.get("MEDIUM:TOPIC_GENERIC", 0),
            "no_embedding": len(questions) - len(has_emb_ids),
            "drifted_question_count": drifted_question_count,
            "stale_format_holds": stale_format_holds,
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Read-only 6-dimension bank invariant audit.")
    ap.add_argument("--json", action="store_true", help="Emit JSON summary.")
    ap.add_argument("--strict", action="store_true", help="Exit 1 if core invariants fail.")
    args = ap.parse_args()

    _ensure_database_url()
    from backend.app.database import SessionLocal

    db = SessionLocal()
    try:
        report = run_audit(db)
    finally:
        db.close()

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("=== QShala 6-Dimension Bank Invariant Audit ===")
        for section, vals in report.items():
            print(f"[{section}] {vals}")

    if args.strict:
        failed = strict_failures(report)
        if failed:
            print("STRICT FAIL: " + ", ".join(failed), file=sys.stderr)
            return 1
    return 0


# Metrics that must be zero. Report-only metrics (draft_only, unmapped slides, possible duplicates below threshold,
# confirmed duplicates waiting for a person) are left out on purpose: they need review, not a code fix.
STRICT_ZERO = (
    ("tagging_and_counts", "high_unflagged_in_trusted"),
    ("tagging_and_counts", "drifted_question_count"),
    ("tagging_and_counts", "no_embedding"),
    ("tagging_and_counts", "stale_format_holds"),
    ("dedup_and_provenance", "hash_drift_q_only"),
    ("dedup_and_provenance", "dup_groups_no_repeat"),
    ("dedup_and_provenance", "stale_dup_pointers"),
    ("format_and_payload", "format_data_vs_payload_drift"),
    ("media_and_visual", "media_cue_no_media_trusted"),
    ("media_and_visual", "logo_affected_qs"),
    ("media_and_visual", "media_type_mismatch_q_only"),
    ("media_and_visual", "qa_image_overlap"),
)


def strict_failures(report: Dict[str, Any]) -> List[str]:
    failed = [f"{sec}.{key}={report[sec][key]}" for sec, key in STRICT_ZERO if report[sec][key] > 0]
    bad_links = sum(report["slide_boundary_and_coverage"]["bad_slide_id_links"].values())
    if bad_links:
        failed.append(f"slide_boundary_and_coverage.bad_slide_id_links={bad_links}")
    return failed


if __name__ == "__main__":
    raise SystemExit(main())
