"""Wave 2 Bank Remediation: Decorative Logos, Format Payloads, ARRANGE_ORDER & Labels.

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


def _parse_slide_range(rng: Optional[str]) -> List[int]:
    if not rng:
        return []
    import re
    m = re.search(r"(\d+)\s*[-–]\s*(\d+)", rng)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if a <= b and (b - a) <= 30:
            return list(range(a, b + 1))
    m1 = re.search(r"(\d+)", rng)
    return [int(m1.group(1))] if m1 else []


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 2 bank remediation (dry-run by default).")
    parser.add_argument("--apply", action="store_true", help="Commit changes to the database.")
    args = parser.parse_args()

    _ensure_database_url()

    from sqlalchemy import text
    from backend.app.database import SessionLocal
    from backend.app.models.document import Document, Slide
    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    from backend.app.models.question import Question
    from backend.app.services.ingestion.anomaly_rules import detect_anomalies
    from backend.app.services.ingestion.format_extractors import _EXTRACTORS, Ctx, with_shapes
    from backend.app.services.ingestion.question_normalizer import FORMAT_ALIASES
    from backend.app.services.ingestion.slide_roles import DeckAnalysis, Unit
    from backend.app.services.question_meta_service import infer_media_type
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

        # 1. Detect repeating decorative template PNGs (>= 10 questions in same document)
        doc_img_counts: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for q in questions:
            if not q.document_id:
                continue
            seen_on_q: Set[str] = set()
            for col in (q.question_images, q.answer_images, q.image_refs):
                for u in (col or []):
                    if isinstance(u, str) and u.strip():
                        seen_on_q.add(u.strip())
            for u in seen_on_q:
                doc_img_counts[q.document_id][u] += 1

        repeated_by_doc: Dict[str, Set[str]] = {
            doc_id: {u for u, cnt in counts.items() if cnt >= 10}
            for doc_id, counts in doc_img_counts.items()
        }

        logo_cleaned: List[Tuple[str, int]] = []
        format_canonicalized: List[Tuple[str, str, str]] = []
        payload_repaired: List[Tuple[str, str, str]] = []
        newly_held: List[Tuple[str, List[str], str]] = []
        newly_released: List[Tuple[str, str, str]] = []

        # Preload slides only for documents that need payload repair
        repair_candidate_docs: Set[str] = set()
        for q in questions:
            fmt = q.question_format or ""
            p = q.format_payload
            needs_payload_fix = (
                (fmt in ("CONNECT", "CONNECT_4", "STEPPED_CLUE", "LIST_IT", "IMAGE_REVEAL", "ARRANGE_ORDER")
                 and not (isinstance(p, dict) and isinstance(p.get("extraction"), dict)))
                or (fmt == "ARRANGE_ORDER" and isinstance(p, dict) and p.get("order_source") == "none")
                or (fmt == "STEPPED_CLUE" and isinstance(p, dict) and len(p.get("clues") or []) < 2)
                or (fmt in ("CONNECT", "CONNECT_4") and isinstance(p, dict) and len(p.get("items") or []) < 2)
            )
            if needs_payload_fix and q.document_id:
                repair_candidate_docs.add(q.document_id)

        slides_by_doc: Dict[str, Dict[int, dict]] = defaultdict(dict)
        if repair_candidate_docs:
            for sl in db.query(Slide).filter(Slide.document_id.in_(list(repair_candidate_docs))).all():
                slides_by_doc[sl.document_id][sl.slide_number] = {
                    "slide_number": sl.slide_number,
                    "title": sl.title or "",
                    "extracted_text": sl.extracted_text or "",
                    "speaker_notes": sl.speaker_notes or "",
                    "image_paths": sl.image_paths or [],
                    "has_timer": False,
                    "timer_seconds": None,
                }

        sim_q_imgs: Dict[str, List[str]] = {q.id: list(q.question_images or []) for q in questions}
        sim_a_imgs: Dict[str, List[str]] = {q.id: list(q.answer_images or []) for q in questions}
        sim_img_refs: Dict[str, List[str]] = {q.id: list(q.image_refs or []) for q in questions}
        sim_fmt: Dict[str, str] = {q.id: q.question_format or "STANDARD_QA" for q in questions}
        sim_payload: Dict[str, Any] = {q.id: q.format_payload for q in questions}
        sim_ans: Dict[str, str] = {q.id: q.answer or "" for q in questions}
        sim_hold: Dict[str, bool] = {q.id: bool(q.format_needs_review) for q in questions}

        for q in questions:
            modified = False
            # Strip repeating template logos
            rep_set = repeated_by_doc.get(q.document_id or "", set())
            if rep_set:
                nq = [u for u in sim_q_imgs[q.id] if u not in rep_set]
                na = [u for u in sim_a_imgs[q.id] if u not in rep_set]
                nr = [u for u in sim_img_refs[q.id] if u not in rep_set]
                removed = (len(sim_q_imgs[q.id]) - len(nq)) + (len(sim_a_imgs[q.id]) - len(na)) + (len(sim_img_refs[q.id]) - len(nr))
                if removed > 0:
                    sim_q_imgs[q.id] = nq
                    sim_a_imgs[q.id] = na
                    sim_img_refs[q.id] = nr
                    logo_cleaned.append((q.id, removed))
                    modified = True

            # Canonicalize legacy format labels
            if sim_fmt[q.id] in FORMAT_ALIASES:
                old_f = sim_fmt[q.id]
                new_f = FORMAT_ALIASES[old_f]
                sim_fmt[q.id] = new_f
                format_canonicalized.append((q.id, old_f, new_f))
                modified = True

            # Attempt format payload repair from stored Slide rows
            fmt = sim_fmt[q.id]
            p = sim_payload[q.id]
            if q.document_id in slides_by_doc and fmt in _EXTRACTORS:
                needs_fix = (
                    not (isinstance(p, dict) and isinstance(p.get("extraction"), dict))
                    or (fmt == "ARRANGE_ORDER" and isinstance(p, dict) and p.get("order_source") == "none")
                    or (fmt == "STEPPED_CLUE" and isinstance(p, dict) and len(p.get("clues") or []) < 2)
                    or (fmt == "CONNECT" and isinstance(p, dict) and len(p.get("items") or []) < 2)
                )
                if needs_fix:
                    s_nums = _parse_slide_range(q.source_slide_range)
                    doc_slides = slides_by_doc[q.document_id]
                    q_slide_objs = [with_shapes(doc_slides[n]) for n in s_nums if n in doc_slides]
                    if q_slide_objs:
                        q_slide_objs = [with_shapes(s) for s in q_slide_objs]
                        ans_no = (s_nums[-1] + 1) if s_nums and (s_nums[-1] + 1) in doc_slides else None
                        by_no = {s["slide_number"]: s for s in q_slide_objs}
                        if ans_no is not None:
                            by_no[ans_no] = with_shapes(doc_slides[ans_no])
                        unit = Unit(
                            index=0,
                            content_slides=[s["slide_number"] for s in q_slide_objs],
                            marker_slide=None,
                            answer_slide=ans_no,
                            extra_answer_slides=[],
                            self_contained=False,
                            round_key=None,
                            round_number=q.round_number,
                            round_name=None,
                            section="MAIN",
                            slot=q.slot or "LIVE",
                            play_mode=q.play_mode,
                            team=None,
                            hidden=False,
                        )
                        analysis = DeckAnalysis(roles={}, units=[unit], rounds=[], noise=set())
                        try:
                            from types import SimpleNamespace
                            ext = SimpleNamespace(extract_answer_and_explanation=lambda *a, **kw: (q.answer or "", q.explanation or ""))
                            ctx = Ctx(unit, by_no, analysis, ext)
                            res = _EXTRACTORS[fmt](ctx)
                            new_p = res.get("format_payload")
                            if isinstance(new_p, dict) and isinstance(new_p.get("extraction"), dict):
                                sim_payload[q.id] = new_p
                                if fmt == "ARRANGE_ORDER" and new_p.get("order_source") == "computed" and new_p.get("answer"):
                                    sim_ans[q.id] = new_p["answer"]
                                payload_repaired.append((q.id, fmt, (q.question_text or "")[:60]))
                                modified = True
                        except Exception:
                            pass

            row_d = _row_dict_for_anomalies(
                q,
                overrides={
                    "question_format": sim_fmt[q.id],
                    "format_payload": sim_payload[q.id],
                    "answer": sim_ans[q.id],
                    "question_images": sim_q_imgs[q.id],
                    "answer_images": sim_a_imgs[q.id],
                    "image_refs": sim_img_refs[q.id],
                },
            )
            anoms = detect_anomalies(row_d)
            high_codes = [a.code for a in anoms if str(getattr(a, "severity", "")).upper() == "HIGH"]
            if high_codes and not sim_hold[q.id]:
                sim_hold[q.id] = True
                newly_held.append((q.id, high_codes, (q.question_text or "")[:70]))
            elif modified and sim_hold[q.id] and not high_codes:
                sim_hold[q.id] = False
                newly_released.append((q.id, sim_fmt[q.id], (q.question_text or "")[:70]))

        # Count VIDEO_CUE_NO_VIDEO decks
        video_cue_docs: Dict[str, int] = defaultdict(int)
        for q in questions:
            if (q.question_format == "VIDEO_CLUE" or "video" in (q.question_text or "").lower()) and not (q.video_refs or []) and not (q.question_videos or []):
                if q.document_id:
                    video_cue_docs[q.document_id] += 1

        # Sync QshalaQuestionMetadata.media_type where NONE/NULL despite actual media (post-logo strip)
        meta_rows = {m.question_id: m for m in db.query(QshalaQuestionMetadata).all()}
        media_type_updates: List[Tuple[str, str, str]] = []
        media_type_breakdown: Dict[str, int] = defaultdict(int)
        for q in questions:
            m = meta_rows.get(q.id)
            if m is None or "media_type" in (m.manual_fields or []):
                continue
            cur = (m.media_type or "NONE").strip().upper()
            inferred = infer_media_type(
                {
                    "question_videos": q.question_videos,
                    "video_refs": q.video_refs,
                    "answer_videos": q.answer_videos,
                    "question_audio": q.question_audio,
                    "audio_refs": q.audio_refs,
                    "answer_audio": q.answer_audio,
                    "question_images": sim_q_imgs[q.id],
                    "image_refs": sim_img_refs[q.id],
                    "answer_images": sim_a_imgs[q.id],
                }
            )
            if cur in ("", "NONE", "NULL") and inferred != "NONE":
                media_type_updates.append((q.id, m.media_type or "NONE", inferred))
                media_type_breakdown[inferred] += 1

        after_counts = defaultdict(int)
        for q in questions:
            after_counts[_bucket(q.id, sim_hold[q.id], q.question_text, sim_ans[q.id], q.duplicate_status)] += 1

        mode = "APPLY" if args.apply else "DRY-RUN"
        print(f"=== Wave 2 Remediation ({mode}) ===")
        print(f"Total active questions: {len(questions)}")
        print(f"Questions stripped of repeating template logos (>=10x/deck): {len(logo_cleaned)}")
        print(f"Legacy format labels canonicalized (AUDIO_CLUE/CONNECT_4): {len(format_canonicalized)}")
        print(f"Format payloads repaired from stored slides: {len(payload_repaired)}")
        print(f"Metadata media_type synced (NONE/NULL -> IMAGE/AUDIO/VIDEO): {len(media_type_updates)} {dict(media_type_breakdown)}")
        print(f"Decks with video cues missing video files (for R2/SharePoint re-ingest): {len(video_cue_docs)}")
        print()
        print("--- Needs Review Impact (Before -> After) ---")
        for k in ("trusted", "format_review", "tag_review", "possible_duplicate", "confirmed_duplicate"):
            b = before_counts[k]
            a = after_counts[k]
            diff = a - b
            sign = "+" if diff > 0 else ""
            print(f"  {k:20s}: {b:5d} -> {a:5d} ({sign}{diff})")
        print(f"  Newly held (format_needs_review=True): {len(newly_held)}")
        print(f"  Newly released (format_needs_review=False): {len(newly_released)}")
        for qid, fmt, snip in newly_released[:8]:
            print(f"    - {qid[:8]} [{fmt}] | {snip}")

        if not args.apply:
            return 0

        q_by_id = {q.id: q for q in questions}
        for qid, _ in logo_cleaned:
            q_by_id[qid].question_images = sim_q_imgs[qid]
            q_by_id[qid].answer_images = sim_a_imgs[qid]
            q_by_id[qid].image_refs = sim_img_refs[qid]
        for qid, _, _ in format_canonicalized:
            q_by_id[qid].question_format = sim_fmt[qid]
        for qid, _, _ in payload_repaired:
            q_by_id[qid].format_payload = sim_payload[qid]
            q_by_id[qid].answer = sim_ans[qid]
        for qid, _, new_mt in media_type_updates:
            meta_rows[qid].media_type = new_mt
        for q in questions:
            q.format_needs_review = sim_hold[q.id]

        db.commit()
        print("Wave 2 remediation committed successfully.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
