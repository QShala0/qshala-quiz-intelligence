"""One-time & idempotent question bank remediation script.

Safely audits and repairs existing Question rows in PostgreSQL while preserving
primary key UUIDs (`questions.id`), with strict dry-run preview before any write:

  python backend/scripts/remediate_bank.py --dry-run
  python backend/scripts/remediate_bank.py --apply --soft-delete-junk --ai --reingest-zvq

Steps performed:
  1. Sync `format_needs_review` with `anomaly_rules`:
     - Flag all leaked HIGH-anomaly rows currently in trusted state.
     - Clear `format_needs_review` on already-healed `route == 'accept'` rows that have 0 HIGH anomalies.
  2. Normalize formats & payloads in place (UUIDs preserved):
     - Heal specialized CONNECT / STEPPED_CLUE rows (`heal_specialized_questions` + `fix_connect_payloads`).
     - Canonicalize `QA` -> `STANDARD_QA`, `CONNECT_4` -> `CONNECT`, non-MCQ `[]` -> `None`.
     - Strip MCQ answer prefixes (`A. `, `B) `), strip overlapping `answer_images`, strip fake stepped filler clues,
       and strip embedded `Answer:` lines where recoverable.
  3. Soft-delete (via recoverable `trash.snapshot_questions`) junk non-questions
     (`TEXT_EMPTY`, `PROMO_SLIDE`, `INSTRUCTION_SLIDE`) when `--soft-delete-junk` is passed.
  4. When `--ai` is passed:
     - Re-tag `TOPIC_IS_FORMAT_LABEL` + missing-`QshalaTag` rows via `tag_questions_batched`.
     - Backfill missing `embedding` vectors via `get_embedding_provider`.
  5. When `--reingest-zvq` is passed:
     - Recover 0-question ZVQ tournament decks directly from their stored `Slide` rows in DB.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.database import SessionLocal  # noqa: E402
from backend.app.models.document import Document, Slide  # noqa: E402
from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag, QshalaTagChange  # noqa: E402
from backend.app.models.question import Question, generate_uuid  # noqa: E402
from backend.app.models.question_meta import (  # noqa: E402
    QuestionEditHistory,
    QuestionRepeat,
    QuestionTopicPath,
)
from backend.app.services import trash  # noqa: E402
from backend.app.services.ingestion.anomaly_rules import (  # noqa: E402
    HIGH,
    apply_deck_guard,
    apply_ingest_guard,
    detect_anomalies,
)
from backend.app.services.ingestion.deck_metadata import annotate_questions  # noqa: E402
from backend.app.services.ingestion.heal_specialized import heal_specialized_questions  # noqa: E402
from backend.app.services.ingestion.question_extractor import QuestionExtractor  # noqa: E402
from backend.app.services.ingestion.question_normalizer import (  # noqa: E402
    CANONICAL_FORMATS,
    FORMAT_ALIASES,
    normalize_answer,
)
from backend.app.services.question_meta_service import (  # noqa: E402
    add_new_question_metadata,
    apply_latest_tags_to_meta,
    deck_row_to_info,
    upsert_deck_metadata,
)
from backend.app.services.tagging import topic_paths  # noqa: E402
from backend.app.services.tagging.qshala_rules import (  # noqa: E402
    answer_led_fallback_tag,
    classify_taxonomy,
    is_format_or_round_label,
)
from backend.scripts.fix_connect_payloads import canonical_connect_payload  # noqa: E402

_JUNK_CODES = {"TEXT_EMPTY", "PROMO_SLIDE", "INSTRUCTION_SLIDE"}
_JUNK_ANSWERS = {
    "", "note to fac", "intro time!", "why do we do this?", "set 1", "qmagic",
    "1. just ask the question!", "kahoot! is a platform which we use to create and play trivia",
}
_PLACEHOLDER_CLUE = "additional context clue"
_PLACEHOLDER_CLUE_2 = "direct giveaway clue"


def _slide_span(slide_range: Optional[str]) -> int:
    nums = [int(n) for n in re.findall(r"\d+", slide_range or "")]
    return (nums[-1] - nums[0] + 1) if nums else 1


def _is_pure_junk(q: Question, codes: set) -> bool:
    """True only for verifiable non-questions (blank rows or pure intro/promo/instruction slides without a merged Q&A)."""
    if not (codes & _JUNK_CODES):
        return False
    ans = (q.answer or "").strip()
    qt = (q.question_text or "").strip()
    if "TEXT_EMPTY" in codes and not (q.question_images or q.image_refs):
        return True
    if codes & {"ANSWER_EMPTY", "ANSWER_FURNITURE", "ANSWER_PLACEHOLDER", "ANSWER_SEE_MEDIA"}:
        return True
    if ans.lower() in _JUNK_ANSWERS:
        return True
    if "r e c a p" in qt.lower() or "trilegal" in qt.lower():
        return False
    # Single/2-slide pure instruction/promo without a question mark
    if _slide_span(q.source_slide_range) <= 2 and "?" not in qt:
        return True
    return False


def _clean_junk_rows(db, junk_ids: List[str], *, apply: bool) -> Optional[str]:
    if not junk_ids or not apply:
        return None
    doc_ids = {
        r[0] for r in db.query(Question.document_id).filter(Question.id.in_(junk_ids)).all() if r[0]
    }
    sid = trash.snapshot_questions(db, label=f"remediate_bank junk ({len(junk_ids)} rows)", question_ids=junk_ids)
    db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id.in_(junk_ids)).delete(synchronize_session=False)
    db.query(QuestionTopicPath).filter(QuestionTopicPath.question_id.in_(junk_ids)).delete(synchronize_session=False)
    db.query(QuestionEditHistory).filter(QuestionEditHistory.question_id.in_(junk_ids)).delete(synchronize_session=False)
    db.query(QshalaTagChange).filter(QshalaTagChange.question_id.in_(junk_ids)).delete(synchronize_session=False)
    db.query(QshalaTag).filter(QshalaTag.question_id.in_(junk_ids)).delete(synchronize_session=False)
    db.query(QuestionRepeat).filter(QuestionRepeat.question_id.in_(junk_ids)).delete(synchronize_session=False)
    db.query(Question).filter(Question.id.in_(junk_ids)).delete(synchronize_session=False)
    db.flush()
    for did in doc_ids:
        cnt = db.query(Question).filter(Question.document_id == did).count()
        db.query(Document).filter(Document.id == did).update({"question_count": cnt})
    return sid


async def _retag_and_embed(db, retag_ids: List[str], embed_ids: List[str], *, apply: bool) -> Dict[str, Any]:
    stats: Dict[str, Any] = {"retagged": 0, "retagged_confirmed": 0, "retagged_draft": 0, "embedded": 0}
    if not apply:
        return stats

    if retag_ids:
        from backend.app.services.tagging.qshala_batch import tag_questions_batched
        from backend.app.services.tagging.qshala_tagger import QshalaTagger

        tagger = QshalaTagger()
        qs = db.query(Question).filter(Question.id.in_(retag_ids)).all()
        if qs:
            # Mark superseded only on AI format-label tags before re-tagging so HUMAN tags are preserved.
            res = await tag_questions_batched(db, qs, provider=tagger.provider, model=tagger.model, actor="remediate_bank")
            stats["retagged"] = len(qs)
            stats["retagged_confirmed"] = res.get("confirmed", 0)
            stats["retagged_draft"] = res.get("draft", 0)
            # Sync Question.topic/subtopic from the new QshalaTag row when valid
            for q in qs:
                latest = (
                    db.query(QshalaTag)
                    .filter(QshalaTag.question_id == q.id)
                    .order_by(QshalaTag.created_at.desc())
                    .first()
                )
                if latest and latest.subtopic_l2 and not is_format_or_round_label(latest.subtopic_l2):
                    if latest.topic_l1:
                        q.topic = latest.topic_l1
                    q.subtopic = latest.subtopic_l2
            try:
                apply_latest_tags_to_meta(db, [q.id for q in qs])
            except Exception:
                pass
            db.commit()

    if embed_ids:
        from backend.app.services.ai.factory import get_embedding_provider
        from backend.app.services.ingestion.pipeline import EMBED_VISUAL_CLUES_CHARS, embedding_model_label

        emb_provider = get_embedding_provider()
        qs = db.query(Question).filter(Question.id.in_(embed_ids)).all()
        texts = [
            f"{q.topic or ''} {' '.join(q.topics or [])} {q.question_text or ''} {q.answer or ''} "
            f"{(q.visual_clues or '')[:EMBED_VISUAL_CLUES_CHARS]} {q.explanation or ''}".strip()
            for q in qs
        ]
        if texts:
            vectors = await emb_provider.get_embeddings(texts)
            lbl = embedding_model_label(emb_provider)
            for q, vec in zip(qs, vectors):
                if vec:
                    q.embedding = vec
                    q.embedding_model = lbl
                    stats["embedded"] += 1
            db.commit()
    return stats


async def _recover_zvq_from_slides(db, *, apply: bool) -> List[Dict[str, Any]]:
    """Re-extract questions for 0-question ZVQ tournament decks using their stored Slide rows in Postgres."""
    from backend.app.services.ai.factory import get_embedding_provider
    from backend.app.services.deduplication.deduplicator import Deduplicator
    from backend.app.services.ingestion.pipeline import EMBED_VISUAL_CLUES_CHARS, embedding_model_label
    from backend.app.services.tagging.qshala_batch import tag_questions_batched
    from backend.app.services.tagging.qshala_tagger import QshalaTagger

    docs = (
        db.query(Document)
        .filter(
            Document.processing_status == "COMPLETED",
            Document.question_count == 0,
            Document.slide_count >= 20,
            Document.title.ilike("%ZVQ%"),
        )
        .order_by(Document.created_at.asc())
        .all()
    )
    results: List[Dict[str, Any]] = []
    if not docs:
        return results

    dedup = Deduplicator()
    emb_provider = get_embedding_provider() if apply else None
    tagger = QshalaTagger() if apply else None

    for doc in docs:
        slides = [
            {
                "id": s.id,
                "slide_number": s.slide_number,
                "slide_type": s.slide_type,
                "title": s.title,
                "extracted_text": s.extracted_text,
                "speaker_notes": s.speaker_notes,
                "image_paths": s.image_paths or [],
                "has_images": s.has_images,
                "metadata_json": s.metadata_json or {},
                **(s.metadata_json or {}),
            }
            for s in db.query(Slide).filter(Slide.document_id == doc.id).order_by(Slide.slide_number).all()
        ]
        if not slides:
            continue
        raw_qs = QuestionExtractor().extract_from_slides(slides, doc_title=doc.title, doc_year=doc.year)
        if not apply:
            results.append({"document_id": doc.id, "title": doc.title, "slides": len(slides), "would_extract": len(raw_qs)})
            continue

        deck_row = upsert_deck_metadata(db, doc)
        annotate_questions(raw_qs, slides, deck_row_to_info(deck_row))
        texts = [
            f"{q.get('subtopic') or ''} {q.get('question_text') or ''} {q.get('answer') or ''} "
            f"{q.get('explanation') or ''}".strip()
            for q in raw_qs
        ]
        embs = await emb_provider.get_embeddings(texts) if texts else []
        unique_candidates, duplicates, _ = dedup.deduplicate_batch(
            db=db, candidates=raw_qs, candidate_embeddings=embs, doc_id=doc.id
        )
        apply_deck_guard(unique_candidates)
        q_models: List[Question] = []
        lbl = embedding_model_label(emb_provider)
        for idx, qd in enumerate(unique_candidates):
            q_fmt = (qd.get("_meta") or {}).get("question_format") or qd.get("question_type") or "STANDARD_QA"
            if q_fmt in FORMAT_ALIASES:
                q_fmt = FORMAT_ALIASES[q_fmt]
            rule_l1, rule_l2, rule_kw = classify_taxonomy(
                qd.get("question_text") or "", qd.get("answer") or "", qd.get("subtopic") or "", q_fmt
            )
            final_topic = qd.get("primary_topic") or rule_l1
            raw_sub = (qd.get("subtopic") or "").strip()
            final_sub = rule_l2 if is_format_or_round_label(raw_sub) else raw_sub
            apply_ingest_guard(qd, topic=final_topic, subtopic=final_sub, has_embedding=True)
            emb = embs[idx] if idx < len(embs) else None
            q_obj = Question(
                id=qd.get("id") or generate_uuid(),
                content_hash=qd["content_hash"],
                document_id=doc.id,
                slide_id=qd.get("slide_id"),
                answer_slide_id=qd.get("answer_slide_id"),
                question_text=qd["question_text"],
                answer=normalize_answer(qd["answer"], q_fmt, qd.get("options"), qd["question_text"]),
                options=qd.get("options") or None,
                explanation=qd.get("explanation"),
                topic=final_topic,
                subtopic=final_sub,
                topics=[final_topic],
                tags=list(dict.fromkeys((qd.get("tags") or []) + rule_kw)),
                question_format=q_fmt,
                question_type=q_fmt,
                format_payload=qd.get("format_payload"),
                play_mode=qd.get("play_mode"),
                slot=qd.get("slot") or "LIVE",
                topic_label=qd.get("topic_label"),
                format_needs_review=bool((qd.get("_ingest") or {}).get("needs_review")),
                source_year=qd.get("source_year") or doc.year,
                round_number=(qd.get("_meta") or {}).get("round_number"),
                image_refs=qd.get("image_refs", []),
                question_images=qd.get("question_images", []),
                answer_images=qd.get("answer_images", []),
                audio_refs=qd.get("audio_refs", []),
                question_audio=qd.get("question_audio", []),
                answer_audio=qd.get("answer_audio", []),
                video_refs=qd.get("video_refs", []),
                question_videos=qd.get("question_videos", []),
                answer_videos=qd.get("answer_videos", []),
                raw_media_refs=qd.get("raw_media_refs", []),
                source_slide_range=qd.get("source_slide_range"),
                duplicate_status=qd.get("duplicate_status", "UNIQUE"),
                duplicate_similarity=qd.get("duplicate_similarity"),
                duplicate_of_id=qd.get("duplicate_of_id"),
                embedding=emb or None,
                embedding_model=lbl if emb else None,
            )
            db.add(q_obj)
            q_models.append(q_obj)
        db.flush()
        if q_models:
            add_new_question_metadata(
                db, [(qm, qd.get("_meta")) for qm, qd in zip(q_models, unique_candidates)], deck_row, doc
            )
            for qm in q_models:
                topic_paths.add_new_question_paths(
                    db, qm, [{"l1": qm.topic, "l2": qm.subtopic, "keywords": qm.tags or []}], source="RULES"
                )
        doc.question_count = len(q_models)
        db.commit()
        if q_models:
            await tag_questions_batched(db, q_models, provider=tagger.provider, model=tagger.model, actor="remediate_zvq")
            apply_latest_tags_to_meta(db, [qm.id for qm in q_models])
            db.commit()
        results.append({
            "document_id": doc.id,
            "title": doc.title,
            "extracted": len(raw_qs),
            "saved": len(q_models),
            "duplicates": len(duplicates),
        })
    return results


async def run_remediation(
    *,
    apply: bool = False,
    soft_delete_junk: bool = False,
    run_ai: bool = False,
    reingest_zvq: bool = False,
) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        actions: Counter = Counter()
        junk_preview: List[Dict[str, str]] = []
        junk_ids: List[str] = []
        retag_ids: List[str] = []
        embed_ids: List[str] = []

        if apply:
            heal_stats = heal_specialized_questions(db)
        else:
            heal_stats = {"skipped_dry_run": 1}

        tagged_ids = {r[0] for r in db.query(QshalaTag.question_id).distinct().all()}
        no_emb_ids = {r[0] for r in db.query(Question.id).filter(Question.embedding.is_(None)).all()}

        qs = db.query(Question).yield_per(250)
        for q in qs:
            has_emb = q.id not in no_emb_ids
            anoms = detect_anomalies(q, has_embedding=has_emb)
            codes = {a.code for a in anoms}

            if q.id not in tagged_ids or "TOPIC_IS_FORMAT_LABEL" in codes:
                retag_ids.append(q.id)
            if not has_emb:
                embed_ids.append(q.id)

            if _is_pure_junk(q, codes):
                junk_ids.append(q.id)
                junk_preview.append({
                    "id": q.id,
                    "codes": sorted(codes & _JUNK_CODES),
                    "range": q.source_slide_range or "",
                    "text": (q.question_text or "")[:100],
                    "answer": (q.answer or "")[:60],
                })

            # 1. Canonical format normalization
            if q.question_format in FORMAT_ALIASES or (q.question_format and q.question_format not in CANONICAL_FORMATS):
                target_fmt = FORMAT_ALIASES.get(q.question_format or "", "STANDARD_QA")
                actions["canonicalize_format"] += 1
                if apply:
                    q.question_format = target_fmt
                    q.question_type = target_fmt

            # 2. Canonicalize legacy CONNECT / CONNECT_4 payloads missing extraction
            if q.question_format in ("CONNECT", "CONNECT_4") and "PAYLOAD_NO_EXTRACTION" in codes:
                imgs = list(q.question_images or q.image_refs or [])
                new_cp = canonical_connect_payload(q.format_payload or q.format_data, q.question_text, imgs, q.answer)
                if new_cp:
                    actions["canonicalize_connect_payload"] += 1
                    if apply:
                        q.question_format = "CONNECT"
                        q.question_type = "CONNECT"
                        q.format_payload = new_cp
                        q.format_data = new_cp

            # 3. Clean empty [] options on non-MCQ
            if "OPTIONS_EMPTY_NON_MCQ" in codes:
                actions["clear_empty_non_mcq_options"] += 1
                if apply:
                    q.options = None

            # 4. Strip A. / B) MCQ prefixes
            if "ANSWER_MCQ_PREFIX" in codes:
                cleaned_ans = normalize_answer(q.answer or "", q.question_format, q.options, q.question_text)
                if cleaned_ans and cleaned_ans != q.answer:
                    actions["strip_mcq_answer_prefix"] += 1
                    if apply:
                        q.answer = cleaned_ans

            # 5. Remove overlapping URLs between question_images and answer_images
            if "PICTURE_OVERLAP" in codes:
                q_set = {u for u in (q.question_images or []) if isinstance(u, str)}
                filtered_ans_imgs = [u for u in (q.answer_images or []) if not (isinstance(u, str) and u in q_set)]
                actions["fix_picture_overlap"] += 1
                if apply:
                    q.answer_images = filtered_ans_imgs

            # 6. Strip fake "Additional context clue" / "Direct giveaway clue" placeholders
            if "STEPPED_PLACEHOLDER_CLUE" in codes and isinstance(q.format_payload, dict):
                fp = dict(q.format_payload)
                clues = fp.get("clues") or []
                real_clues = [
                    c for c in clues
                    if isinstance(c, dict)
                    and _PLACEHOLDER_CLUE not in (c.get("text") or "").lower()
                    and _PLACEHOLDER_CLUE_2 not in (c.get("text") or "").lower()
                ]
                if len(real_clues) != len(clues):
                    actions["strip_stepped_placeholder_clues"] += 1
                    if apply:
                        fp["clues"] = real_clues
                        ex = dict(fp.get("extraction") or {})
                        ex["needs_review"] = True
                        ex["route"] = "review"
                        ex.setdefault("reasons", [])
                        if "incomplete stepped clues" not in ex["reasons"]:
                            ex["reasons"].append("incomplete stepped clues")
                        fp["extraction"] = ex
                        q.format_payload = fp
                        q.format_needs_review = True

            # Recompute anomalies after in-place field normalization
            post_anoms = detect_anomalies(q, has_embedding=has_emb) if apply else anoms
            has_high = any(a.severity == HIGH for a in post_anoms)

            # 7. Sync format_needs_review with HIGH-severity rules
            if has_high and not q.format_needs_review:
                actions["flag_leaked_high_for_review"] += 1
                if apply:
                    q.format_needs_review = True
            elif not has_high and q.format_needs_review:
                fp = q.format_payload if isinstance(q.format_payload, dict) else {}
                ex = fp.get("extraction") if isinstance(fp.get("extraction"), dict) else {}
                if ex.get("route") == "accept":
                    actions["clear_false_accept_hold"] += 1
                    if apply:
                        q.format_needs_review = False

        if apply:
            db.commit()

        trash_sid = _clean_junk_rows(db, junk_ids, apply=(apply and soft_delete_junk))
        if apply and trash_sid:
            db.commit()

        # Re-filter retag_ids & embed_ids if junk was deleted
        if apply and soft_delete_junk and junk_ids:
            junk_set = set(junk_ids)
            retag_ids = [i for i in retag_ids if i not in junk_set]
            embed_ids = [i for i in embed_ids if i not in junk_set]

        ai_stats = await _retag_and_embed(db, retag_ids, embed_ids, apply=(apply and run_ai))
        zvq_stats = await _recover_zvq_from_slides(db, apply=apply) if reingest_zvq else []

        return {
            "mode": "APPLY" if apply else "DRY_RUN",
            "heal_stats": heal_stats,
            "actions": dict(actions),
            "junk_candidates": len(junk_ids),
            "junk_trash_snapshot_id": trash_sid,
            "junk_preview": junk_preview[:60],
            "retag_candidates": len(retag_ids),
            "embed_candidates": len(embed_ids),
            "ai_stats": ai_stats,
            "zvq_recovery": zvq_stats,
        }
    finally:
        db.close()


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="write fixes to the database (default: dry-run)")
    ap.add_argument("--soft-delete-junk", action="store_true", help="snapshot to Trash & delete TEXT_EMPTY/PROMO_SLIDE/INSTRUCTION_SLIDE rows")
    ap.add_argument("--ai", action="store_true", help="re-tag TOPIC_IS_FORMAT_LABEL/missing-tag rows and backfill missing embeddings")
    ap.add_argument("--reingest-zvq", action="store_true", help="recover 0-question ZVQ tournament decks from stored DB slides")
    args = ap.parse_args(argv)
    report = asyncio.run(
        run_remediation(
            apply=args.apply,
            soft_delete_junk=args.soft_delete_junk,
            run_ai=args.ai,
            reingest_zvq=args.reingest_zvq,
        )
    )
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
