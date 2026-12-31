import asyncio
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import List, Optional, Dict, Any, Set
from urllib.parse import unquote
from fastapi import APIRouter, Depends, Query, HTTPException, Response, UploadFile, File
from sqlalchemy.orm import Session, selectinload, defer, load_only
from sqlalchemy import or_, and_, func, desc, asc, String
from backend.app.database import get_db
from backend.app.models.question import Question
from backend.app.models.document import Document, Slide
from backend.app.schemas.question import QuestionResponse, QuestionUpdate, DuplicateResolveRequest, ArrangeOrderUpdate
from backend.app.services.retrieval.hybrid_retriever import HybridRetriever, apply_question_scope_filters, apply_keyword_filter
from backend.app.services import media_cleanup
from backend.app.services.ingestion.round_types import normalize_round_type
from backend.app.services.review_queue import trusted_question_clause

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/questions", tags=["Knowledge Base Questions"])


def _add_review_reasons(db: Session, responses: List[QuestionResponse]) -> None:
    """Say why each held question is held, from the same rules the import uses. Computed on read, never stored."""
    held = [r for r in responses if r.format_needs_review]
    if not held:
        return
    from backend.app.services.ingestion.anomaly_rules import HIGH, REASONS, detect_anomalies, repeated_in_deck
    decks: Dict[str, List[Any]] = {}
    for row in db.query(Question.id, Question.document_id, Question.question_text, Question.answer).\
            filter(Question.document_id.in_({r.document_id for r in held})).\
            order_by(Question.created_at, Question.id).all():
        decks.setdefault(row.document_id, []).append(row)
    repeated = {rows[i].id for rows in decks.values() for i in repeated_in_deck(rows)}
    for r in held:
        codes = [a.code for a in detect_anomalies(r) if a.severity == HIGH]
        if r.id in repeated:
            codes.append("REPEATED_IN_DECK")
        reasons = [REASONS[c] for c in codes if c in REASONS]
        extraction = r.format_payload.get("extraction") if isinstance(r.format_payload, dict) else None
        if isinstance(extraction, dict):
            reasons += [str(x) for x in extraction.get("reasons") or [] if extraction.get("needs_review")]
        r.review_reasons = reasons or ["Held for a person to check against the slide."]


def _enrich(db: Session, responses: List[QuestionResponse]) -> List[QuestionResponse]:
    """Attach the v6 list-row fields (number, topic paths, Repeated) with three batched queries."""
    if not responses:
        return responses
    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    from backend.app.services.ingestion.deck_metadata import question_label
    from backend.app.services.question_meta_service import repeats_for_questions
    from backend.app.services.tagging.topic_paths import paths_for_questions
    ids = [r.id for r in responses]
    metas = {m.question_id: m for m in db.query(QshalaQuestionMetadata)
             .filter(QshalaQuestionMetadata.question_id.in_(ids)).all()}
    paths = paths_for_questions(db, ids)
    reps = repeats_for_questions(db, ids)
    for r in responses:
        m = metas.get(r.id)
        if m is not None:
            r.question_number = m.question_number
            r.question_label = question_label(m.question_number, m.round_number, m.question_in_round) or None
            r.star_marked = bool(m.star_marked)
            # questions.question_format is the canonical format. The metadata copy used to override it here, so a row
            # whose format was corrected (Wave 9 reclassifications, Wave 12 MCQ fills) kept showing the stale one.
        r.topic_paths = paths.get(r.id, [])
        r.repeated = reps.get(r.id, [])
        r.repeated_count = len(r.repeated)
    _add_review_reasons(db, responses)

    dup_ids = list({r.duplicate_of_id for r in responses
                    if r.duplicate_of_id and (not r.duplicate_of_text or r.duplicate_status == "POSSIBLE_DUPLICATE")})
    if dup_ids:
        orig_map = {
            q.id: (q, title)
            for q, title in db.query(Question, Document.title)
            .options(defer(Question.embedding))
            .outerjoin(Document, Question.document_id == Document.id)
            .filter(Question.id.in_(dup_ids)).all()
        }
        for r in responses:
            hit = orig_map.get(r.duplicate_of_id) if r.duplicate_of_id else None
            if hit is None:
                continue
            orig, title = hit
            if not r.duplicate_of_text:
                r.duplicate_of_text = orig.question_text
                r.duplicate_of_answer = orig.answer
            if r.duplicate_status == "POSSIBLE_DUPLICATE":
                r.duplicate_of_details = _duplicate_details(orig, title)

    return responses


def _duplicate_details(orig: Question, document_title: Optional[str]) -> Dict[str, Any]:
    """What the duplicate review dialog shows for the existing question: its options and media, cleaned the same way
    as any question in the list (placeholder icons dropped, video fallbacks resolved)."""
    r = to_question_response(orig, None, None)
    return {
        "question_text": r.question_text,
        "answer": r.answer,
        "options": r.options,
        "question_format": r.question_format,
        "format_payload": r.format_payload,
        "question_images": r.question_images or r.image_refs or [],
        "answer_images": r.answer_images or [],
        "question_audio": r.question_audio or r.audio_refs or [],
        "question_videos": r.question_videos or r.video_refs or [],
        "audio_transcript": r.audio_transcript,
        "video_transcript": r.video_transcript,
        "document_title": document_title,
    }


def _enrich_one(db: Session, response: QuestionResponse) -> QuestionResponse:
    return _enrich(db, [response])[0]

# The search box's deck-name resolver needs every deck's title and every topic word. They change only when a deck is
# ingested, edited or removed, so they are kept for a short while instead of being re-read on every search. Each
# container keeps its own copy; invalidate_search_scope_cache() (called with the stats cache) empties this one.
SEARCH_SCOPE_CACHE_SECONDS: float = float(os.getenv("SEARCH_SCOPE_CACHE_SECONDS", "60"))
_scope_cache: Dict[str, Any] = {"at": 0.0, "docs": None, "topic_words": None}
_scope_lock = threading.Lock()


def invalidate_search_scope_cache() -> None:
    with _scope_lock:
        _scope_cache.update({"at": 0.0, "docs": None, "topic_words": None})


def _search_scope_lists(db: Session):
    """(all decks as id/title/filename dicts, set of topic and subtopic words), from the cache when fresh."""
    now = time.monotonic()
    with _scope_lock:
        if (SEARCH_SCOPE_CACHE_SECONDS > 0 and _scope_cache["docs"] is not None
                and now - _scope_cache["at"] < SEARCH_SCOPE_CACHE_SECONDS):
            return _scope_cache["docs"], _scope_cache["topic_words"]
    from backend.app.services.prompt_quiz.retrieval import tokenize as pq_tokenize
    docs = [{"id": d.id, "title": d.title or "", "filename": d.filename or ""}
            for d in db.query(Document.id, Document.title, Document.filename).all()]
    topic_words = set()
    for t_val, st_val in db.query(Question.topic, Question.subtopic).distinct().all():
        topic_words.update(pq_tokenize(t_val or ""))
        topic_words.update(pq_tokenize(st_val or ""))
    with _scope_lock:
        _scope_cache.update({"at": time.monotonic(), "docs": docs, "topic_words": topic_words})
    return docs, topic_words


def to_question_response(q: Question, doc: Optional[Document], slide: Optional[Slide]) -> QuestionResponse:
    dup_text = None
    dup_ans = None
    # Only use the duplicate's row when it was loaded with the question. Touching an unloaded relationship here would
    # run one extra query per row; _enrich fills the text for the whole page in one query instead.
    dup_row = q.__dict__.get("duplicate_of")
    if dup_row is not None:
        dup_text = dup_row.question_text
        dup_ans = dup_row.answer

    # Resolve video refs: check column or fallback to raw_media_refs with .mp4
    raw_refs = getattr(q, "raw_media_refs", []) or []
    vids = getattr(q, "video_refs", []) or []
    if not vids and raw_refs:
        vids = [r for r in raw_refs if r.endswith((".mp4", ".mov", ".webm", ".m4v")) or "/media/media" in r]
    
    q_vids = getattr(q, "question_videos", []) or []
    if not q_vids and vids:
        q_vids = vids
    ans_vids = getattr(q, "answer_videos", []) or []

    # Filter out placeholder video camera icons from image_refs / question_images
    placeholder_filenames = media_cleanup.PLACEHOLDER_FILENAMES
    def _is_placeholder(p: str) -> bool:
        if not p:
            return False
        fname = p.replace("\\", "/").rstrip("/").split("/")[-1].lower()
        return fname in placeholder_filenames

    raw_imgs = getattr(q, "image_refs", []) or []
    clean_imgs = [img for img in raw_imgs if not _is_placeholder(img)]
    raw_q_imgs = getattr(q, "question_images", []) or []
    clean_q_imgs = [img for img in raw_q_imgs if not _is_placeholder(img)]
    raw_ans_imgs = getattr(q, "answer_images", []) or []
    clean_ans_imgs = [img for img in raw_ans_imgs if not _is_placeholder(img)]

    return QuestionResponse(
        id=q.id,
        content_hash=getattr(q, "content_hash", None),
        document_id=q.document_id,
        slide_id=q.slide_id,
        answer_slide_id=q.answer_slide_id,
        question_text=q.question_text,
        answer=q.answer,
        options=q.options,
        explanation=q.explanation,
        topic=q.topic,
        subtopic=q.subtopic,
        topics=getattr(q, "topics", []) or [q.topic],
        tags=getattr(q, "tags", []) or [],
        difficulty=q.difficulty or "Medium",
        difficulty_score=getattr(q, "difficulty_score", 0.50) or 0.50,
        cognitive_level=getattr(q, "cognitive_level", "Recall / Remember") or "Recall / Remember",
        grade_min=q.grade_min or 3,
        grade_max=q.grade_max or 12,
        audience_suitability=getattr(q, "audience_suitability", []) or [],
        question_hook=getattr(q, "question_hook", "DIRECT_TRIVIA") or "DIRECT_TRIVIA",
        curiosity_score=getattr(q, "curiosity_score", 7) or 7,
        temporal_nature=getattr(q, "temporal_nature", "EVERGREEN") or "EVERGREEN",
        occurrence_count=getattr(q, "occurrence_count", 1) or 1,
        provenance_decks=[
            p if isinstance(p, dict) else {"document_id": str(p), "slide_id": None}
            for p in (getattr(q, "provenance_decks", []) or [])
            if isinstance(p, (dict, str))
        ],
        round_number=getattr(q, "round_number", None),
        question_type=q.question_type or "SLIDE_QA",
        question_format=getattr(q, "question_format", None) or getattr(q, "question_type", "STANDARD_QA") or "STANDARD_QA",
        format_data=getattr(q, "format_payload", None) or getattr(q, "format_data", None),
        format_payload=getattr(q, "format_payload", None) or getattr(q, "format_data", None),
        play_mode=getattr(q, "play_mode", None),
        round_type=getattr(q, "round_type", None),
        slot=getattr(q, "slot", None) or "LIVE",
        topic_label=getattr(q, "topic_label", None),
        format_needs_review=bool(getattr(q, "format_needs_review", False)),
        anomalies_json=list(getattr(q, "anomalies_json", None) or []),
        guard_version=getattr(q, "guard_version", None),
        image_refs=clean_imgs,
        question_images=clean_q_imgs,
        answer_images=clean_ans_imgs,
        audio_refs=getattr(q, "audio_refs", []) or [],
        question_audio=getattr(q, "question_audio", []) or [],
        answer_audio=getattr(q, "answer_audio", []) or [],
        video_refs=vids,
        question_videos=q_vids,
        question_video=q_vids,
        answer_videos=ans_vids,
        visual_clues=getattr(q, "visual_clues", None),
        audio_transcript=getattr(q, "audio_transcript", None),
        video_transcript=getattr(q, "video_transcript", None),
        raw_media_refs=raw_refs,
        source_slide_range=getattr(q, "source_slide_range", None),
        duplicate_status=getattr(q, "duplicate_status", "UNIQUE") or "UNIQUE",
        duplicate_similarity=getattr(q, "duplicate_similarity", None),
        duplicate_of_id=getattr(q, "duplicate_of_id", None),
        duplicate_of_text=dup_text,
        duplicate_of_answer=dup_ans,
        created_at=q.created_at,
        document_title=doc.title if doc else None,
        document_filename=doc.filename if doc else None,
        slide_number=slide.slide_number if slide else None
    )

def _invalidate_caches() -> None:
    try:
        from backend.app.services.prompt_quiz import engine as _pq
        from backend.app.routers.stats import invalidate_stats_cache
        _pq.invalidate_bank_cache()
        invalidate_stats_cache()
    except Exception:
        pass


@router.get("/topics", response_model=List[Dict[str, Any]])
def list_vault_topics(db: Session = Depends(get_db)):
    """
    Returns all distinct trusted, live topics currently stored in the Question Vault along with their counts.
    Used for predictive topic autocomplete and topic browsing.
    """
    results = (
        db.query(Question.topic, func.count(Question.id).label("count"))
        .filter(
            Question.topic.isnot(None),
            trusted_question_clause(),
            or_(Question.slot == "LIVE", Question.slot.is_(None)),
        )
        .group_by(Question.topic)
        .order_by(desc("count"))
        .all()
    )
    return [{"topic": r[0], "count": r[1]} for r in results]

@router.get("/topics/{topic}/summary", response_model=Dict[str, Any])
def get_topic_summary(topic: str, db: Session = Depends(get_db)):
    """
    Returns deep pedagogical metadata for a given topic in the vault:
    total questions, difficulty breakdown, subtopics, grade coverage, and previews.
    """
    questions = (
        db.query(Question)
        .filter(
            or_(Question.topic.ilike(f"%{topic}%"), Question.subtopic.ilike(f"%{topic}%")),
            trusted_question_clause(),
            or_(Question.slot == "LIVE", Question.slot.is_(None)),
        )
        .all()
    )

    if not questions:
        return {
            "topic": topic,
            "total_questions": 0,
            "difficulty_breakdown": {"Easy": 0, "Medium": 0, "Hard": 0},
            "subtopics": [],
            "grade_min": None,
            "grade_max": None,
            "sample_questions": []
        }

    diff_counts = {"Easy": 0, "Medium": 0, "Hard": 0}
    subtopics = set()
    grade_mins = []
    grade_maxs = []

    for q in questions:
        d = q.difficulty or "Medium"
        diff_counts[d] = diff_counts.get(d, 0) + 1
        if q.subtopic:
            subtopics.add(q.subtopic)
        if q.grade_min:
            grade_mins.append(q.grade_min)
        if q.grade_max:
            grade_maxs.append(q.grade_max)

    samples = [
        {"question_text": q.question_text, "difficulty": q.difficulty, "answer": q.answer}
        for q in questions[:3]
    ]

    return {
        "topic": topic,
        "total_questions": len(questions),
        "difficulty_breakdown": diff_counts,
        "subtopics": sorted(list(subtopics)),
        "grade_min": min(grade_mins) if grade_mins else 3,
        "grade_max": max(grade_maxs) if grade_maxs else 12,
        "sample_questions": samples
    }

@router.get("/tags", response_model=List[Dict[str, Any]])
def list_vault_tags(
    topic: Optional[str] = Query(None, description="Optional topic filter"),
    db: Session = Depends(get_db)
):
    """
    Returns an inverted tag index of all unique entity tags in the Question Vault,
    their frequency counts, linked macro-topics, and co-occurring tags.
    """
    topic_str = topic if isinstance(topic, str) and topic.strip() else None
    q_query = db.query(Question.tags, Question.topic).filter(
        trusted_question_clause(),
        or_(Question.slot == "LIVE", Question.slot.is_(None)),
    )
    if topic_str:
        q_query = q_query.filter(Question.topic.ilike(f"%{topic_str}%"))
    questions = q_query.all()

    tag_counts: Dict[str, int] = {}
    tag_topics: Dict[str, Set[str]] = {}
    tag_co_occur: Dict[str, Dict[str, int]] = {}

    for q in questions:
        q_tags = [t.strip().lstrip("#").strip() for t in (q.tags or []) if isinstance(t, str) and t.strip()]
        for t in q_tags:
            tag_counts[t] = tag_counts.get(t, 0) + 1
            if q.topic:
                tag_topics.setdefault(t, set()).add(q.topic)
            if t not in tag_co_occur:
                tag_co_occur[t] = {}
            for other_t in q_tags:
                if other_t.lower() != t.lower():
                    tag_co_occur[t][other_t] = tag_co_occur[t].get(other_t, 0) + 1

    sorted_tags = sorted(tag_counts.items(), key=lambda x: x[1], reverse=True)
    results = []
    for t_name, count in sorted_tags:
        co_sorted = sorted(tag_co_occur.get(t_name, {}).items(), key=lambda x: x[1], reverse=True)
        top_co = [c[0] for c in co_sorted[:3]]
        results.append({
            "tag": t_name,
            "count": count,
            "topics": sorted(list(tag_topics.get(t_name, set()))),
            "co_occurring_tags": top_co
        })
    return results

@router.get("/tag-preview", response_model=Dict[str, Any])
def preview_tag_quiz_availability(
    topic: Optional[str] = Query(None),
    tags: Optional[str] = Query(None, description="Comma-separated tags"),
    grade_min: Optional[int] = Query(None),
    grade_max: Optional[int] = Query(None),
    db: Session = Depends(get_db)
):
    """
    Returns live compilation preview based on selected topic and/or concept tags.
    Identifies exact topic+tag matches and cross-topic tag synthesis matches.
    """
    topic_str = topic if isinstance(topic, str) and topic.strip() else None
    tags_str = tags if isinstance(tags, str) and tags.strip() else None
    grade_min_val = grade_min if isinstance(grade_min, int) else None
    grade_max_val = grade_max if isinstance(grade_max, int) else None

    tag_list = [t.strip().lstrip("#").strip().lower() for t in (tags_str.split(",") if tags_str else []) if t.strip()]

    all_questions = db.query(
        Question.id, Question.question_text, Question.answer, Question.difficulty,
        Question.topic, Question.tags, Question.grade_min, Question.grade_max,
    ).filter(
        trusted_question_clause(),
        or_(Question.slot == "LIVE", Question.slot.is_(None)),
    ).all()

    exact_matches = []
    cross_topic_tag_matches = []
    topic_only_matches = []

    for q in all_questions:
        if grade_min_val and q.grade_max and q.grade_max < grade_min_val:
            continue
        if grade_max_val and q.grade_min and q.grade_min > grade_max_val:
            continue

        q_tags_lower = [t.strip().lstrip("#").strip().lower() for t in (q.tags or []) if isinstance(t, str)]
        matches_topic = bool(topic_str and topic_str.lower() in (q.topic or "").lower())
        matches_tags = bool(
            tag_list and any(
                any(t == qt or t in qt or qt in t for t in tag_list)
                for qt in q_tags_lower
            )
        )

        if matches_topic and matches_tags:
            exact_matches.append(q)
        elif matches_tags:
            cross_topic_tag_matches.append(q)
        elif matches_topic:
            topic_only_matches.append(q)

    combined_pool = exact_matches + cross_topic_tag_matches
    if not tag_list:
        combined_pool = topic_only_matches

    diff_counts = {"Easy": 0, "Medium": 0, "Hard": 0}
    for q in combined_pool:
        d = q.difficulty or "Medium"
        diff_counts[d] = diff_counts.get(d, 0) + 1

    sample_previews = [
        {
            "id": q.id,
            "question_text": q.question_text,
            "answer": q.answer,
            "difficulty": q.difficulty,
            "topic": q.topic,
            "tags": q.tags or []
        }
        for q in combined_pool[:3]
    ]

    total = len(combined_pool)
    suggested_mode = "HISTORICAL" if total >= 5 else "NEW"

    return {
        "topic": topic,
        "tags": tag_list,
        "total_available": total,
        "exact_matches_count": len(exact_matches),
        "cross_topic_tag_matches_count": len(cross_topic_tag_matches),
        "difficulty_breakdown": diff_counts,
        "suggested_mode": suggested_mode,
        "sample_questions": sample_previews
    }


@router.get("", response_model=List[QuestionResponse])
async def search_questions(
    query: Optional[str] = Query(None),
    topic: Optional[str] = Query(None),
    subtopic: Optional[str] = Query(None),
    tag: Optional[str] = Query(None),
    grade_min: Optional[int] = Query(None),
    grade_max: Optional[int] = Query(None),
    difficulty: Optional[str] = Query(None),
    duplicate_status: Optional[str] = Query(None),
    document_id: Optional[str] = Query(None),
    document_ids: Optional[str] = Query(None, description="Comma-separated document IDs for multi-deck or series filtering"),
    document_title: Optional[str] = Query(None),
    question_format: Optional[str] = Query(None, description="Filter by format: CONNECT_4, THREE_CLUE, ARRANGE_ORDER, QA, VISUAL_CLUE, AUDIO_CLUE, VIDEO_CLUE"),
    format: Optional[str] = Query(None, description="Alias for question_format"),
    slot: Optional[str] = Query(None, description="LIVE | RESERVE | EXAMPLE"),
    play_mode: Optional[str] = Query(None, description="BUZZER | DIRECTED | PASS | AUDIENCE | TIEBREAK | ALL_ON_SCREEN | BUFFER"),
    round_type: Optional[str] = Query(None, description="BUZZER | POTPOURRI"),
    match: Optional[str] = Query("exact", description="exact: every typed word must appear in the question (default). smart: semantic ranking with synonyms"),
    sort_by: Optional[str] = Query("created_at"),
    sort_order: Optional[str] = Query("desc"),
    held: Optional[str] = Query(None, description="exclude: leave out possible duplicates and everything in Needs Review (they live on their own tabs)"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    response: Response = None,
    db: Session = Depends(get_db)
):
    # Normalize inputs in case of direct Python function calls
    query_str = query if isinstance(query, str) and query.strip() else None
    topic_str = topic if isinstance(topic, str) and topic.strip() else None
    subtopic_str = subtopic if isinstance(subtopic, str) and subtopic.strip() else None
    tag_str = tag if isinstance(tag, str) and tag.strip() else None
    diff_str = difficulty if isinstance(difficulty, str) and difficulty.strip() else None
    dup_status_str = duplicate_status if isinstance(duplicate_status, str) and duplicate_status.strip() else None
    doc_id_str = document_id if isinstance(document_id, str) and document_id.strip() else None
    doc_ids_list: List[str] = []
    if doc_id_str:
        doc_ids_list.append(doc_id_str)
    if isinstance(document_ids, str) and document_ids.strip():
        for part in document_ids.split(","):
            did = part.strip()
            if did and did not in doc_ids_list:
                doc_ids_list.append(did)
    doc_title_str = document_title if isinstance(document_title, str) and document_title.strip() else None
    fmt_raw = question_format or format
    fmt_str = fmt_raw.strip().upper() if isinstance(fmt_raw, str) and fmt_raw.strip() else None
    slot_str = slot.strip().upper() if isinstance(slot, str) and slot.strip() else None
    play_mode_str = play_mode.strip().upper() if isinstance(play_mode, str) and play_mode.strip() else None
    round_type_str = normalize_round_type(round_type) if isinstance(round_type, str) else None
    grade_min_val = grade_min if isinstance(grade_min, int) else None
    grade_max_val = grade_max if isinstance(grade_max, int) else None
    _allowed_sort = {"created_at", "question_text", "topic", "subtopic", "difficulty",
                     "difficulty_score", "curiosity_score", "grade_min", "grade_max"}
    sort_by_str = sort_by if isinstance(sort_by, str) and sort_by in _allowed_sort else "created_at"
    sort_order_str = sort_order if isinstance(sort_order, str) else "desc"
    limit_int = limit if isinstance(limit, int) else 50
    offset_int = offset if isinstance(offset, int) else 0

    page_info: Dict[str, Any] = {}

    def _send_total() -> None:
        """Expose how many rows match the filters (not just this page) so the UI can page and show a total. The body
        stays a plain list. Only the filtered path knows the exact total; the semantic-search path sends none."""
        if response is not None and page_info.get("total") is not None:
            response.headers["X-Total-Count"] = str(page_info["total"])

    smart_match = isinstance(match, str) and match.strip().lower() == "smart"
    hide_held = isinstance(held, str) and held.strip().lower() == "exclude"

    def _filtered_search(override_doc_ids: Optional[List[str]] = None, keywords: Optional[str] = None):
        target_doc_ids = override_doc_ids if override_doc_ids is not None else doc_ids_list
        # A list row only shows the deck name and slide number, and never the vector, so only those are loaded
        # (the deck's progress log and the slide's text and vector made each row about 5 KB). The duplicate's text
        # is filled for the whole page by _enrich in one query.
        q_builder = db.query(Question, Document, Slide).\
            options(defer(Question.embedding),
                    load_only(Document.id, Document.title, Document.filename),
                    load_only(Slide.id, Slide.slide_number)).\
            outerjoin(Document, Question.document_id == Document.id).\
            outerjoin(Slide, Question.slide_id == Slide.id)

        q_builder = apply_question_scope_filters(
            q_builder,
            document_ids=target_doc_ids or None,
            document_title=doc_title_str,
            duplicate_status=dup_status_str,
            subtopic=subtopic_str,
            tag=tag_str,
            difficulty=diff_str,
            slot=slot_str,
            play_mode=play_mode_str,
            round_type=round_type_str,
            question_format=fmt_str,
            include_untrusted=(not hide_held),
            only_trusted=hide_held,
            require_completed_doc=hide_held,
        )
        if hide_held:
            q_builder = q_builder.filter(trusted_question_clause())
            if not slot_str:
                q_builder = q_builder.filter(or_(Question.slot.is_(None), Question.slot != "EXAMPLE"))
        if keywords:
            q_builder = apply_keyword_filter(q_builder, keywords)
        if topic_str:
            q_builder = q_builder.filter(
                or_(
                    Question.topic.ilike(f"%{topic_str}%"),
                    Question.subtopic.ilike(f"%{topic_str}%")
                )
            )
        if grade_min_val is not None:
            q_builder = q_builder.filter(Question.grade_min >= grade_min_val)
        if grade_max_val is not None:
            q_builder = q_builder.filter(Question.grade_max <= grade_max_val)

        page_info["total"] = int(q_builder.with_entities(func.count(Question.id)).order_by(None).scalar() or 0)

        # Sorting (id breaks ties so a row can never appear on two pages or be skipped between them)
        sort_col = getattr(Question, sort_by_str, Question.created_at)
        if sort_order_str == "asc":
            q_builder = q_builder.order_by(asc(sort_col), asc(Question.id))
        else:
            q_builder = q_builder.order_by(desc(sort_col), asc(Question.id))

        items = q_builder.offset(offset_int).limit(limit_int).all()

        output = []
        for q, doc, slide in items:
            output.append(to_question_response(q, doc, slide))
        return _enrich(db, output)

    if query_str:
        # 1. Resolve explicit or fuzzy deck/source references in query_str (e.g. "Agastya", "aghtya", "aghtya radio")
        def _resolve_source_scope():
            from backend.app.services.source_grouping import resolve_deck_query
            from backend.app.services.prompt_quiz.retrieval import SYNONYMS, tokenize as pq_tokenize
            from backend.app.services.prompt_quiz.interpreter_llm import V6_THEMES

            all_docs, topic_words = _search_scope_lists(db)
            if doc_ids_list:
                wanted = set(doc_ids_list)
                docs_rows = [d for d in all_docs if d["id"] in wanted]
            else:
                docs_rows = list(all_docs)
            if not docs_rows:
                return None

            extra_excl = set(SYNONYMS.keys()) | {w for t in V6_THEMES for w in pq_tokenize(t)}
            # Don't hijack single-word global searches when the word is an actual Question topic/subtopic outside matched decks

            resolved = resolve_deck_query(
                query_str,
                docs_rows,
                extra_excluded=(extra_excl | (topic_words if not doc_ids_list else set())),
                is_prompt=False,
            )
            return resolved

        resolved_scope = await asyncio.to_thread(_resolve_source_scope)
        effective_doc_ids = list(doc_ids_list)
        effective_query = query_str

        if resolved_scope and resolved_scope["doc_ids"]:
            effective_doc_ids = resolved_scope["doc_ids"]
            effective_query = resolved_scope["remaining_query"]
            # Pure source/deck lookup (e.g. "Agastya" or "aghtya" or "Agastya Set 2 Prelims") -> strict SQL listing
            if not effective_query:
                _res = await asyncio.to_thread(lambda: _filtered_search(override_doc_ids=effective_doc_ids))
                _send_total()
                return _res

        if not smart_match:
            # Exact words: only questions that actually contain every typed word, paged with a true total.
            _res = await asyncio.to_thread(
                lambda: _filtered_search(override_doc_ids=effective_doc_ids, keywords=effective_query))
            _send_total()
            return _res

        # 2. Perform semantic/hybrid search strictly scoped to active deck/source and vault filters
        retriever = HybridRetriever(db)
        has_hard_scope = bool(
            effective_doc_ids or doc_title_str or dup_status_str or subtopic_str
            or tag_str or diff_str or slot_str or play_mode_str or round_type_str or fmt_str
        )
        results = await retriever.search(
            query=effective_query,
            topic=topic_str,
            tags=[tag_str] if tag_str else None,
            grade_min=grade_min_val,
            grade_max=grade_max_val,
            difficulty=diff_str,
            limit=limit_int,
            document_ids=effective_doc_ids or None,
            document_title=doc_title_str,
            subtopic=subtopic_str,
            duplicate_status=dup_status_str,
            slot=slot_str,
            play_mode=play_mode_str,
            round_type=round_type_str,
            question_format=fmt_str,
            difficulty_strict=bool(diff_str),
            require_tag_match=bool(tag_str),
            allow_relax=not has_hard_scope,
            include_untrusted=(not hide_held),
            only_trusted=hide_held,
            require_completed_doc=hide_held,
        )

        def _assemble():
            trusted_ids = None
            if hide_held and results:
                ids = [r["question"].id for r in results]
                trusted_ids = {row[0] for row in db.query(Question.id).filter(
                    Question.id.in_(ids), trusted_question_clause()).all()}
            output = []
            seen_q_ids = set()
            for r in results:
                if trusted_ids is not None and r["question"].id not in trusted_ids:
                    continue
                if r["question"].id not in seen_q_ids:
                    seen_q_ids.add(r["question"].id)
                    output.append(to_question_response(r["question"], r["document"], r["slide"]))
            return _enrich(db, output[:limit_int])

        return await asyncio.to_thread(_assemble)

    _res = await asyncio.to_thread(_filtered_search)
    _send_total()
    return _res

@router.get("/duplicates", response_model=List[QuestionResponse])
def list_duplicate_candidates(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db)
):
    """
    Lists all questions flagged with duplicate_status == 'POSSIBLE_DUPLICATE' for human review.
    """
    items = db.query(Question, Document, Slide).\
        options(selectinload(Question.duplicate_of)).\
        outerjoin(Document, Question.document_id == Document.id).\
        outerjoin(Slide, Question.slide_id == Slide.id).\
        filter(Question.duplicate_status == "POSSIBLE_DUPLICATE").\
        order_by(desc(Question.duplicate_similarity)).\
        offset(offset).limit(limit).all()

    return _enrich(db, [to_question_response(q, doc, slide) for q, doc, slide in items])


@router.get("/duplicates/count", response_model=Dict[str, int])
def duplicate_candidates_count(db: Session = Depends(get_db)):
    """Count questions flagged with duplicate_status == 'POSSIBLE_DUPLICATE' in one query."""
    n = db.query(func.count(Question.id)).filter(
        Question.duplicate_status == "POSSIBLE_DUPLICATE"
    ).scalar()
    return {"count": int(n or 0)}


def _needs_review_ids(db: Session):
    """Determine which questions belong in the review queue vs well-tagged.
    
    A question needs review if:
    1. Truly uncategorized: No QshalaTag at all, or subtopic_l2 is missing/empty/Uncategorized.
    2. Confused / low-confidence: Model marked fit='weak' or fit='none', confidence < 0.65, or chunk failed.
    
    A question is well-tagged (excluded from review) if:
    - It has been reviewed/confirmed by a human (source='HUMAN' or verified_by is set), OR
    - It has a high-confidence, valid canonical taxonomy subtopic tagged by AI.
    """
    from sqlalchemy import select
    from backend.app.services.review_queue import well_tagged_ids

    well_tagged = well_tagged_ids()
    needs_review = select(Question.id).filter(~Question.id.in_(well_tagged)).scalar_subquery()
    return needs_review, well_tagged


def _confirm_format_reading(q: Question) -> bool:
    """Mark a held question as checked by a person (it leaves the review queue). True if it changed.

    Older questions have no ``extraction`` block; they are released too, and no block is added to them, because a
    payload that gains one starts being rendered as the new format.
    """
    import copy
    fp = q.format_payload
    ex = fp.get("extraction") if isinstance(fp, dict) else None
    if not (q.format_needs_review or (isinstance(ex, dict) and ex.get("needs_review"))):
        return False
    if isinstance(ex, dict):
        new = copy.deepcopy(fp)
        new["extraction"].update({"needs_review": False, "reviewed": True, "route": "accept"})
        q.format_payload = new
    from backend.app.services.ingestion.canonical_gate import set_format_review
    set_format_review(q, False, reason="accepted by a person", actor="human")
    return True


def _format_flagged_clause():
    """Questions whose format reading was flagged at ingestion (confidence < 0.7, an unreadable Arrange order, a List It
    that does not add up...) and that nobody has confirmed yet."""
    return Question.format_needs_review.is_(True)


@router.get("/needs-review", response_model=List[QuestionResponse])
def list_review_candidates(
    kind: Optional[str] = Query(None, description="Filter queue: all | format | tag"),
    question_format: Optional[str] = Query(None, description="Only this format (same aliases as bank search)"),
    round_type: Optional[str] = Query(None, description="BUZZER | POTPOURRI"),
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """Questions that need human review: broken/held format or content, or untrusted/weak topic tags.
    Use ?kind=format or ?kind=tag to view each bucket separately."""
    from backend.app.services.review_queue import needs_review_clause
    from backend.app.services.retrieval.hybrid_retriever import filter_by_question_format

    items = db.query(Question, Document, Slide).\
        options(selectinload(Question.duplicate_of)).\
        outerjoin(Document, Question.document_id == Document.id).\
        outerjoin(Slide, Question.slide_id == Slide.id).\
        filter(needs_review_clause(kind))
    if isinstance(question_format, str) and question_format.strip():
        items = filter_by_question_format(items, question_format)
    if isinstance(round_type, str) and round_type.strip():
        items = items.filter(Question.round_type == normalize_round_type(round_type))
    items = items.\
        order_by(Question.format_needs_review.is_(True).desc(), desc(Question.created_at), asc(Question.id)).\
        offset(offset).limit(limit).all()
    return _enrich(db, [to_question_response(q, doc, slide) for q, doc, slide in items])


@router.get("/anomalies/summary", response_model=Dict[str, Any])
def anomalies_summary(document_id: Optional[str] = None, db: Session = Depends(get_db)):
    """Read-only bank health: anomaly counts per rule, with examples and the worst decks."""
    from backend.app.services.ingestion.anomaly_scan import scan_questions
    return scan_questions(db, document_id=document_id)


@router.get("/needs-review/count", response_model=Dict[str, int])
def review_candidates_count(
    question_format: Optional[str] = Query(None, description="Only this format (same aliases as bank search)"),
    round_type: Optional[str] = Query(None, description="BUZZER | POTPOURRI"),
    db: Session = Depends(get_db),
):
    from backend.app.services.review_queue import needs_review_clause
    from backend.app.services.retrieval.hybrid_retriever import filter_by_question_format

    def _count(kind: Optional[str] = None) -> int:
        q = db.query(func.count(func.distinct(Question.id))).filter(needs_review_clause(kind))
        if isinstance(question_format, str) and question_format.strip():
            q = filter_by_question_format(q, question_format)
        if isinstance(round_type, str) and round_type.strip():
            q = q.filter(Question.round_type == normalize_round_type(round_type))
        return q.scalar()

    total = _count()
    format_count = _count("format")
    tag_count = _count("tag")
    return {
        "count": int(total or 0),
        "format_count": int(format_count or 0),
        "tag_count": int(tag_count or 0),
    }


@router.post("/{question_id}/accept-review", response_model=QuestionResponse)
def accept_review(question_id: str, db: Session = Depends(get_db)):
    """Confirm a question's draft or uncategorized status.
    Promotes the latest QshalaTag to 'confirmed' with verified_by='quizmaster'
    so it leaves the review queue. If the question was completely untagged,
    creates a confirmed human tag."""
    from datetime import datetime, timezone
    from backend.app.models.qshala_tag import QshalaTag, QshalaTagChange
    item = db.query(Question, Document, Slide).\
        outerjoin(Document, Question.document_id == Document.id).\
        outerjoin(Slide, Question.slide_id == Slide.id).\
        filter(Question.id == question_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Question not found")
    q, doc, slide = item
    if not (q.question_text or "").strip() or not (q.answer or "").strip():
        raise HTTPException(status_code=400, detail="Cannot accept a question with empty text or answer")
    _confirm_format_reading(q)
    from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm
    canonicalize_question_orm(q, preserve_human_release=True)

    tag = db.query(QshalaTag).filter(
        QshalaTag.question_id == question_id,
        QshalaTag.status != "superseded",
    ).order_by(desc(QshalaTag.created_at)).first()
    if tag is not None:
        for prev in db.query(QshalaTag).filter(
                QshalaTag.question_id == question_id, QshalaTag.status == "confirmed").all():
            if prev.id != tag.id:
                prev.status = "superseded"
        tag.status = "confirmed"
        tag.verified_by = "quizmaster"
        tag.verified_at = datetime.now(timezone.utc)
        if not tag.subtopic_l2 or tag.subtopic_l2 in ("Uncategorized", "General Knowledge", "None", "Unknown"):
            tag.subtopic_l2 = q.subtopic or tag.topic_l1 or q.topic or "General Knowledge"
        if tag.fit in ("weak", "none", None):
            tag.fit = "good"
        if (tag.confidence or 0.0) < 0.70:
            tag.confidence = 0.90
        db.add(QshalaTagChange(question_id=question_id, from_tag_id=None, to_tag_id=tag.id,
                               change_type="PROMOTE", actor="quizmaster", reason="accepted from review"))
        try:
            from backend.app.services.question_meta_service import apply_tag_to_meta
            from backend.app.services.tagging import topic_paths as _tp
            apply_tag_to_meta(db, question_id, tag)
            if not _tp.has_human_paths(db, question_id) and (tag.topic_l1 or tag.subtopic_l2):
                _tp.replace_paths(
                    db, question_id,
                    [{"l1": tag.topic_l1 or q.topic, "l2": tag.subtopic_l2, "keywords": list(tag.keywords_l3 or [])}],
                    source="HUMAN", actor="quizmaster", record_history=False, question=q,
                )
        except Exception:
            pass
        db.commit()
    else:
        topic_l1 = q.topic or "General Knowledge"
        subtopic_l2 = q.subtopic or topic_l1
        tag = QshalaTag(
            question_id=question_id,
            taxonomy_version="v6",
            model_version="manual",
            source="HUMAN",
            topic_l1=topic_l1,
            subtopic_l2=subtopic_l2,
            fit="good",
            confidence=0.90,
            status="confirmed",
            verified_by="quizmaster",
            verified_at=datetime.now(timezone.utc),
            verification_notes="accepted from review"
        )
        db.add(tag)
        try:
            from backend.app.services.question_meta_service import apply_tag_to_meta
            apply_tag_to_meta(db, question_id, tag)
        except Exception:
            pass
        db.commit()

    _invalidate_caches()
    return _enrich_one(db, to_question_response(q, doc, slide))


@router.get("/{question_id}", response_model=QuestionResponse)
def get_question(question_id: str, db: Session = Depends(get_db)):
    item = db.query(Question, Document, Slide).\
        outerjoin(Document, Question.document_id == Document.id).\
        outerjoin(Slide, Question.slide_id == Slide.id).\
        filter(Question.id == question_id).first()

    if not item:
        raise HTTPException(status_code=404, detail="Question not found")

    q, doc, slide = item
    return _enrich_one(db, to_question_response(q, doc, slide))

@router.post("/{question_id}/resolve-duplicate", response_model=QuestionResponse)
def resolve_question_duplicate(
    question_id: str,
    req: DuplicateResolveRequest,
    db: Session = Depends(get_db)
):
    """
    Resolves a question flagged as POSSIBLE_DUPLICATE:
    - CONFIRM_DUPLICATE: marks question as confirmed duplicate and merges provenance with original.
    - DISMISS_UNIQUE: marks question as verified UNIQUE / RESOLVED.
    - MERGE: updates occurrence count and merges source deck references.
    """
    item = db.query(Question, Document, Slide).\
        outerjoin(Document, Question.document_id == Document.id).\
        outerjoin(Slide, Question.slide_id == Slide.id).\
        filter(Question.id == question_id).first()

    if not item:
        raise HTTPException(status_code=404, detail="Question not found")

    q, doc, slide = item
    action = req.action.upper()

    if action in ["CONFIRM_DUPLICATE", "MERGE"]:
        if not q.duplicate_of_id:
            raise HTTPException(status_code=400, detail="Cannot confirm duplicate without a target duplicate_of_id")
        original = db.query(Question).filter(Question.id == q.duplicate_of_id).first()
        if not original:
            raise HTTPException(status_code=404, detail="Target original question for duplicate merge no longer exists")
        q.duplicate_status = "CONFIRMED_DUPLICATE"
        keep_target = (getattr(req, "keep", None) or "EXISTING").upper()
        from backend.app.models.qshala_tag import QshalaQuestionMetadata, QshalaTag, QshalaTagChange
        from backend.app.models.question_meta import QuestionEditHistory, QuestionRepeat, QuestionTopicPath
        from backend.app.models.quiz import RetrievalSource
        from backend.app.services.question_meta_service import add_repeat, meta_to_dict
        from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm, sync_document_question_count

        dup_meta = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == q.id).first()
        orig_meta = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == original.id).first()

        prev_doc_id = original.document_id
        prev_slide_range = original.source_slide_range

        if keep_target == "CANDIDATE":
            # User chose to keep newly ingested candidate: copy candidate's text, format, & media cleanly (is not None so [] clears stale arrays)
            original.question_text = q.question_text
            original.answer = q.answer
            if q.options is not None:
                original.options = q.options
            if q.explanation is not None:
                original.explanation = q.explanation
            if q.topic:
                original.topic = q.topic
            if q.subtopic is not None:
                original.subtopic = q.subtopic
            if q.topics is not None:
                original.topics = q.topics
            if q.tags is not None:
                original.tags = q.tags
            if q.question_format:
                original.question_format = q.question_format
            original.round_type = q.round_type or original.round_type
            original.format_payload = q.format_payload
            original.format_data = q.format_data
            if q.difficulty:
                original.difficulty = q.difficulty
            if q.difficulty_score is not None:
                original.difficulty_score = q.difficulty_score
            if q.cognitive_level:
                original.cognitive_level = q.cognitive_level
            if q.grade_min is not None:
                original.grade_min = q.grade_min
            if q.grade_max is not None:
                original.grade_max = q.grade_max
            if q.audience_suitability is not None:
                original.audience_suitability = q.audience_suitability
            if q.image_refs is not None:
                original.image_refs = q.image_refs
            if q.question_images is not None:
                original.question_images = q.question_images
            if q.answer_images is not None:
                original.answer_images = q.answer_images
            if q.audio_refs is not None:
                original.audio_refs = q.audio_refs
            if q.question_audio is not None:
                original.question_audio = q.question_audio
            if q.answer_audio is not None:
                original.answer_audio = q.answer_audio
            if q.video_refs is not None:
                original.video_refs = q.video_refs
            if q.question_videos is not None:
                original.question_videos = q.question_videos
            if q.answer_videos is not None:
                original.answer_videos = q.answer_videos
            if q.visual_clues is not None:
                original.visual_clues = q.visual_clues
            if q.audio_transcript is not None:
                original.audio_transcript = q.audio_transcript
            if q.video_transcript is not None:
                original.video_transcript = q.video_transcript
            if q.raw_media_refs is not None:
                original.raw_media_refs = q.raw_media_refs
            if q.embedding is not None:
                original.embedding = q.embedding
            if q.embedding_model:
                original.embedding_model = q.embedding_model
            if q.content_hash:
                original.content_hash = q.content_hash
            # The kept row now IS the candidate: take its review state too. Otherwise a stale hold (and the original's
            # script hold codes) outlive the content they were about; canonicalize below re-holds on a real HIGH anomaly.
            original.anomalies_json = list(q.anomalies_json or [])
            if bool(original.format_needs_review) != bool(q.format_needs_review):
                from backend.app.services.ingestion.canonical_gate import set_format_review
                set_format_review(original, bool(q.format_needs_review), actor="human", db=db,
                                  reason="kept the duplicate candidate's content and review state")

            # Migrate candidate tags/paths/metadata onto canonical `original.id` before deleting candidate
            cand_tags = db.query(QshalaTag).filter(QshalaTag.question_id == q.id).all()
            if cand_tags:
                for prev_t in db.query(QshalaTag).filter(QshalaTag.question_id == original.id, QshalaTag.status != "superseded").all():
                    prev_t.status = "superseded"
                for ct in cand_tags:
                    ct.question_id = original.id
                db.query(QshalaTagChange).filter(QshalaTagChange.question_id == q.id).update(
                    {QshalaTagChange.question_id: original.id}, synchronize_session=False
                )
            cand_paths = db.query(QuestionTopicPath).filter(QuestionTopicPath.question_id == q.id).all()
            if cand_paths:
                db.query(QuestionTopicPath).filter(QuestionTopicPath.question_id == original.id).delete(synchronize_session=False)
                for cp in cand_paths:
                    cp.question_id = original.id
            if dup_meta is not None:
                if orig_meta is not None:
                    orig_meta.question_format = dup_meta.question_format
                    orig_meta.media_type = dup_meta.media_type
                    orig_meta.quiz_name = dup_meta.quiz_name or orig_meta.quiz_name
                    orig_meta.round_number = dup_meta.round_number if dup_meta.round_number is not None else orig_meta.round_number
                    orig_meta.question_number = dup_meta.question_number if dup_meta.question_number is not None else orig_meta.question_number
                else:
                    dup_meta.question_id = original.id

            # Switch primary deck & slide pointers to candidate deck
            original.document_id = q.document_id
            original.slide_id = q.slide_id
            original.answer_slide_id = q.answer_slide_id
            original.source_slide_range = q.source_slide_range
            if q.source_year:
                original.source_year = q.source_year

            if prev_doc_id != q.document_id:
                add_repeat(db, original, prev_doc_id, meta_to_dict(orig_meta), prev_slide_range,
                           match_type="CONFIRMED")

        if q.document_id == original.document_id:
            original.occurrence_count = (original.occurrence_count or 1) + 1
        else:
            repeat_doc_id = prev_doc_id if keep_target == "CANDIDATE" else q.document_id
            repeat_meta = orig_meta if keep_target == "CANDIDATE" else dup_meta
            repeat_range = prev_slide_range if keep_target == "CANDIDATE" else q.source_slide_range

            rep = add_repeat(db, original, repeat_doc_id, meta_to_dict(repeat_meta), repeat_range,
                             match_type="CONFIRMED")
            if rep is not None:
                original.occurrence_count = (original.occurrence_count or 1) + 1
            prov = [
                p if isinstance(p, dict) else {"document_id": str(p), "slide_id": None}
                for p in (original.provenance_decks or [])
                if isinstance(p, (dict, str))
            ]
            for d_id, s_id in [(q.document_id, q.slide_id), (prev_doc_id, None)]:
                if d_id and not any(p.get("document_id") == d_id for p in prov):
                    prov.append({"document_id": d_id, "slide_id": s_id})
            original.provenance_decks = prov

        # Repoint any downstream duplicate chains and quiz provenance links before deleting candidate `q`
        db.query(Question).filter(Question.duplicate_of_id == q.id).update(
            {Question.duplicate_of_id: original.id}, synchronize_session=False
        )
        db.query(RetrievalSource).filter(RetrievalSource.historical_question_id == q.id).update(
            {RetrievalSource.historical_question_id: original.id}, synchronize_session=False
        )
        db.query(QuestionRepeat).filter(QuestionRepeat.question_id == q.id).update(
            {QuestionRepeat.question_id: original.id}, synchronize_session=False
        )
        db.query(QuestionEditHistory).filter(QuestionEditHistory.question_id == q.id).update(
            {QuestionEditHistory.question_id: original.id}, synchronize_session=False
        )

        canonicalize_question_orm(original)
        cand_doc_id = q.document_id
        orig_doc_id = original.document_id
        db.delete(q)
        db.flush()
        sync_document_question_count(db, cand_doc_id)
        sync_document_question_count(db, orig_doc_id)
        if prev_doc_id and prev_doc_id not in (cand_doc_id, orig_doc_id):
            # Keep Candidate across decks moves the kept row into the candidate's deck: its old deck lost a row.
            sync_document_question_count(db, prev_doc_id)
        db.commit()
        _invalidate_caches()
        o_item = db.query(Question, Document, Slide).\
            outerjoin(Document, Question.document_id == Document.id).\
            outerjoin(Slide, Question.slide_id == Slide.id).\
            filter(Question.id == original.id).first()
        return _enrich_one(db, to_question_response(*o_item))
    elif action in ["DISMISS_UNIQUE", "RESOLVE"]:
        q.duplicate_status = "RESOLVED"
        # A dismissed pair is not a duplicate: drop the pointer, or the exporter would still credit the other question
        # as this one's source (exporter reads duplicate_of_id as historical_question_id).
        if q.duplicate_of_id:
            from backend.app.services.question_meta_service import log_edit
            log_edit(db, q.id, "duplicate_of_id", q.duplicate_of_id, None, kind="EDIT", actor="human")
            q.duplicate_of_id = None
        from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm
        canonicalize_question_orm(q)
    else:
        raise HTTPException(status_code=400, detail=f"Unknown resolution action: {req.action}")

    db.commit()
    db.refresh(q)
    _invalidate_caches()
    return _enrich_one(db, to_question_response(q, doc, slide))

@router.patch("/{question_id}", response_model=QuestionResponse)
def update_question(
    question_id: str,
    payload: QuestionUpdate,
    db: Session = Depends(get_db)
):
    """
    Update tags, topics, or content fields for a question in the Question Vault.
    Provides full curation control to teachers and quizmasters.
    """
    item = db.query(Question, Document, Slide).\
        outerjoin(Document, Question.document_id == Document.id).\
        outerjoin(Slide, Question.slide_id == Slide.id).\
        filter(Question.id == question_id).first()

    if not item:
        raise HTTPException(status_code=404, detail="Question not found")

    q, doc, slide = item
    from backend.app.services.embedding_refresh import embedding_fields, refresh_after_edit
    words_before = embedding_fields(q)

    if payload.tags is not None:
        # Clean, trim, strip leading '#', and deduplicate case-insensitively while preserving order
        cleaned_tags = []
        seen = set()
        for t in payload.tags:
            if not isinstance(t, str):
                continue
            clean = t.strip()
            if clean.startswith("#"):
                clean = clean[1:].strip()
            if clean and clean.lower() not in seen:
                seen.add(clean.lower())
                cleaned_tags.append(clean)
        q.tags = cleaned_tags

    if payload.topics is not None:
        cleaned_topics = []
        seen_topics = set()
        for top in payload.topics:
            if not isinstance(top, str):
                continue
            c = top.strip()
            if c and c.lower() not in seen_topics:
                seen_topics.add(c.lower())
                cleaned_topics.append(c)
        q.topics = cleaned_topics
        if cleaned_topics and not payload.topic:
            q.topic = cleaned_topics[0]

    if payload.topic is not None:
        q.topic = payload.topic.strip()
    if payload.subtopic is not None:
        q.subtopic = payload.subtopic.strip()
    if payload.difficulty is not None:
        q.difficulty = payload.difficulty.strip()
    if payload.question_text is not None:
        clean_qt = payload.question_text.strip()
        if not clean_qt:
            raise HTTPException(status_code=400, detail="Question text cannot be empty")
        q.question_text = clean_qt
    if payload.answer is not None:
        clean_ans = payload.answer.strip()
        if not clean_ans:
            raise HTTPException(status_code=400, detail="Answer cannot be empty")
        q.answer = clean_ans
    if payload.explanation is not None:
        q.explanation = payload.explanation.strip()
    if payload.visual_clues is not None:
        q.visual_clues = payload.visual_clues.strip() or None
    if payload.slot is not None:
        slot_v = payload.slot.strip().upper()
        if slot_v not in ALLOWED_SLOTS:
            raise HTTPException(status_code=400, detail=f"slot must be one of {sorted(ALLOWED_SLOTS)}")
        q.slot = slot_v
    if payload.play_mode is not None:
        pm = payload.play_mode.strip().upper()
        if pm and pm not in ALLOWED_PLAY_MODES:
            raise HTTPException(status_code=400, detail=f"play_mode must be one of {sorted(ALLOWED_PLAY_MODES)}")
        q.play_mode = pm or None

    touches_images = (payload.question_images is not None or payload.answer_images is not None
                      or payload.clue_images is not None)
    before_urls = _picture_urls(q) if touches_images else set()
    if touches_images:
        if payload.clue_images is not None:
            # Connect: these ARE the question's numbered pictures, so they are written into the question itself
            # (format_payload items, renumbered 1..n in this order) as well as the flat list below.
            clue = _clean_image_urls(payload.clue_images)
            _set_connect_items(q, clue)
            q_imgs = clue
        elif payload.question_images is not None:
            q_imgs = _clean_image_urls(payload.question_images)
        else:
            q_imgs = list(q.question_images or [])
        a_imgs = _clean_image_urls(payload.answer_images) if payload.answer_images is not None else list(q.answer_images or [])
        a_imgs = [u for u in a_imgs if u not in q_imgs]     # a picture has one role
        q.question_images = q_imgs
        q.answer_images = a_imgs
        # image_refs is the catch-all (question + answer pictures). Keep it in step so a removed picture cannot come
        # back through the display fallback; with no question pictures it is left empty, as that fallback would
        # otherwise show the answer pictures as question pictures.
        q.image_refs = list(dict.fromkeys(q_imgs + a_imgs)) if q_imgs else []

    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm
    from backend.app.services.question_meta_service import infer_media_type

    canonicalize_question_orm(q)
    meta_row = db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == q.id).first()
    if meta_row is not None and "media_type" not in (meta_row.manual_fields or []):
        meta_row.media_type = infer_media_type(q)

    db.commit()
    db.refresh(q)
    if refresh_after_edit(db, q, words_before):
        db.refresh(q)
    _invalidate_caches()
    response = _enrich_one(db, to_question_response(q, doc, slide))
    if touches_images:
        # Pictures taken off this question are deleted from storage too, unless anything else still uses them
        # (see services/media_cleanup.py). Runs after the commit; a failure there never fails the save.
        removed = before_urls - _picture_urls(q)
        if removed:
            media_cleanup.delete_unreferenced(db, removed)
    return response

MAX_IMAGES_PER_QUESTION = 50


def _picture_urls(q: Question) -> set:
    """Every picture URL this question points at: the flat lists plus a Connect question's numbered items."""
    urls = set()
    for col in ("question_images", "answer_images", "image_refs"):
        urls.update(u for u in (getattr(q, col, None) or []) if isinstance(u, str) and u)
    payload = getattr(q, "format_payload", None)
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        urls.update(it["image"] for it in payload["items"] if isinstance(it, dict) and isinstance(it.get("image"), str) and it["image"])
    return urls


def _set_connect_items(q: Question, urls: List[str]) -> None:
    """Replace a Connect question's numbered pictures. Items keep any extra fields they had; order is renumbered 1..n.
    Everything else in the payload (hint, speaker-note labels, scoring, answer) is left exactly as it was."""
    payload = q.format_payload
    if not (isinstance(payload, dict) and payload.get("type") == "CONNECT" and isinstance(payload.get("items"), list)):
        raise HTTPException(status_code=400, detail="clue_images can only be set on a Connect question")
    old = {it.get("image"): it for it in payload["items"] if isinstance(it, dict)}
    items = [{**old.get(u, {}), "order": i, "image": u} for i, u in enumerate(urls, start=1)]
    q.format_payload = {**payload, "items": items}


def _clean_image_urls(urls: List[str]) -> List[str]:
    """Trim, de-duplicate (order kept) and validate image URLs: http(s) or a server path such as /static/slides/..."""
    out: List[str] = []
    for u in urls:
        if not isinstance(u, str):
            raise HTTPException(status_code=400, detail="Image entries must be strings")
        u = u.strip()
        if not u:
            continue
        ok = u.lower().startswith(("http://", "https://")) or (u.startswith("/") and not u.startswith("//") and ".." not in u)
        if not ok:
            raise HTTPException(status_code=400, detail=f"Not an allowed image URL: {u[:80]}")
        if u not in out:
            out.append(u)
    if len(out) > MAX_IMAGES_PER_QUESTION:
        raise HTTPException(status_code=400, detail=f"At most {MAX_IMAGES_PER_QUESTION} images per list")
    return out


def _sniff_image(data: bytes):
    """(extension, content type) from the file's own bytes, never from the filename or the client's header."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


def _max_image_bytes() -> int:
    try:
        return int(os.getenv("QUESTION_IMAGE_MAX_BYTES", str(4 * 1024 * 1024)))
    except ValueError:
        return 4 * 1024 * 1024


@router.post("/{question_id}/images")
def upload_question_images(question_id: str, files: List[UploadFile] = File(...), db: Session = Depends(get_db)):
    """Store new pictures for a question and return their URLs. Does not attach them: the caller saves the list it
    wants with PATCH /questions/{id}. Nothing here touches the AI, tags or embeddings."""
    if not db.query(Question.id).filter(Question.id == question_id).first():
        raise HTTPException(status_code=404, detail="Question not found")
    try:
        max_files = int(os.getenv("QUESTION_IMAGE_MAX_FILES", "10"))
    except ValueError:
        max_files = 10
    if not files or len(files) > max_files:
        raise HTTPException(status_code=400, detail=f"Send between 1 and {max_files} images at a time")
    limit = _max_image_bytes()

    staged = []
    for f in files:                                    # validate everything first, so a bad file stores nothing
        data = f.file.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(status_code=413, detail=f"{f.filename or 'image'} is larger than {limit // (1024 * 1024)} MB")
        kind = _sniff_image(data)
        if kind is None:
            raise HTTPException(status_code=400, detail=f"{f.filename or 'file'} is not a PNG, JPEG or WebP image")
        staged.append((data, kind))

    from backend.app.config import settings
    from backend.app.services.storage.r2_storage import get_media_storage
    r2 = get_media_storage()
    urls: List[str] = []
    for data, (ext, ctype) in staged:
        name = f"{uuid.uuid4().hex}.{ext}"
        if r2 is not None:
            try:
                urls.append(r2.upload_bytes(f"questions/{question_id}/{name}", data, ctype))
                continue
            except Exception as e:  # fall back to local disk, like the rest of the media code
                logger.warning("[question-images] R2 upload failed, using local disk: %s", e)
        dest_dir = settings.SLIDES_DIR / "questions" / question_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / name).write_bytes(data)
        urls.append(f"/static/slides/questions/{question_id}/{name}")
    return {"urls": urls}


def _source_max_bytes() -> int:
    try:
        return int(os.getenv("QUESTION_IMAGE_SOURCE_MAX_BYTES", str(25 * 1024 * 1024)))
    except ValueError:
        return 25 * 1024 * 1024


def _local_media_path(url: str):
    """The file on this server's disk for a /static/... picture path, or None. Never leaves the media folders."""
    from backend.app.config import settings
    path = url.split("?")[0]
    if path.startswith("/api/v1/static/"):
        path = path[len("/api/v1"):]
    for prefix, root in (("/static/slides/", settings.SLIDES_DIR), ("/static/", settings.STORAGE_DIR)):
        if path.startswith(prefix):
            root = Path(root).resolve()
            cand = (root / unquote(path[len(prefix):])).resolve()
            try:
                cand.relative_to(root)
            except ValueError:
                return None
            return cand if cand.is_file() else None
    return None


@router.get("/{question_id}/image-source")
def question_image_source(question_id: str, url: str = Query(..., min_length=1), db: Session = Depends(get_db)):
    """The bytes of one of THIS question's pictures, served from the API's own address. The picture editor needs them:
    a browser refuses to export a canvas that drew a picture from another site (the R2 CDN), so the editor loads the
    picture through here instead. Only URLs the question itself lists are served, so this cannot fetch anything else."""
    q = db.query(Question).filter(Question.id == question_id).first()
    if q is None:
        raise HTTPException(status_code=404, detail="Question not found")
    if url not in _picture_urls(q):
        raise HTTPException(status_code=400, detail="That picture is not on this question")
    limit = _source_max_bytes()
    data: Optional[bytes] = None

    local = _local_media_path(url) if url.startswith("/") else None
    if local is not None:
        data = local.read_bytes()[: limit + 1]
    if data is None:
        from backend.app.services.storage.r2_storage import get_media_storage
        r2 = get_media_storage()
        base = getattr(r2, "public_base_url", "") if r2 is not None else ""
        key = None
        if base and url.startswith(base + "/"):
            key = unquote(url[len(base) + 1:].split("?")[0])
        elif url.startswith("/static/") and r2 is not None:
            key = media_cleanup.storage_key(url)
        if key:
            try:
                data = r2.download(key)
            except Exception as e:
                logger.warning("[image-source] R2 read failed for %s: %s", key, type(e).__name__)
    if data is None and url.startswith(("http://", "https://")):
        import httpx
        try:
            with httpx.Client(timeout=20.0, follow_redirects=True,
                              headers={"User-Agent": "Mozilla/5.0 (compatible; QShalaImageEditor/1.0)"}) as http:
                with http.stream("GET", url) as resp:
                    resp.raise_for_status()
                    buf = bytearray()
                    for chunk in resp.iter_bytes():
                        buf.extend(chunk)
                        if len(buf) > limit:
                            break
                    data = bytes(buf)
        except Exception as e:
            logger.warning("[image-source] download failed: %s", type(e).__name__)
    if data is None:
        raise HTTPException(status_code=404, detail="The picture file could not be found")
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"The picture is larger than {limit // (1024 * 1024)} MB")
    kind = _sniff_image(data)
    if kind is None:
        raise HTTPException(status_code=415, detail="Only PNG, JPEG or WebP pictures can be edited")
    return Response(content=data, media_type=kind[1], headers={"Cache-Control": "private, max-age=300"})


ALLOWED_SLOTS = {"LIVE", "RESERVE", "EXAMPLE"}
ALLOWED_PLAY_MODES = {"BUZZER", "DIRECTED", "PASS", "AUDIENCE", "TIEBREAK", "ALL_ON_SCREEN", "BUFFER"}


@router.put("/{question_id}/arrange-order", response_model=QuestionResponse)
def set_arrange_order(question_id: str, body: ArrangeOrderUpdate, db: Session = Depends(get_db)):
    """Enter (or clear) the correct order—and optionally items/prompt/direction—of an Arrange the Order question."""
    import copy
    from backend.app.services.ingestion.format_extractors import direction_from_title, parse_value

    item = db.query(Question, Document, Slide).\
        outerjoin(Document, Question.document_id == Document.id).\
        outerjoin(Slide, Question.slide_id == Slide.id).\
        filter(Question.id == question_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Question not found")
    q, doc, slide = item
    if (q.question_format or "") != "ARRANGE_ORDER":
        raise HTTPException(status_code=400, detail="Not an Arrange the Order question")

    fp = q.format_payload if isinstance(q.format_payload, dict) else {}
    new = copy.deepcopy(fp) if fp else {"type": "ARRANGE_ORDER", "scoring": {"all_correct": 20, "two_correct": 10, "one_correct": 5}}
    new.setdefault("type", "ARRANGE_ORDER")
    new.setdefault("scoring", {"all_correct": 20, "two_correct": 10, "one_correct": 5})

    if body.prompt is not None:
        new["prompt"] = body.prompt.strip()
    elif not new.get("prompt") and (q.question_text or "").strip():
        new["prompt"] = (q.question_text or "").strip()

    if body.direction in ("asc", "desc"):
        new["direction"] = body.direction
    elif body.direction == "" or (body.direction is None and not new.get("direction")):
        new["direction"] = direction_from_title(str(new.get("prompt") or ""))

    if body.items is not None:
        cleaned_items = []
        seen_labels = set()
        for it in body.items:
            txt = (it.text or "").strip()
            if not txt:
                raise HTTPException(status_code=400, detail=f"Item {it.label} must have non-empty text")
            if it.label in seen_labels or it.label < 1:
                raise HTTPException(status_code=400, detail="Item labels must be unique positive integers")
            seen_labels.add(it.label)
            val = (it.value or "").strip() or None
            img = (it.image or "").strip() or None
            cleaned_items.append({
                "label": it.label,
                "text": txt,
                "value": val,
                "value_num": parse_value(val) if val else None,
                "image": img,
            })
        if len(cleaned_items) < 2:
            raise HTTPException(status_code=400, detail="At least 2 Arrange items are required")
        cleaned_items.sort(key=lambda x: x["label"])
        new["items"] = cleaned_items
        q_imgs = [it["image"] for it in cleaned_items if it.get("image")]
        if q_imgs and not (q.question_images or []):
            q.question_images = q_imgs

    items_list = new.get("items") or []
    if not items_list:
        raise HTTPException(status_code=400, detail="Not an Arrange the Order question")

    labels = sorted(int(i["label"]) for i in items_list)
    order = list(body.correct_order or [])
    ex = new.setdefault("extraction", {})
    names = {int(i["label"]): i.get("text") or str(i["label"]) for i in items_list}
    shown = [names[l] for l in labels]

    if not order:
        new["correct_order"], new["order_source"] = [], "none"
        ex.update({"needs_review": True, "reviewed": False, "route": "review"})
        reasons = [r for r in (ex.get("reasons") or []) if "label/name groups" not in r.lower() and "order" not in r.lower()]
        ex["reasons"] = reasons + ["correct order not recorded (enter it by hand)"]
        from backend.app.services.ingestion.canonical_gate import set_format_review
        set_format_review(q, True, reason="correct order not recorded", actor="human")
        q.answer = "Correct order not recorded"
    else:
        if sorted(order) != labels:
            raise HTTPException(status_code=400, detail=f"correct_order must list each label exactly once: {labels}")
        new["correct_order"], new["order_source"] = order, "human"
        ex.update({
            "needs_review": False,
            "reviewed": True,
            "route": "accept",
            "confidence": max(float(ex.get("confidence") or 0), 0.95),
        })
        from backend.app.services.ingestion.canonical_gate import set_format_review
        set_format_review(q, False, reason="order entered by hand", actor="human")
        reasons = [
            r for r in (ex.get("reasons") or [])
            if "order" not in r.lower() and "label/name groups" not in r.lower()
        ]
        ex["reasons"] = reasons + ["order entered by hand"]
        ordered = [names[l] for l in order]
        q.answer = " \u2192 ".join(ordered)

    q.question_text = (str(new.get("prompt") or "") + " " + ", ".join(shown)).strip()
    q.format_payload = new
    from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm
    canonicalize_question_orm(q, preserve_human_release=bool(order))
    db.commit()
    db.refresh(q)
    _invalidate_caches()
    return _enrich_one(db, to_question_response(q, doc, slide))


@router.post("/{question_id}/accept-format-review", response_model=QuestionResponse)
def accept_format_review(question_id: str, db: Session = Depends(get_db)):
    """A person has checked the format reading of a flagged question: it leaves the review queue."""
    item = db.query(Question, Document, Slide).\
        outerjoin(Document, Question.document_id == Document.id).\
        outerjoin(Slide, Question.slide_id == Slide.id).\
        filter(Question.id == question_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Question not found")
    q, doc, slide = item
    if not (q.question_text or "").strip() or not (q.answer or "").strip():
        raise HTTPException(status_code=400, detail="Cannot accept a question with empty text or answer")
    if _confirm_format_reading(q):
        from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm
        canonicalize_question_orm(q, preserve_human_release=True)
        db.commit()
        db.refresh(q)
        _invalidate_caches()
    return _enrich_one(db, to_question_response(q, doc, slide))


@router.post("/{question_id}/tags", response_model=QuestionResponse)
def add_question_tag(
    question_id: str,
    tag: str = Query(..., description="Tag name to append"),
    db: Session = Depends(get_db)
):
    """
    Directly append a new tag to a question.
    """
    item = db.query(Question, Document, Slide).\
        outerjoin(Document, Question.document_id == Document.id).\
        outerjoin(Slide, Question.slide_id == Slide.id).\
        filter(Question.id == question_id).first()

    if not item:
        raise HTTPException(status_code=404, detail="Question not found")

    q, doc, slide = item
    current_tags = list(q.tags or [])
    clean_tag = tag.strip().lstrip("#").strip()
    if clean_tag and not any(clean_tag.lower() == t.lower() for t in current_tags):
        current_tags.append(clean_tag)
        q.tags = current_tags
        db.commit()
        db.refresh(q)
        _invalidate_caches()

    return _enrich_one(db, to_question_response(q, doc, slide))

@router.delete("/{question_id}/tags/{tag_name}", response_model=QuestionResponse)
def delete_question_tag(
    question_id: str,
    tag_name: str,
    db: Session = Depends(get_db)
):
    """
    Delete a specific tag from a question.
    """
    item = db.query(Question, Document, Slide).\
        outerjoin(Document, Question.document_id == Document.id).\
        outerjoin(Slide, Question.slide_id == Slide.id).\
        filter(Question.id == question_id).first()

    if not item:
        raise HTTPException(status_code=404, detail="Question not found")

    q, doc, slide = item
    current_tags = list(q.tags or [])
    clean_target = tag_name.strip().lstrip("#").strip().lower()
    updated_tags = [t for t in current_tags if t.strip().lstrip("#").strip().lower() != clean_target]
    q.tags = updated_tags
    db.commit()
    db.refresh(q)
    _invalidate_caches()
    return _enrich_one(db, to_question_response(q, doc, slide))



@router.delete("", response_model=dict)
def delete_all_questions_endpoint(
    document_id: Optional[str] = None,
    all: bool = False,
    db: Session = Depends(get_db)
):
    """
    Remove questions from the question bank.
    If document_id is specified, removes all questions from that deck.
    Purging the whole bank requires an explicit all=true: a bare DELETE with no parameters is refused.
    """
    from backend.app.models.qshala_tag import QshalaTag, QshalaTagChange, QshalaQuestionMetadata
    from backend.app.models.question_meta import QuestionTopicPath, QuestionEditHistory, QuestionRepeat

    if not document_id and not all:
        raise HTTPException(
            status_code=400,
            detail="Refusing to delete the whole question bank: pass document_id=<deck> to remove one deck, "
                   "or all=true to purge everything.",
        )

    q_query = db.query(Question)
    if document_id:
        q_query = q_query.filter(Question.document_id == document_id)
    
    question_ids = [q.id for q in q_query.all()]
    if not question_ids:
        return {"status": "ok", "deleted_count": 0, "message": "No matching questions found"}

    # Keep a recoverable copy first (same transaction: if the delete fails, the copy is rolled back with it).
    from backend.app.services import trash as _trash
    trash_id = _trash.snapshot(db, "deck" if document_id else "all_questions",
                               f"questions of deck {document_id}" if document_id else "entire question bank", document_id)

    # Cascade deletions
    db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id.in_(question_ids)).delete(synchronize_session=False)
    db.query(QuestionTopicPath).filter(QuestionTopicPath.question_id.in_(question_ids)).delete(synchronize_session=False)
    db.query(QuestionEditHistory).filter(QuestionEditHistory.question_id.in_(question_ids)).delete(synchronize_session=False)
    db.query(QshalaTag).filter(QshalaTag.question_id.in_(question_ids)).delete(synchronize_session=False)
    db.query(QshalaTagChange).filter(QshalaTagChange.question_id.in_(question_ids)).delete(synchronize_session=False)
    db.query(QuestionRepeat).filter(QuestionRepeat.question_id.in_(question_ids)).delete(synchronize_session=False)
    
    affected_docs = {
        r[0] for r in db.query(Question.document_id).filter(Question.id.in_(question_ids)).distinct().all() if r[0]
    }
    deleted_n = db.query(Question).filter(Question.id.in_(question_ids)).delete(synchronize_session=False)
    db.flush()
    from backend.app.services.ingestion.canonical_gate import sync_document_question_count
    for d_id in affected_docs:
        sync_document_question_count(db, d_id)
    db.commit()
    _invalidate_caches()
    try:
        _trash.purge_expired(db)
        db.commit()
    except Exception:
        db.rollback()

    return {
        "status": "ok",
        "deleted_count": deleted_n,
        "trash_id": trash_id,
        "message": f"Successfully removed {deleted_n} questions from the question bank. "
                   f"Undo within {_trash.retention_days()} days with POST /trash/{trash_id}/restore"
    }


@router.delete("/{question_id}", response_model=dict)
def delete_question_endpoint(
    question_id: str,
    db: Session = Depends(get_db)
):
    """Delete a single question from the question bank (recoverable via Trash snapshot)."""
    from backend.app.models.qshala_tag import QshalaTag, QshalaTagChange, QshalaQuestionMetadata
    from backend.app.models.question_meta import QuestionTopicPath, QuestionEditHistory, QuestionRepeat
    from backend.app.services import trash as _trash

    q = db.query(Question).filter(Question.id == question_id).first()
    if not q:
        raise HTTPException(status_code=404, detail="Question not found")

    urls_to_check = _picture_urls(q)
    trash_id = _trash.snapshot_questions(db, f"question {question_id[:8]}", [question_id])
    db.query(Question).filter(Question.duplicate_of_id == question_id).update(
        {Question.duplicate_of_id: q.duplicate_of_id}, synchronize_session=False
    )

    db.query(QshalaQuestionMetadata).filter(QshalaQuestionMetadata.question_id == question_id).delete(synchronize_session=False)
    db.query(QuestionTopicPath).filter(QuestionTopicPath.question_id == question_id).delete(synchronize_session=False)
    db.query(QuestionEditHistory).filter(QuestionEditHistory.question_id == question_id).delete(synchronize_session=False)
    db.query(QshalaTag).filter(QshalaTag.question_id == question_id).delete(synchronize_session=False)
    db.query(QshalaTagChange).filter(QshalaTagChange.question_id == question_id).delete(synchronize_session=False)
    db.query(QuestionRepeat).filter(QuestionRepeat.question_id == question_id).delete(synchronize_session=False)

    doc_id = q.document_id
    db.delete(q)
    db.flush()
    from backend.app.services.ingestion.canonical_gate import sync_document_question_count
    sync_document_question_count(db, doc_id)
    db.commit()
    _invalidate_caches()
    if urls_to_check:
        try:
            media_cleanup.delete_unreferenced(db, urls_to_check)
        except Exception:
            pass

    return {"status": "ok", "trash_id": trash_id, "message": f"Question {question_id} deleted successfully"}
