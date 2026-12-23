"""Wave 7 Part 5 Neon Remediation (Dry-Run by default via SET TRANSACTION READ ONLY; --apply to persist):
1. Strip within-deck >= 5x repeated logo/template-art URLs across active questions (and flag any
   visual format left image-less as format_needs_review=True / EMPTY_MEDIA_AFTER_LOGO_STRIP).
2. Flag any active question still referencing non-web media (.tif/.tiff/.wmf/.wmv/.avi) into
   format_review (UNSUPPORTED_MEDIA_EXTENSION) so it cannot leak into trusted.
3. Quarantine verified copy/(1)/collateral documents into 30-day Trash (_trash.snapshot), preserving
   FK integrity (skipping any row referenced by quiz_questions).
4. Recover missing questions from genuine zero-question quiz decks (e.g. Bangalore North Zone ZVQ
   Prelims d7383b62, List It Junior d2f5ae10, S9 Insight 1703a857) via updated QuestionExtractor,
   routing all recovered rows to format_needs_review=True (never auto-trusted).
5. Re-sync QshalaQuestionMetadata.media_type, Question.content_hash, and Document.question_count.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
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


_UNSUPPORTED_MEDIA_RE = re.compile(r"\.(?:tiff?|wmf|wmv|avi)(?:$|[?#&])", re.IGNORECASE)
_VISUAL_NEEDING_IMG = {"VISUAL_CLUE", "IMAGE_REVEAL", "CONNECT", "CONNECT_4", "ARRANGE_ORDER"}
_KNOWN_POSTER_MD5S = {"c050197d0f5c8b511e976e3975d4d36f", "6c238a7c740d7aa1b6550a60f1bccd86"}
_QUARANTINE_DOC_RE = re.compile(
    r"(?:^\s*copy\s+of\b|\(\s*\d+\s*\)\.(?:pdf|pptx?)$|\b-\s*copy\b|\bptm\b|\bonboarding\b"
    r"|\btraining\b|\bhandouts?\b|\breference\s+material\b|\bcollaterals?\b)",
    re.IGNORECASE,
)
# Verified recoverable zero-question quiz decks (excludes Classroom/Taboo/Demo activity decks)
_RECOVER_ZERO_Q_PREFIXES = ("d7383b62", "1703a857", "d2f5ae10")


def _strip_urls_from_payload(payload: Any, bad_urls: Set[str]) -> Tuple[Any, bool]:
    if not isinstance(payload, dict) or not bad_urls:
        return payload, False
    changed = False
    new_p = json.loads(json.dumps(payload))

    def _clean_val(v: Any) -> Any:
        nonlocal changed
        if isinstance(v, str):
            if v.strip() in bad_urls:
                changed = True
                return None
            return v
        if isinstance(v, list):
            out = []
            for el in v:
                if isinstance(el, str):
                    if el.strip() in bad_urls:
                        changed = True
                        continue
                    out.append(el)
                elif isinstance(el, dict):
                    cleaned_d = {}
                    for k, dv in el.items():
                        cleaned_d[k] = _clean_val(dv)
                    out.append(cleaned_d)
                else:
                    out.append(el)
            return out
        if isinstance(v, dict):
            return {k: _clean_val(dv) for k, dv in v.items()}
        return v

    res = _clean_val(new_p)
    return res, changed


def _purge_document_after_snapshot(db: Any, doc_id: str) -> None:
    from sqlalchemy import bindparam, inspect as sa_inspect, text

    existing_tables = set(sa_inspect(db.connection()).get_table_names())
    qids = [r[0] for r in db.execute(text("SELECT id FROM questions WHERE document_id = :d"), {"d": doc_id}).fetchall()]
    if qids:
        for tbl in (
            "qshala_tags",
            "qshala_question_metadata",
            "question_topic_paths",
            "question_edit_history",
            "qshala_tag_changes",
        ):
            if tbl in existing_tables:
                stmt = text(f"DELETE FROM {tbl} WHERE question_id IN :qids").bindparams(bindparam("qids", expanding=True))
                db.execute(stmt, {"qids": qids})
        if "question_repeats" in existing_tables:
            stmt_rep = text("DELETE FROM question_repeats WHERE document_id = :d OR question_id IN :qids").bindparams(bindparam("qids", expanding=True))
            db.execute(stmt_rep, {"d": doc_id, "qids": qids})
        db.execute(text("DELETE FROM questions WHERE document_id = :d"), {"d": doc_id})
    elif "question_repeats" in existing_tables:
        db.execute(text("DELETE FROM question_repeats WHERE document_id = :d"), {"d": doc_id})

    for tbl in ("slides", "deck_metadata", "ingestion_jobs"):
        if tbl in existing_tables:
            cols = {c["name"] for c in sa_inspect(db.connection()).get_columns(tbl)}
            if "document_id" in cols:
                db.execute(text(f"DELETE FROM {tbl} WHERE document_id = :d"), {"d": doc_id})
    if "sharepoint_files" in existing_tables:
        sp_cols = {c["name"] for c in sa_inspect(db.connection()).get_columns("sharepoint_files")}
        for col in ("document_id", "match_document_id"):
            if col in sp_cols:
                db.execute(text(f"UPDATE sharepoint_files SET {col} = NULL WHERE {col} = :d"), {"d": doc_id})
    db.execute(text("DELETE FROM documents WHERE id = :d"), {"d": doc_id})


def run_remediation(db: Any, apply: bool = False) -> Dict[str, Any]:
    from sqlalchemy import inspect as sa_inspect, text
    from sqlalchemy.orm import defer
    from backend.app.models.document import Document, Slide
    from backend.app.models.question import Question
    from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag
    from backend.app.services import trash as _trash
    from backend.app.services.deduplication.deduplicator import Deduplicator
    from backend.app.services.ingestion.question_extractor import QuestionExtractor
    from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm
    from backend.app.services.question_meta_service import infer_media_type

    if not apply:
        try:
            db.execute(text("SET TRANSACTION READ ONLY"))
        except Exception:
            pass

    stats: Counter = Counter()

    # Check FK references in quiz_questions so no referenced question/document is ever orphaned
    referenced_qids: Set[str] = set()
    existing_tables = set(sa_inspect(db.connection()).get_table_names())
    if "quiz_questions" in existing_tables:
        q_cols = {c["name"] for c in sa_inspect(db.connection()).get_columns("quiz_questions")}
        if "question_id" in q_cols:
            referenced_qids = {
                r[0] for r in db.execute(text("SELECT DISTINCT question_id FROM quiz_questions WHERE question_id IS NOT NULL")).fetchall()
            }

    docs: List[Document] = db.query(Document).all()
    existing_q_doc_counts: Counter = Counter(q_doc for (q_doc,) in db.query(Question.document_id).all() if q_doc)

    # Step 0 (when recovering before logo-strip): recover zero-question real quiz decks first so
    # recovered rows immediately benefit from >=5x logo stripping, media_type sync, and dedup linking.
    qe = QuestionExtractor()
    recovered_doc_ids: Set[str] = set()
    recovered_in_memory: List[Question] = []
    for doc in docs:
        if _QUARANTINE_DOC_RE.search(doc.filename or ""):
            continue
        if not any(doc.id.startswith(pref) for pref in _RECOVER_ZERO_Q_PREFIXES):
            continue
        if existing_q_doc_counts.get(doc.id, 0) > 0:
            continue
        recovered_doc_ids.add(doc.id)

        sl_rows = (
            db.query(Slide)
            .filter(Slide.document_id == doc.id)
            .order_by(Slide.slide_number.asc())
            .all()
        )
        if not sl_rows:
            continue
        sl_dicts = [
            {
                "id": sl.id,
                "slide_number": sl.slide_number,
                "slide_type": sl.slide_type,
                "title": sl.title or "",
                "extracted_text": sl.extracted_text or "",
                "speaker_notes": sl.speaker_notes or "",
                "image_paths": list(sl.image_paths or []),
                "metadata_json": sl.metadata_json or {},
                "shapes": (sl.metadata_json or {}).get("shapes") or [],
                "all_media_items": (sl.metadata_json or {}).get("media_items") or [],
            }
            for sl in sl_rows
        ]
        extracted = qe.extract_from_slides(sl_dicts, doc.title, doc.year, use_structured=True)
        stats["recovered_docs"] += 1
        stats["recovered_questions"] += len(extracted)

        if apply and extracted:
            for item in extracted:
                qid = str(uuid.uuid4())
                fmt = (item.get("question_format") or item.get("question_type") or "STANDARD_QA").upper()
                q_imgs = list(item.get("question_images") or [])
                a_imgs = list(item.get("answer_images") or [])
                all_imgs = list(dict.fromkeys(q_imgs + a_imgs + list(item.get("image_refs") or [])))
                chash = Deduplicator.compute_hash(
                    item.get("question_text") or "",
                    item.get("answer") or "",
                    media_refs=q_imgs,
                    question_format=fmt,
                )
                new_q = Question(
                    id=qid,
                    content_hash=chash,
                    document_id=doc.id,
                    slide_id=item.get("slide_id"),
                    answer_slide_id=item.get("answer_slide_id"),
                    question_text=item.get("question_text") or "",
                    answer=item.get("answer") or "",
                    options=item.get("options") or [],
                    explanation=item.get("explanation") or "",
                    topic=item.get("topic") or "General Knowledge",
                    subtopic=item.get("subtopic"),
                    topics=item.get("topics") or [],
                    tags=item.get("tags") or [],
                    difficulty=item.get("difficulty") or "MEDIUM",
                    provenance_decks=[doc.title],
                    occurrence_count=1,
                    question_type=fmt,
                    question_format=fmt,
                    format_data=item.get("format_payload") or item.get("format_data"),
                    format_payload=item.get("format_payload"),
                    play_mode=item.get("play_mode"),
                    slot=item.get("slot") or "LIVE",
                    topic_label=item.get("topic_label"),
                    format_needs_review=True,
                    anomalies_json=["UNMAPPED_DOC_RECOVERED"],
                    source_year=item.get("source_year") or doc.year or 2026,
                    round_number=item.get("round_number"),
                    image_refs=all_imgs,
                    question_images=q_imgs,
                    answer_images=a_imgs,
                    audio_refs=list(item.get("audio_refs") or []),
                    question_audio=list(item.get("question_audio") or []),
                    answer_audio=list(item.get("answer_audio") or []),
                    video_refs=list(item.get("video_refs") or []),
                    question_videos=list(item.get("question_videos") or []),
                    answer_videos=list(item.get("answer_videos") or []),
                    raw_media_refs=list(item.get("raw_media_refs") or []),
                    source_slide_range=item.get("source_slide_range"),
                    duplicate_status="UNIQUE",
                )
                canonicalize_question_orm(new_q, has_embedding=False)
                new_q.format_needs_review = True
                anoms = list(new_q.anomalies_json or [])
                if "UNMAPPED_DOC_RECOVERED" not in anoms:
                    anoms.append("UNMAPPED_DOC_RECOVERED")
                    new_q.anomalies_json = anoms
                db.add(new_q)
                db.flush()
                meta_row = QshalaQuestionMetadata(
                    question_id=qid,
                    media_type=infer_media_type(new_q),
                )
                db.add(meta_row)
                db.add(
                    QshalaTag(
                        id=str(uuid.uuid4()),
                        question_id=qid,
                        taxonomy_version="v6",
                        model_version="part5-recovery-pending",
                        source="RULE",
                        topic_l1="General Knowledge & Potpourri",
                        subtopic_l2="Trivia & Facts",
                        fit="partial",
                        confidence=0.4,
                        status="needs_review",
                    )
                )
                recovered_in_memory.append(new_q)
            doc.question_count = len(extracted)

    questions: List[Question] = db.query(Question).options(defer(Question.embedding)).all()
    docs_by_id: Dict[str, Document] = {d.id: d for d in docs}
    meta_by_qid: Dict[str, QshalaQuestionMetadata] = {
        m.question_id: m for m in db.query(QshalaQuestionMetadata).all()
    }

    # Pre-scan slides to identify any shape URL whose media_md5 matches known video/poster placeholder MD5s
    poster_bad_urls_by_doc: Dict[str, Set[str]] = defaultdict(set)
    for sl in db.query(Slide).all():
        mj = sl.metadata_json or {}
        for sh in mj.get("shapes") or []:
            if isinstance(sh, dict) and sh.get("media_md5") in _KNOWN_POSTER_MD5S and sh.get("media_url"):
                poster_bad_urls_by_doc[sl.document_id].add(sh["media_url"].strip())

    # 1. Strip within-deck >= 5x repeating image URLs (+ known poster MD5 URLs)
    doc_img_counts: Dict[str, Counter] = defaultdict(Counter)
    for q in questions:
        if not q.document_id:
            continue
        seen = {
            u.strip()
            for col in (q.question_images, q.answer_images, q.image_refs)
            for u in (col or [])
            if isinstance(u, str) and u.strip()
        }
        for u in seen:
            doc_img_counts[q.document_id][u] += 1

    bad_urls_by_doc: Dict[str, Set[str]] = {}
    for did, cnt in doc_img_counts.items():
        bad = {u for u, c in cnt.items() if c >= 5}
        if poster_bad_urls_by_doc.get(did):
            bad |= poster_bad_urls_by_doc[did]
        if bad:
            bad_urls_by_doc[did] = bad

    stats["docs_with_5x_logos"] = len([1 for did, cnt in doc_img_counts.items() if any(c >= 5 for c in cnt.values())])
    stats["distinct_5x_logo_urls"] = sum(len([1 for c in cnt.values() if c >= 5]) for cnt in doc_img_counts.values())

    for q in questions:
        bad = bad_urls_by_doc.get(q.document_id or "")
        q_changed = False
        if bad:
            for col in ("question_images", "answer_images", "image_refs", "raw_media_refs"):
                cur = getattr(q, col) or []
                cleaned = [u for u in cur if not (isinstance(u, str) and u.strip() in bad)]
                if len(cleaned) != len(cur):
                    setattr(q, col, cleaned)
                    q_changed = True
            for pcol in ("format_payload", "format_data"):
                cur_p = getattr(q, pcol)
                if cur_p:
                    new_p, p_ch = _strip_urls_from_payload(cur_p, bad)
                    if p_ch:
                        setattr(q, pcol, new_p)
                        q_changed = True

            if q_changed:
                stats["logo_stripped_questions"] += 1
                fmt = (q.question_format or q.question_type or "STANDARD_QA").upper()
                if fmt in _VISUAL_NEEDING_IMG and not (q.question_images or []) and not (q.answer_images or []):
                    anoms = list(q.anomalies_json or [])
                    if "EMPTY_MEDIA_AFTER_LOGO_STRIP" not in anoms:
                        anoms.append("EMPTY_MEDIA_AFTER_LOGO_STRIP")
                        q.anomalies_json = anoms
                    if not q.format_needs_review:
                        q.format_needs_review = True
                    stats["emptied_visual_flagged"] += 1

        # 2. Flag unsupported media extensions (.tiff/.tif/.wmf/.wmv/.avi)
        has_bad_ext = any(
            isinstance(u, str) and _UNSUPPORTED_MEDIA_RE.search(u.strip())
            for col in (q.question_images, q.answer_images, q.question_videos, q.answer_videos)
            for u in (col or [])
        )
        if has_bad_ext:
            anoms = list(q.anomalies_json or [])
            changed_anom = False
            if "UNSUPPORTED_MEDIA_EXTENSION" not in anoms:
                anoms.append("UNSUPPORTED_MEDIA_EXTENSION")
                q.anomalies_json = anoms
                changed_anom = True
            if not q.format_needs_review:
                q.format_needs_review = True
                changed_anom = True
            if changed_anom:
                stats["unsupported_media_flagged"] += 1
                q_changed = True

        if q_changed:
            q.content_hash = Deduplicator.compute_hash(
                q.question_text or "",
                q.answer or "",
                media_refs=q.question_images or [],
                question_format=q.question_format or q.question_type,
            )
            m = meta_by_qid.get(q.id)
            if m is not None and "media_type" not in (m.manual_fields or []):
                expected_mt = infer_media_type(q)
                if (m.media_type or "NONE").strip().upper() != expected_mt:
                    m.media_type = expected_mt
                    stats["media_metadata_resynced"] += 1

    # 3. Quarantine copy / (1) / collateral documents into 30-day Trash
    quarantined_doc_ids: List[str] = []
    for doc in docs:
        if not _QUARANTINE_DOC_RE.search(doc.filename or ""):
            continue
        doc_qids = [q.id for q in questions if q.document_id == doc.id]
        if any(qid in referenced_qids for qid in doc_qids):
            stats["collateral_docs_skipped_fk"] += 1
            continue
        quarantined_doc_ids.append(doc.id)
        stats["collateral_docs_quarantined"] += 1
        stats["collateral_questions_quarantined"] += len(doc_qids)
        if apply:
            _trash.snapshot(
                db,
                "deck",
                f"Wave7-Part5 quarantine collateral/copy: {doc.filename}",
                document_id=doc.id,
            )
            _purge_document_after_snapshot(db, doc.id)

    # 4. Link any exact content_hash duplicate groups lacking QuestionRepeat links
    from backend.app.models.question_meta import QuestionRepeat
    all_repeats = db.query(QuestionRepeat).all()
    repeat_qids = {r.question_id for r in all_repeats}
    existing_rep_pairs = {(r.question_id, r.document_id) for r in all_repeats}

    hash_groups: Dict[str, List[Question]] = defaultdict(list)
    for q in questions:
        if q.document_id in quarantined_doc_ids or not q.content_hash:
            continue
        hash_groups[q.content_hash].append(q)

    docs_by_id = {d.id: d for d in docs}
    for h_val, grp in hash_groups.items():
        if len(grp) < 2:
            continue
        if any(g.id in repeat_qids for g in grp):
            continue
        # Pick canonical row: prefer already UNIQUE + oldest/lowest created_at
        grp_sorted = sorted(
            grp,
            key=lambda x: (
                0 if x.duplicate_status == "UNIQUE" else 1,
                0 if not x.format_needs_review else 1,
                str(x.created_at or ""),
                str(x.id),
            ),
        )
        canon = grp_sorted[0]
        if canon.duplicate_status != "UNIQUE":
            canon.duplicate_status = "UNIQUE"
            canon.duplicate_of_id = None
        prov = list(canon.provenance_decks or [])
        for other in grp_sorted[1:]:
            if other.id == canon.id:
                continue
            if other.document_id and other.document_id != canon.document_id and (canon.id, other.document_id) not in existing_rep_pairs:
                stats["exact_hash_repeats_linked"] += 1
                d_title = docs_by_id[other.document_id].title if other.document_id in docs_by_id else None
                if apply:
                    db.add(QuestionRepeat(
                        question_id=canon.id,
                        document_id=other.document_id,
                        deck_title=d_title,
                        match_type="EXACT_HASH",
                    ))
                existing_rep_pairs.add((canon.id, other.document_id))
                if d_title and d_title not in prov:
                    prov.append(d_title)
            if other.duplicate_status == "UNIQUE":
                stats["exact_hash_dups_flagged"] += 1
                if apply:
                    other.duplicate_status = "POSSIBLE_DUPLICATE"
                    other.duplicate_of_id = canon.id
                    other.duplicate_similarity = 1.0
        if apply and prov != list(canon.provenance_decks or []):
            canon.provenance_decks = prov
            canon.occurrence_count = max(canon.occurrence_count or 1, len(prov))

    # 5. Re-sync Document.question_count
    q_counts_by_doc: Counter = Counter()
    for q in db.query(Question.document_id).all():
        if q[0]:
            q_counts_by_doc[q[0]] += 1
    for doc in docs:
        if doc.id in quarantined_doc_ids or doc.id in recovered_doc_ids:
            continue
        actual_cnt = q_counts_by_doc.get(doc.id, 0)
        if (doc.question_count or 0) != actual_cnt:
            doc.question_count = actual_cnt
            stats["doc_question_counts_resynced"] += 1

    if apply:
        db.commit()
    else:
        db.rollback()

    return dict(stats)


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 7 Part 5 remediation script.")
    parser.add_argument("--apply", action="store_true", help="Commit changes (default is read-only dry-run).")
    args = parser.parse_args()

    _ensure_database_url()
    from backend.app.database import SessionLocal

    with SessionLocal() as db:
        result = run_remediation(db, apply=args.apply)
    print(json.dumps({"apply": args.apply, "stats": result}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
