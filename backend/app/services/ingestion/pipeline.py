import os
import time
import asyncio
import logging
from typing import Dict, Any, Optional
from sqlalchemy.orm import Session
from backend.app.models.document import Document, Slide
from backend.app.models.question import Question, generate_uuid
from backend.app.models.qshala_tag import QshalaTag
from backend.app.database import short_session
from backend.app.config import settings
from backend.app.services.ingestion.pptx_parser import PPTXParser
from backend.app.services.ingestion.pdf_parser import PDFParser
from backend.app.services.ingestion.cancellation import (
    IngestionCancelled,
    doc_cancel_requested,
    raise_if_cancelled,
    clear_doc_cancel,
    purge_document,
)
from backend.app.services.ingestion.slide_classifier import SlideClassifier
from backend.app.services.ingestion.question_extractor import QuestionExtractor
from backend.app.services.ingestion.deck_metadata import annotate_questions
from backend.app.models.question_meta import QuestionEditHistory
from backend.app.services.ingestion import progress
from backend.app.services.ingestion.vision_resize import shrink_for_vision
from backend.app.services.tagging.qshala_tagger import safe_error
from backend.app.services.question_meta_service import (
    upsert_deck_metadata, deck_row_to_info, add_new_question_metadata, apply_latest_tags_to_meta,
)
from backend.app.services.tagging import topic_paths
from backend.app.services.tagging.qshala_rules import classify_taxonomy, answer_led_fallback_tag, is_format_or_round_label
from backend.app.services.tagging.auto_tagger import AutoTagger  # Kept for backward compatibility
from backend.app.services.tagging.qshala_tagger import QshalaTagger
from backend.app.services.tagging.difficulty_engine import DifficultyEngine

# Feature toggle: set to False to revert to legacy AutoTagger writing topic tags on upload
USE_QSHALA_TAGGER: bool = True
VISION_CONCURRENCY: int = int(os.getenv("VISION_CONCURRENCY", "12"))   # bounded parallel image-description calls (images are shrunk to <=1600px first, so 12 in flight fits the 2048 MB Cloud Run budget; set 6 on a 512 MB-1 GB host)
# Safety caps on image-description text. A description is normally ~60-80 words; these only ever bite on a
# runaway answer (one stored description was 69,000 characters). The tagger reads just the first 400-600
# characters, and the embedding input uses at most EMBED_VISUAL_CLUES_CHARS of it.
MAX_DESC_CHARS: int = int(os.getenv("MAX_DESC_CHARS", "1200"))             # per image
MAX_CLUES_CHARS: int = int(os.getenv("MAX_CLUES_CHARS", "2400"))           # per question, all images together
EMBED_VISUAL_CLUES_CHARS: int = int(os.getenv("EMBED_VISUAL_CLUES_CHARS", "500"))
TAG_CONCURRENCY: int = int(os.getenv("TAG_CONCURRENCY", "16"))   # parallel Gemini tagging calls per deck
# Questions that are exact repeats (same canonical question+answer hash) of a question already in the vault, or of
# an earlier question in this deck, are dropped by the deduplicator anyway. With this on (default) they skip the
# vision/enrichment/embedding stages instead of paying for results nobody reads. Set 0 to restore the old order.
# The parser writes every extracted picture to disk (SLIDES_DIR/<doc>/media/) before uploading it to R2, so the
# vision stage can read that local file instead of downloading the same bytes back over HTTP. Set 0 to always fetch.
VISION_PREFER_LOCAL: bool = os.getenv("VISION_PREFER_LOCAL", "1").strip().lower() not in ("0", "false", "no", "off")


def _env_tristate(name: str) -> Optional[bool]:
    v = os.getenv(name, "auto").strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    return None


def running_in_job_worker() -> bool:
    """True inside a Cloud Run Job container (Cloud Run sets CLOUD_RUN_JOB there). Its disk is RAM, so disk is memory."""
    return bool(os.environ.get("CLOUD_RUN_JOB"))


def keep_local_media(r2_configured: bool) -> bool:
    """Whether the parser keeps its extracted pictures on local disk (SLIDES_DIR/<doc>/media/) as well as uploading
    them. KEEP_LOCAL_MEDIA=1/0 forces it. auto (default): keep, except in a Job worker that has R2, where a second
    copy of every picture would sit in RAM; the parser then stages one file at a time and vision downloads from R2."""
    forced = _env_tristate("KEEP_LOCAL_MEDIA")
    if forced is not None:
        return forced
    return not (running_in_job_worker() and r2_configured)


def _with_script_codes(ingest_codes, extractor_codes):
    """Anomaly codes for a new row: the ingest guard's codes plus any repair/hold code the extractor set itself
    (SUSPECT_PAIRING on a refused written round), which the guard does not detect and would otherwise drop."""
    from backend.app.services.ingestion.anomaly_rules import SCRIPT_HOLD_CODES
    codes = list(ingest_codes or [])
    for c in extractor_codes or []:
        if c in SCRIPT_HOLD_CODES and c not in codes:
            codes.append(c)
    return codes or ingest_codes


def delete_raw_deck_after_parse() -> bool:
    """Whether the local copy of the uploaded deck is deleted once parsing is done (the copy in R2 stays, so a retried
    task downloads it again). DELETE_RAW_DECK_AFTER_PARSE=1/0 forces it; auto (default): only in a Job worker."""
    forced = _env_tristate("DELETE_RAW_DECK_AFTER_PARSE")
    return running_in_job_worker() if forced is None else forced
# What to do when an uploaded deck file is byte-identical (SHA-256) to a deck already ingested to completion.
#   process (default): ingest it as usual (its questions become "Repeated" entries on the originals).
#   skip: mark it completed straight away with no questions and no AI/R2 work. NOTE: skipping means those
#         repeat records are NOT written for the re-upload.
IDENTICAL_REUPLOAD_ACTION: str = os.getenv("IDENTICAL_REUPLOAD_ACTION", "process").strip().lower()
DEDUP_BEFORE_AI: bool = os.getenv("DEDUP_BEFORE_AI", "1").strip().lower() not in ("0", "false", "no", "off")
from backend.app.services.deduplication.deduplicator import Deduplicator
from backend.app.services.ai.factory import get_embedding_provider, get_llm_provider

logger = logging.getLogger(__name__)

# Global tracker for real-time progress polling.
# Entries are evicted after _REGISTRY_TTL_S seconds (completed/failed) or _REGISTRY_MAX entries.
INGESTION_STATUS_REGISTRY: Dict[str, Dict[str, Any]] = {}
_REGISTRY_TTL_S: float = float(os.getenv("INGESTION_REGISTRY_TTL_S", "3600"))
_REGISTRY_MAX: int = 200


def _evict_stale_registry() -> None:
    """Remove completed/failed entries older than _REGISTRY_TTL_S, and cap at _REGISTRY_MAX."""
    if len(INGESTION_STATUS_REGISTRY) <= _REGISTRY_MAX // 2:
        return
    now = time.time()
    to_remove = []
    for doc_id, entry in INGESTION_STATUS_REGISTRY.items():
        status = entry.get("status", "")
        ts = entry.get("_ts", 0)
        if status in ("COMPLETED", "FAILED", "CANCELLED") and (now - ts) > _REGISTRY_TTL_S:
            to_remove.append(doc_id)
    for doc_id in to_remove:
        INGESTION_STATUS_REGISTRY.pop(doc_id, None)
    if len(INGESTION_STATUS_REGISTRY) > _REGISTRY_MAX:
        sorted_entries = sorted(INGESTION_STATUS_REGISTRY.items(), key=lambda x: x[1].get("_ts", 0))
        for doc_id, _ in sorted_entries[:len(INGESTION_STATUS_REGISTRY) - _REGISTRY_MAX]:
            INGESTION_STATUS_REGISTRY.pop(doc_id, None)


def _ensure_clean(db: Session, where: str) -> None:
    """Enforce the ingestion invariant: no DB transaction may stay open across a slow AI/network
    stage. If one is open at a phase boundary, commit it (ending the idle window Neon would kill)
    and log where — so a regression is visible instead of silently reintroducing the
    IdleInTransactionSessionTimeout crash.
    """
    try:
        if db.in_transaction():
            logger.info("ingestion: committing open transaction before %s", where)
            db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass


def embedding_model_label(provider) -> Optional[str]:
    """Short name stored in questions.embedding_model for vectors this provider produced, or None when the provider
    may have substituted local vectors (so the label would not be trustworthy)."""
    if getattr(provider, "may_substitute_local", False):
        return None
    model = getattr(provider, "model", None)
    return str(model or type(provider).__name__)[:64]


def sha256_file(path: str, chunk: int = 1 << 20) -> str:
    """Streaming SHA-256 of a file (1 MB at a time, so a 700 MB deck never sits in memory)."""
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def find_identical_deck(db: Session, file_hash: str, exclude_id: str) -> Optional[Document]:
    """A different deck that finished ingesting from byte-identical file content, if any."""
    return (db.query(Document)
            .filter(Document.file_sha256 == file_hash, Document.id != exclude_id,
                    Document.processing_status == "COMPLETED")
            .order_by(Document.created_at.asc()).first())


def local_media_for_url(url: str, document_id: str) -> Optional["Path"]:
    """The on-disk copy of a media URL this deck's own parser stored, or None.

    Only URLs of the form <base>/slides/<document_id>/media/<file> map to SLIDES_DIR/<document_id>/media/<file>,
    and <file> must be a single plain name (no separators, no '..'), so a crafted URL can never point elsewhere."""
    from pathlib import Path
    marker = f"/slides/{document_id}/media/"
    pos = url.find(marker)
    if pos < 0:
        return None
    name = url[pos + len(marker):].split("?", 1)[0].split("#", 1)[0]
    if not name or name != Path(name).name or name in (".", "..") or "\\" in name or "/" in name:
        return None
    candidate = settings.SLIDES_DIR / document_id / "media" / name
    return candidate if candidate.is_file() else None


# A retried run (Cloud Run task retry, reaper requeue) starts on a document that may already hold the slides and
# questions its failed predecessor committed; without clearing them the retry would add a second copy of everything.
RESET_PARTIAL_ON_RETRY: bool = os.getenv("RESET_PARTIAL_ON_RETRY", "1").strip().lower() not in ("0", "false", "no", "off")


def clear_partial_ingestion(db: Session, doc: Document) -> int:
    """Delete the slides and questions left on `doc` by an earlier, unfinished attempt. Returns how many questions went.
    A COMPLETED document is never touched. Commits."""
    if doc.processing_status == "COMPLETED":
        return 0
    from backend.app.services.question_meta_service import remove_repeats_for_document
    n_q = db.query(Question).filter(Question.document_id == doc.id).count()
    n_s = db.query(Slide).filter(Slide.document_id == doc.id).count()
    if not n_q and not n_s:
        return 0
    remove_repeats_for_document(db, doc.id)          # other questions stop listing this deck as a repeat
    for q in list(doc.questions):
        db.delete(q)
    for s in list(doc.slides):
        db.delete(s)
    doc.question_count = 0
    doc.slide_count = 0
    db.commit()
    return n_q


def exact_duplicate_indices(db: Session, questions: list) -> set:
    """Indices of questions the deduplicator's tier-1 check would drop as exact repeats: the content hash
    already exists in the vault, or the same hash appeared earlier in this batch. Uses the same hash and the
    same rule (Deduplicator.tier1_exact_indices) as Deduplicator.deduplicate_batch. deduplicate_batch still does its
    own vault lookup afterwards on purpose: other decks can land while this one is in its AI stages."""
    from backend.app.services.ingestion.question_normalizer import normalize_question_dict
    hashes = []
    for q in questions:
        q["question_format"] = (q.get("_meta") or {}).get("question_format") or q.get("question_format") or q.get("question_type") or "QA"
        normalize_question_dict(q)
        hashes.append(Deduplicator.compute_hash(
            q.get("question_text") or "",
            q.get("answer") or "",
            media_refs=q.get("question_images") or [],
            question_format=q.get("question_format") or q.get("question_type"),
        ))
    unique = list(dict.fromkeys(hashes))
    in_vault: set = set()
    for i in range(0, len(unique), 500):
        rows = db.query(Question.content_hash).filter(Question.content_hash.in_(unique[i:i + 500])).all()
        in_vault.update(r[0] for r in rows)
    return Deduplicator.tier1_exact_indices(hashes, in_vault)


def _weakly_tagged(db: Session, questions: list) -> list:
    """The questions whose topic the main list would not trust (review_queue.well_tagged_ids)."""
    from backend.app.services.review_queue import well_tagged_ids
    db.flush()
    ids = [q.id for q in questions]
    good: set = set()
    for i in range(0, len(ids), 500):
        good.update(r[0] for r in db.query(Question.id).filter(
            Question.id.in_(ids[i:i + 500]), Question.id.in_(well_tagged_ids())).all())
    return [q for q in questions if q.id not in good and (q.question_text or "").strip() and (q.answer or "").strip()]


def embedding_text(q: Dict[str, Any]) -> str:
    """The text a question's vector is made from. Shared with scripts/backfill_embeddings.py so a backfilled vector
    is built exactly like one made at upload."""
    return (f"{q.get('primary_topic') or ''} {' '.join(q.get('topics') or [])} {q['question_text']} {q['answer']} "
            f"{(q.get('visual_clues') or '')[:EMBED_VISUAL_CLUES_CHARS]} {q.get('explanation') or ''}").strip()


def _stage_log(document_id: str, stage: str, t0: float) -> float:
    """Log wall-clock + process memory for a finished stage, warn once (soft, non-blocking) if
    memory is getting close to the container's limit, and return a new start time."""
    rss = None
    try:
        from backend.app.services.ingestion import progress as _p
        mem = _p.memory_mb() or {}
        rss = mem.get("memory_mb")
        _p.maybe_warn_memory(INGESTION_STATUS_REGISTRY.get(document_id), mem)
    except Exception:
        pass
    dt = time.perf_counter() - t0
    logger.info("stage[%s] %-22s %6.1fs  mem=%s MB", document_id[:8], stage, dt, rss)
    return time.perf_counter()


_LAYOUT_SHAPE_KEYS = ("id", "type", "name", "text", "x", "y", "w", "h", "media_md5", "media_url", "overlay_class",
                      "path_ids", "groups")


def build_layout_json(s: Dict[str, Any], slide_type: Optional[str]) -> Dict[str, Any]:
    """The per-slide shape and animation record stored on Slide.layout_json (every ingest path uses this)."""
    return {
        "slide_role": slide_type,
        "hidden": bool(s.get("hidden")),
        "has_timer": bool(s.get("has_timer")),
        "timer_seconds": s.get("timer_seconds"),
        "shapes": [{k: sh.get(k) for k in _LAYOUT_SHAPE_KEYS if k in sh} for sh in (s.get("shapes") or [])
                   if isinstance(sh, dict)],
        "animations": s.get("animations") or [],
        "interactive_animations": s.get("interactive_animations") or [],
    }


class IngestionPipeline:
    def __init__(self, db: Optional[Session] = None):
        self._external_db = db
        self.classifier = SlideClassifier()
        self.extractor = QuestionExtractor()
        self.auto_tagger = AutoTagger()
        self.qshala_tagger = QshalaTagger()
        self.difficulty_engine = DifficultyEngine()
        self.deduplicator = Deduplicator()
        self.embedding_provider = get_embedding_provider()
        self.llm_provider = get_llm_provider()

    async def run(self, document_id: str):
        _evict_stale_registry()
        INGESTION_STATUS_REGISTRY[document_id] = {
            "document_id": document_id,
            "status": "PROCESSING",
            "progress_percentage": 5,
            "current_step": "1. Extracting content from presentation",
            "slides_processed": 0,
            "questions_extracted": 0,
            "error": None,
            "detail": "Upload received. Starting to process the deck.",
            "events": [],
            "_ts": time.time(),
        }
        progress.event(INGESTION_STATUS_REGISTRY[document_id], "Upload received, starting to process the deck")

        own_session = False
        db = self._external_db
        if db is None:
            from backend.app.database import SessionLocal
            db = SessionLocal()
            own_session = True

        from backend.app.services.costs.ledger import cost_scope
        _cscope = cost_scope(document_id=document_id)
        _cscope.__enter__()
        try:
            t0 = time.perf_counter()
            doc = db.query(Document).filter(Document.id == document_id).first()
            if not doc:
                INGESTION_STATUS_REGISTRY[document_id]["status"] = "FAILED"
                INGESTION_STATUS_REGISTRY[document_id]["error"] = "Document not found"
                return

            if RESET_PARTIAL_ON_RETRY:
                try:
                    _cleared = clear_partial_ingestion(db, doc)
                    if _cleared:
                        progress.event(INGESTION_STATUS_REGISTRY[document_id],
                                       f"Cleared {_cleared} questions left by an earlier unfinished attempt")
                except Exception as _clr_err:
                    db.rollback()
                    logger.warning("could not clear a previous attempt's rows: %s", safe_error(_clr_err))
                    doc = db.query(Document).filter(Document.id == document_id).first()

            doc.processing_status = "PROCESSING"
            db.commit()

            file_ext = os.path.splitext(doc.filename)[1].lower()

            # Fingerprint the file so an identical re-upload can be recognised. Never blocks ingestion.
            try:
                if doc.storage_path and os.path.exists(doc.storage_path):
                    file_hash = await asyncio.to_thread(sha256_file, doc.storage_path)
                    twin = find_identical_deck(db, file_hash, doc.id)
                    doc.file_sha256 = file_hash
                    db.commit()
                    if twin is not None:
                        progress.event(INGESTION_STATUS_REGISTRY[document_id],
                                       f"This file is byte-identical to '{twin.title}', which is already ingested")
                        if IDENTICAL_REUPLOAD_ACTION == "skip":
                            doc.question_count = 0
                            doc.slide_count = 0
                            doc.processing_status = "COMPLETED"
                            doc.processing_error = None
                            db.commit()
                            INGESTION_STATUS_REGISTRY[document_id].update({
                                "progress_percentage": 100, "status": "COMPLETED",
                                "current_step": f"Skipped: identical to '{twin.title}', already ingested",
                                "duplicates_filtered": 0,
                            })
                            try:
                                from backend.app.routers.stats import invalidate_stats_cache
                                invalidate_stats_cache()
                            except Exception:
                                pass
                            return
            except Exception as hash_err:
                logger.warning("deck fingerprint check failed (continuing normally): %s", safe_error(hash_err))
                try:
                    db.rollback()
                except Exception:
                    pass

            def _finalize_held_document(held_deck, slide_cnt: int, stage_label: str) -> None:
                if delete_raw_deck_after_parse() and doc.storage_path:
                    try:
                        os.remove(doc.storage_path)
                    except OSError:
                        pass
                doc.slide_count = slide_cnt
                doc.question_count = 0
                doc.processing_status = "HELD"
                doc.processing_error = f"Held [{held_deck.reason_code}]: {held_deck.reason_text}"
                db.commit()
                INGESTION_STATUS_REGISTRY[document_id].update({
                    "progress_percentage": 100,
                    "status": "HELD",
                    "current_step": f"{stage_label}: held ({held_deck.reason_code})",
                    "slides_processed": slide_cnt,
                    "questions_extracted": 0,
                    "detail": held_deck.reason_text,
                    "error": doc.processing_error,
                    "_ts": time.time(),
                })
                progress.event(
                    INGESTION_STATUS_REGISTRY[document_id],
                    f"Quarantined deck [{held_deck.reason_code}]: {held_deck.reason_text} — open Needs Review → Decks to inspect or discard.",
                )

            # Stage 0: Pre-Parser Preflight (₹0 AI cost, runs before media extraction & Slide DB commit)
            from backend.app.services.ingestion.deck_gate import redact_secret_slides, run_deck_gate
            from backend.app.services.ingestion.pre_parser import run_pre_parser

            INGESTION_STATUS_REGISTRY[document_id].update({
                "progress_percentage": 12,
                "current_step": "1. Pre-parser check: validating deck structure & safety",
            })
            progress.event(
                INGESTION_STATUS_REGISTRY[document_id],
                "Pre-parser: scanning container readability, quiz structure & credentials",
            )

            _gate_mode = (getattr(settings, "DECK_GATE_MODE", "hold") or "hold").strip().lower()
            raw_slides = None
            parser = None

            if file_ext in [".pptx", ".ppt"]:
                pre_res = await asyncio.to_thread(
                    run_pre_parser,
                    file_path=doc.storage_path,
                    file_ext=file_ext,
                    filename=doc.filename or "",
                )
            elif file_ext == ".pdf":
                parser = PDFParser(doc.storage_path, doc.id)
                raw_slides = await asyncio.to_thread(parser.parse)
                pre_res = run_pre_parser(
                    file_path=doc.storage_path,
                    file_ext=file_ext,
                    filename=doc.filename or "",
                    pdf_slides=raw_slides,
                )
            else:
                raise ValueError(f"Unsupported file format: {file_ext}")

            if not pre_res.passed:
                progress.event(
                    INGESTION_STATUS_REGISTRY[document_id],
                    f"Pre-parser flagged [{pre_res.reason_code}]: {pre_res.reason_text}",
                )
                held_pre = run_deck_gate(
                    db,
                    doc=doc,
                    slides=pre_res.slides,
                    extracted_questions=[],
                    evaluation=pre_res.to_gate_evaluation(),
                    source_path=doc.storage_path,
                    source_sha256=doc.file_sha256,
                )
                if held_pre is not None:
                    _finalize_held_document(held_pre, pre_res.slide_count, "Pre-parser")
                    return
                if pre_res.reason_code == "PREFLIGHT_NON_QUIZ_PDF":
                    logger.warning("[PREFLIGHT] Rejected non-quiz PDF doc=%s (%s): %s", doc.id, doc.filename, pre_res.reason_text)
                    raise ValueError(pre_res.reason_text)
                if pre_res.reason_code == "CORRUPT_OR_EMPTY" and pre_res.slide_count == 0:
                    raise ValueError(pre_res.reason_text)
            else:
                progress.event(
                    INGESTION_STATUS_REGISTRY[document_id],
                    f"Pre-parser passed ({pre_res.slide_count} slides checked cleanly)",
                )

            # Step 1 & 2: Extracting and Processing Slides
            INGESTION_STATUS_REGISTRY[document_id].update({
                "progress_percentage": 20,
                "current_step": "2. Processing slides and extracting visual assets"
            })

            if file_ext in [".pptx", ".ppt"]:
                try:
                    from backend.app.services.storage.r2_storage import get_media_storage
                    _r2_on = get_media_storage() is not None
                except Exception:
                    _r2_on = False
                parser = PPTXParser(doc.storage_path, doc.id, write_to_disk=keep_local_media(_r2_on))
                parser.should_cancel = lambda: doc_cancel_requested(document_id)
                parser.on_progress = lambda detail, pct=None: progress.update(
                    INGESTION_STATUS_REGISTRY[document_id], detail=detail, pct=pct)
                try:
                    _mb = os.path.getsize(doc.storage_path) / 1048576.0
                    progress.event(INGESTION_STATUS_REGISTRY[document_id], f"Opening the deck ({_mb:.0f} MB). Large decks take a while to load.")
                except Exception:
                    pass
                # Parse in a worker thread: it is blocking, and on a big deck it would otherwise
                # freeze the event loop so a Cancel request couldn't even be received.
                raw_slides = await asyncio.to_thread(parser.parse)

            if delete_raw_deck_after_parse() and doc.storage_path:
                # Everything the later stages need is now in raw_slides, the database and R2. Free the deck's disk
                # (RAM, on Cloud Run) before the memory-hungry vision stage; a retried task downloads it again.
                try:
                    os.remove(doc.storage_path)
                    progress.event(INGESTION_STATUS_REGISTRY[document_id], "Freed the temporary copy of the deck")
                except FileNotFoundError:
                    pass
                except OSError as _rm_err:
                    logger.warning("could not delete the local deck copy: %s", type(_rm_err).__name__)

            raise_if_cancelled(document_id)
            progress.event(INGESTION_STATUS_REGISTRY[document_id], f"Read {len(raw_slides)} slides and saved their pictures")

            # Login details never go further than this point, in any gate mode (shadow and off carry on with the deck).
            _redacted = redact_secret_slides(raw_slides, pre_res.secret_slides)
            if _redacted:
                progress.event(INGESTION_STATUS_REGISTRY[document_id],
                               f"Removed the content of {len(_redacted)} slide(s) with login details: "
                               f"{', '.join(str(n) for n in _redacted[:10])}")

            # Classify each slide using 2-pass contextual deck classifier
            classified_slides = []
            slide_models = []
            deck_types = self.classifier.classify_deck(raw_slides)

            for s, slide_type in zip(raw_slides, deck_types):
                slide_id = generate_uuid()
                s["slide_type"] = slide_type
                s["id"] = slide_id
                classified_slides.append(s)

                layout_json = build_layout_json(s, slide_type)
                slide_obj = Slide(
                    id=slide_id,
                    document_id=doc.id,
                    slide_number=s["slide_number"],
                    slide_type=slide_type,
                    title=s["title"],
                    extracted_text=s["extracted_text"],
                    speaker_notes=s["speaker_notes"],
                    image_paths=s["image_paths"],
                    has_images=s["has_images"],
                    metadata_json=s["metadata_json"],
                    layout_json=layout_json,
                )
                slide_models.append(slide_obj)

            _kinds: Dict[str, int] = {}
            for _t in deck_types:
                _kinds[_t] = _kinds.get(_t, 0) + 1
            _other = len(deck_types) - _kinds.get("QUESTION", 0) - _kinds.get("ANSWER", 0)
            progress.event(INGESTION_STATUS_REGISTRY[document_id],
                           f"Sorted slides: {_kinds.get('QUESTION', 0)} question, {_kinds.get('ANSWER', 0)} answer, "
                           f"{_other} other (titles, rounds, scoreboards: not sent to the AI)")

            INGESTION_STATUS_REGISTRY[document_id].update({
                "progress_percentage": 45,
                "slides_processed": len(slide_models),
                "current_step": "3. Detecting questions and quiz patterns"
            })
            t0 = _stage_log(document_id, "A:parse+slides", t0)

            # Step 3, 4, 5: Question Extraction & Classification
            INGESTION_STATUS_REGISTRY[document_id].update({
                "progress_percentage": 60,
                "current_step": "4. Detecting answers, options, and difficulty levels"
            })

            raw_questions = self.extractor.extract_from_slides(
                classified_slides,
                doc_title=doc.title,
                doc_year=doc.year
            )

            from backend.app.services.ingestion.deck_check import hold_missing_media
            missing_media = hold_missing_media(raw_questions, getattr(parser, "failed_media", None) or [])
            deck_check = getattr(self.extractor, "deck_check", None)

            progress.event(INGESTION_STATUS_REGISTRY[document_id], f"Found {len(raw_questions)} questions")
            if deck_check and deck_check["whole_deck_held"]:
                progress.event(INGESTION_STATUS_REGISTRY[document_id],
                               "Most of this deck could not be read safely: every question goes to review")

            # Deck details from the file name, then the no-AI per-question fields
            # (question number, format, star, answer type, language).
            deck_row = upsert_deck_metadata(db, doc)
            annotate_questions(raw_questions, classified_slides, deck_row_to_info(deck_row))
            # Mid-confidence format readings (0.7-0.9) get one optional Gemini look (FORMAT_VISION_CHECK=1); the rest
            # are accepted (>= 0.9) or left flagged for review (< 0.7) without any AI call.
            try:
                from backend.app.services.ingestion.format_vision import vision_check_enabled, verify_band
                if vision_check_enabled():
                    _fv = await verify_band(raw_questions, self.llm_provider)
                    if _fv.get('checked') or _fv.get('skipped'):
                        progress.event(INGESTION_STATUS_REGISTRY[document_id], f"Format check: {_fv}")
            except Exception as _fv_err:
                logger.warning('format vision check skipped: %s', safe_error(_fv_err))
            # Keep a full, human-readable deck title (preserving school/round prefixes like "Kumarans Grade 4&5 Finals 2023-24")
            # whenever the title was auto-derived from the filename.
            from backend.app.services.ingestion.deck_metadata import clean_deck_display_title, is_truncated_deck_title
            auto_titles = ("", doc.filename, os.path.splitext(doc.filename)[0].replace("_", " ").title())
            if (doc.title or "") in auto_titles or is_truncated_deck_title(doc.title, doc.filename):
                doc.title = clean_deck_display_title(doc.filename, doc.title)
            # Values needed later, captured BEFORE the commit expires the ORM rows.
            deck_year = deck_row.deck_year or doc.year
            doc_title = doc.title

            held_deck = run_deck_gate(
                db,
                doc=doc,
                slides=classified_slides,
                extracted_questions=raw_questions,
                deck_check=deck_check,
                analysis=getattr(self.extractor, "_last_analysis", None),
                source_path=doc.storage_path,
                source_sha256=doc.file_sha256,
            )
            if held_deck is not None:
                _finalize_held_document(held_deck, len(slide_models), "Deck gate")
                return

            # Deck passed the gate (or is in shadow mode): persist slides now before AI stages.
            db.add_all(slide_models)
            doc.slide_count = len(slide_models)

            # CLOSE phase A/B DB work: the vision + embedding stages below touch no DB, so no
            # transaction is held while they run (minutes). This is the fix for the recurring
            # IdleInTransactionSessionTimeout — not the engine flag, which Neon's pooler may ignore.
            db.commit()
            _ensure_clean(db, "vision/embedding stage")

            # Step 5: Multi-Topic Auto-Tagging & Pedagogical Difficulty Scoring
            INGESTION_STATUS_REGISTRY[document_id].update({
                "progress_percentage": 75,
                "questions_extracted": len(raw_questions),
                "current_step": "5. Multimodal visual inspection & intelligent tagging"
            })

            # Describe question images in parallel (each is a separate vision call; they used to run one by one).
            # A picture reused across several questions (a round's title image, a repeated
            # logo or answer slide) is only described once: callers for the same path share
            # one in-flight future rather than each firing their own Gemini call.
            # Exact repeats are dropped by the deduplicator later (their provenance is still recorded there), so
            # they skip vision, enrichment and embedding. Everything kept sees exactly the same inputs as before.
            # Normalize question text, answer, options, and format BEFORE deduplication so content_hash
            # always matches what is persisted to the Question table.
            from backend.app.services.ingestion.question_normalizer import normalize_question_dict
            for _q in raw_questions:
                _q["question_format"] = (_q.get("_meta") or {}).get("question_format") or _q.get("question_format") or _q.get("question_type") or "QA"
                normalize_question_dict(_q)

            skip_idx: set = set()
            if DEDUP_BEFORE_AI and raw_questions:
                try:
                    skip_idx = exact_duplicate_indices(db, raw_questions)
                except Exception as pre_err:
                    logger.warning("pre-AI duplicate check failed, processing every question: %s", safe_error(pre_err))
                    try:
                        db.rollback()
                    except Exception:
                        pass
                    skip_idx = set()
                _ensure_clean(db, "vision/embedding stage")
                if skip_idx:
                    progress.event(INGESTION_STATUS_REGISTRY[document_id],
                                   f"{len(skip_idx)} repeated questions skip the AI stages (exact matches of questions already held)")
            work_questions = [q for i, q in enumerate(raw_questions) if i not in skip_idx]
            for _i, _q in enumerate(raw_questions):
                _q["_emb_idx"] = _i
            import httpx as _httpx
            _http = _httpx.AsyncClient(
                timeout=30.0, headers={"User-Agent": "Mozilla/5.0 (compatible; QShalaIngestion/1.0)"},
                limits=_httpx.Limits(max_connections=VISION_CONCURRENCY * 2, max_keepalive_connections=VISION_CONCURRENCY))
            _vision_cache: Dict[str, asyncio.Future] = {}
            _vision_cache_lock = asyncio.Lock()
            _vision_reused = {"n": 0}
            # Bounds the images being fetched/shrunk/described at once (each holds its bytes in memory).
            vision_sem = asyncio.Semaphore(VISION_CONCURRENCY)
            from backend.app.services.ai.gemini_provider import usage_snapshot
            _usage_before = usage_snapshot()

            async def _describe_one_image(rel_img_path: str) -> Optional[str]:
                async with _vision_cache_lock:
                    fut = _vision_cache.get(rel_img_path)
                    if fut is None:
                        fut = asyncio.get_event_loop().create_future()
                        _vision_cache[rel_img_path] = fut
                        owner = True
                    else:
                        _vision_reused["n"] += 1
                        owner = False
                if not owner:
                    # Wait for the owner OUTSIDE the lock, so one slow shared picture never blocks
                    # unrelated images from starting.
                    return await fut

                desc: Optional[str] = None
                _holding = False
                try:
                    await vision_sem.acquire()
                    _holding = True
                    disk_path = None
                    img_bytes = None
                    ext = None

                    if rel_img_path.startswith("http://") or rel_img_path.startswith("https://"):
                        # Media stored in Cloudflare R2 (or any other remote object store). The parser just
                        # wrote this very file to local disk before uploading it, so read that copy when it is
                        # there (same bytes, no download); otherwise fetch it over HTTP.
                        if VISION_PREFER_LOCAL:
                            local_copy = local_media_for_url(rel_img_path, document_id)
                            if local_copy is not None:
                                try:
                                    img_bytes = await asyncio.to_thread(local_copy.read_bytes)
                                    ext = local_copy.suffix.lower()
                                except Exception as local_err:
                                    img_bytes = None
                                    logger.warning(f"Failed to read local copy of {rel_img_path}: {local_err}")
                        if img_bytes is None:
                            try:
                                # Same fix as exporter.py's _download_url_to_file: a default client
                                # User-Agent can get a blanket 403 from CDN/edge bot-protection on R2's public
                                # pub-*.r2.dev URLs. One pooled client serves the whole deck.
                                resp = await _http.get(rel_img_path)
                                resp.raise_for_status()
                                img_bytes = resp.content
                                ext = os.path.splitext(rel_img_path)[1].lower()
                            except Exception as fetch_err:
                                logger.warning(f"Failed to fetch remote image {rel_img_path}: {fetch_err}")
                    elif rel_img_path.startswith("/static/slides/"):
                        sub = rel_img_path[len("/static/slides/"):]
                        cand = settings.SLIDES_DIR / sub
                        if cand.exists():
                            disk_path = cand
                    elif rel_img_path.startswith("/static/"):
                        cand = settings.STORAGE_DIR / rel_img_path.removeprefix("/static/")
                        if cand.exists():
                            disk_path = cand

                    if img_bytes is None and disk_path and disk_path.exists():
                        try:
                            with open(disk_path, "rb") as f:
                                img_bytes = f.read()
                            ext = disk_path.suffix.lower()
                        except Exception as read_err:
                            logger.warning(f"Failed to read local image {rel_img_path}: {read_err}")

                    if img_bytes:
                        try:
                            mime = "image/png" if ext == ".png" else ("image/jpeg" if ext in [".jpg", ".jpeg"] else "image/webp")
                            # Shrink in memory only -- not touching the stored file -- so a deck
                            # with many large pictures doesn't hold full-res bytes for every
                            # concurrent vision call at once.
                            vision_bytes, mime = await asyncio.to_thread(shrink_for_vision, img_bytes, mime)
                            raw_desc = await self.llm_provider.describe_image(vision_bytes, mime_type=mime)
                            if raw_desc and raw_desc.strip():
                                desc = raw_desc.strip()[:MAX_DESC_CHARS]
                        except Exception as vision_err:
                            logger.warning(f"Failed to describe image {rel_img_path}: {vision_err}")
                finally:
                    if _holding:
                        vision_sem.release()
                    if not fut.done():
                        fut.set_result(desc)
                return desc

            async def _describe_images(q):
                target_imgs = list(q.get("question_images") or [])
                # A question's pictures are described in parallel (the semaphore above bounds the total);
                # gather keeps them in their original order.
                descs = await asyncio.gather(*[_describe_one_image(p) for p in target_imgs])
                visual_clues_list = [d for d in descs if d]

                visual_clues_str = "\n".join(visual_clues_list)[:MAX_CLUES_CHARS] if visual_clues_list else None
                q["visual_clues"] = visual_clues_str
                return visual_clues_str

            _img_total = sum(1 for _q in work_questions if _q.get("question_images"))
            _img_done = {"n": 0}

            async def _describe_guarded(q):
                raise_if_cancelled(document_id)
                out = await _describe_images(q)
                if q.get("question_images") or q.get("image_refs"):
                    _img_done["n"] += 1
                    progress.update(INGESTION_STATUS_REGISTRY[document_id],
                                    detail=f"Describing question images with AI ({_img_done['n']}/{_img_total})")
                return out

            INGESTION_STATUS_REGISTRY[document_id]["current_step"] = "5. Reading question images"
            if _img_total:
                progress.event(INGESTION_STATUS_REGISTRY[document_id], f"Describing images for {_img_total} questions with AI")
            try:
                await asyncio.gather(*[_describe_guarded(q) for q in work_questions])
            finally:
                await _http.aclose()
            if _vision_reused["n"]:
                progress.event(INGESTION_STATUS_REGISTRY[document_id],
                               f"{_vision_reused['n']} repeated pictures reused their earlier description (skipped the AI call)")
            _vu = {k: usage_snapshot().get("vision", {}).get(k, 0) - _usage_before.get("vision", {}).get(k, 0)
                   for k in ("calls", "in", "out", "think", "cached")}
            if _vu["calls"]:
                try:
                    from backend.app.services.ai.usage_cost import save_usage
                    with short_session() as _udb:
                        save_usage(_udb, document_id, "vision", getattr(self.llm_provider, "model", None), _vu)
                        _udb.commit()
                except Exception as _ue:
                    logger.warning("vision usage row not saved: %s", type(_ue).__name__)
                logger.info("vision usage for %s: %s", document_id, _vu)
                progress.event(INGESTION_STATUS_REGISTRY[document_id],
                               f"Image AI usage: {_vu['calls']} calls, {_vu['in']:,} input / {_vu['out']:,} output / "
                               f"{_vu['think']:,} thinking tokens")

            enriched_questions = []
            for q in work_questions:
                raise_if_cancelled(document_id)
                visual_clues_str = q.get("visual_clues")

                # 1. Multi-topic and entity tagging (including visual clues)
                is_multimodal = bool(
                    q.get("image_refs") or
                    q.get("question_images") or
                    q.get("audio_refs") or
                    q.get("question_audio") or
                    q.get("video_refs") or
                    q.get("question_videos") or
                    q.get("media_items") or
                    q.get("audio_transcript") or
                    q.get("video_transcript") or
                    q.get("raw_media_refs")
                )

                if not USE_QSHALA_TAGGER:
                    tags_data = await self.auto_tagger.tag_question_with_ai(
                        question_text=q["question_text"],
                        answer_text=q["answer"],
                        explanation=q.get("explanation", ""),
                        doc_title=doc_title,
                        visual_clues=visual_clues_str or q.get("visual_clues", "") or "",
                        audio_transcript=q.get("audio_transcript", ""),
                        video_transcript=q.get("video_transcript", ""),
                        subtopic=q.get("subtopic")
                    )
                else:
                    # Legacy AutoTagger bypassed: QshalaTagger tags will be populated below
                    tags_data = {
                        "primary_topic": None,
                        "topics": [],
                        "subtopic": q.get("subtopic"),
                        "tags": [],
                        "question_hook": "DIRECT_TRIVIA",
                        "curiosity_score": 7,
                        "temporal_nature": "EVERGREEN"
                    }
                # 2. Difficulty & Grade evaluation (multimodal questions set to 'Unrated')
                diff_data = self.difficulty_engine.evaluate(
                    question_text=q["question_text"],
                    answer_text=q["answer"],
                    explanation=q.get("explanation", ""),
                    notes=q.get("speaker_notes", ""),
                    is_multimodal=is_multimodal
                )

                q.update({
                    "primary_topic": tags_data["primary_topic"],
                    "topics": tags_data["topics"],
                    "subtopic": q.get("subtopic") or tags_data.get("subtopic"),
                    "tags": tags_data["tags"],
                    "question_hook": tags_data["question_hook"],
                    "curiosity_score": tags_data["curiosity_score"],
                    "temporal_nature": tags_data["temporal_nature"],
                    "difficulty": diff_data["difficulty"],
                    "difficulty_score": diff_data["difficulty_score"],
                    "cognitive_level": diff_data["cognitive_level"],
                    "grade_min": diff_data["grade_min"],
                    "grade_max": diff_data["grade_max"],
                    "audience_suitability": diff_data["audience_suitability"],
                    "topic": tags_data["primary_topic"]
                })
                enriched_questions.append(q)

            raise_if_cancelled(document_id)

            # Step 6: Generate Semantic Embeddings
            INGESTION_STATUS_REGISTRY[document_id].update({
                "progress_percentage": 85,
                "current_step": "6. Generating semantic vector embeddings"
            })

            texts_to_embed = [embedding_text(q) for q in enriched_questions]

            embeddings = []
            if texts_to_embed:
                try:
                    embeddings = await self.embedding_provider.get_embeddings(texts_to_embed)
                except Exception as e:
                    # No vector is better than a fake one: zero vectors have an undefined cosine distance and
                    # never rank. The questions are stored without an embedding and can be re-embedded later.
                    logger.warning(f"Embedding generation error ({e}); storing these questions without an embedding")
                    embeddings = [None for _ in texts_to_embed]

            _missing_vec = sum(1 for e in embeddings if not e)
            if _missing_vec:
                # Questions without a vector are invisible to smart search until backend/scripts/backfill_embeddings.py
                # gives them one, so say so where the uploader can see it.
                logger.warning("ingestion %s: %d of %d questions got no embedding", document_id, _missing_vec,
                               len(texts_to_embed))
                progress.event(INGESTION_STATUS_REGISTRY[document_id],
                               f"Warning: {_missing_vec} of {len(texts_to_embed)} questions could not get a search "
                               f"vector and won't appear in smart search until the embedding backfill is run")

            # Re-align to the full question list: every question keeps its original position (_emb_idx), and the
            # skipped exact repeats get an empty vector (the deduplicator never reads it for an exact match).
            emb_by_idx = {q["_emb_idx"]: emb for q, emb in zip(enriched_questions, embeddings)}
            embeddings = [emb_by_idx.get(i, []) for i in range(len(raw_questions))]
            enriched_by_idx = {q["_emb_idx"]: q for q in enriched_questions}
            enriched_questions = [enriched_by_idx.get(i, raw_questions[i]) for i in range(len(raw_questions))]

            raise_if_cancelled(document_id)

            # Step 7: Deduplication Check (Tier 1 O(1) Hash + Tier 2 Semantic ANN)
            INGESTION_STATUS_REGISTRY[document_id].update({
                "progress_percentage": 92,
                "current_step": "7. Deduplicating questions against knowledge base"
            })

            t0 = _stage_log(document_id, "B:vision+embed+enrich", t0)

            # Phase C begins. The connection has been idle through the AI stages, so the first
            # query here must run on a fresh, pre-pinged connection. _ensure_clean guarantees no
            # stale transaction is open; the retry covers the case where the pooled connection was
            # dropped server-side during the idle window.
            _ensure_clean(db, "dedup")
            from sqlalchemy.exc import OperationalError, DBAPIError
            try:
                unique_candidates, duplicates, dedup_warnings = self.deduplicator.deduplicate_batch(
                    db=db, candidates=enriched_questions,
                    candidate_embeddings=embeddings, doc_id=doc.id)
            except (OperationalError, DBAPIError) as db_err:
                logger.warning("dedup hit a stale connection, retrying once: %s", safe_error(db_err))
                try:
                    db.rollback()
                except Exception:
                    pass
                unique_candidates, duplicates, dedup_warnings = self.deduplicator.deduplicate_batch(
                    db=db, candidates=enriched_questions,
                    candidate_embeddings=embeddings, doc_id=doc.id)

            raise_if_cancelled(document_id)

            # Step 8: Indexing Unique Records
            INGESTION_STATUS_REGISTRY[document_id].update({
                "progress_percentage": 96,
                "current_step": f"8. Storing {len(unique_candidates)} unique questions ({len(duplicates)} replicas linked)"
            })

            question_models = []
            from backend.app.services.ingestion.anomaly_rules import apply_deck_guard
            apply_deck_guard(unique_candidates)
            for q_data in unique_candidates:
                # Find matching embedding
                orig_idx = q_data.get("_emb_idx")
                emb = embeddings[orig_idx] if orig_idx is not None and 0 <= orig_idx < len(embeddings) else None

                q_fmt = (q_data.get("_meta") or {}).get("question_format") or q_data.get("question_type") or "QA"
                rule_l1, rule_l2, rule_keywords = classify_taxonomy(
                    q_data.get("question_text") or "",
                    q_data.get("answer") or "",
                    q_data.get("subtopic") or "",
                    q_fmt,
                )
                final_topic = q_data.get("primary_topic") or rule_l1
                raw_sub = (q_data.get("subtopic") or "").strip()
                if is_format_or_round_label(raw_sub):
                    final_subtopic = rule_l2
                else:
                    final_subtopic = raw_sub
                final_tags = list(dict.fromkeys((q_data.get("tags") or []) + rule_keywords))
                # Answer-led questions (Connect, Image Reveal, generic-text-with-clue-media) have no
                # real question text for the rule tagger or keyword search to work from. Add the
                # answer itself as a tag so there's always a tag to find the question by even if the
                # batch tagger's Gemini call later fails.
                if getattr(settings, "TAG_ANSWER_LED_ENABLED", True):
                    ans_tag = answer_led_fallback_tag(q_data.get("answer"), q_data.get("question_text"),
                                                      q_fmt, question_images=q_data.get("question_images"),
                                                      media_count=len(q_data.get("question_audio") or []) + len(q_data.get("question_videos") or []))
                    if ans_tag:
                        final_tags = list(dict.fromkeys(final_tags + [ans_tag]))

                # deduplicator.py pre-assigns a stable id to every candidate (tier1_passed loop,
                # and again for any brand-new intra-batch match target) and uses THAT id as the
                # duplicate_of_id value when one question in this batch is flagged as a likely
                # duplicate of another question *also in this batch*. If we let SQLAlchemy's
                # Question.id column default (generate_uuid, applied at flush when id is unset)
                # mint a fresh id here instead of reusing q_data["id"], the two ids diverge: the
                # row actually gets a brand-new random id, while the *other* row's duplicate_of_id
                # still points at the id the deduplicator invented and never persisted anywhere --
                # a dangling FK the INSERT violates immediately. Passing id=q_data["id"] here makes
                # the persisted primary key match exactly what the deduplicator already decided on,
                # so an intra-batch duplicate_of_id always resolves. (Confirmed in production,
                # Nov 2 2026: psycopg.errors.ForeignKeyViolation on questions_duplicate_of_id_fkey,
                # "Key (duplicate_of_id)=(...) is not present in table questions" -- that id was
                # exactly a sibling candidate in the same deck's batch.)
                from backend.app.services.ingestion.canonical_gate import canonicalize_question_record
                from backend.app.services.ingestion.question_normalizer import validate_before_save
                q_data["question_format"] = q_fmt
                canonicalize_question_record(
                    q_data,
                    topic=final_topic,
                    subtopic=final_subtopic,
                    has_embedding=bool(emb),
                )
                q_fmt = q_data["question_format"]
                for _err in validate_before_save(q_data):
                    logger.warning("question validation: %s (deck %s)", _err, doc.id)
                q_obj = Question(
                    id=q_data.get("id") or generate_uuid(),
                    content_hash=q_data["content_hash"],
                    document_id=doc.id,
                    slide_id=q_data.get("slide_id"),
                    answer_slide_id=q_data.get("answer_slide_id"),
                    question_text=q_data["question_text"],
                    answer=q_data["answer"],
                    options=q_data.get("options"),
                    explanation=q_data.get("explanation"),
                    topic=final_topic,
                    subtopic=final_subtopic,
                    topics=q_data.get("topics") or [final_topic],
                    tags=final_tags,
                    question_format=q_fmt,
                    difficulty=q_data.get("difficulty", "Medium"),
                    difficulty_score=q_data.get("difficulty_score", 0.50),
                    cognitive_level=q_data.get("cognitive_level", "Recall / Remember"),
                    grade_min=q_data.get("grade_min", 3),
                    grade_max=q_data.get("grade_max", 12),
                    audience_suitability=q_data.get("audience_suitability", []),
                    question_hook=q_data.get("question_hook", "DIRECT_TRIVIA"),
                    curiosity_score=q_data.get("curiosity_score", 7),
                    temporal_nature=q_data.get("temporal_nature", "EVERGREEN"),
                    provenance_decks=[{"document_id": doc.id, "slide_id": q_data.get("slide_id")}],
                    occurrence_count=1,
                    question_type=q_data.get("question_type", "SLIDE_QA"),
                    format_payload=q_data.get("format_payload"),
                    play_mode=q_data.get("play_mode"),
                    round_type=q_data.get("round_type"),
                    slot=q_data.get("slot") or "LIVE",
                    topic_label=q_data.get("topic_label"),
                    format_needs_review=bool((q_data.get("_ingest") or {}).get("needs_review")),
                    anomalies_json=_with_script_codes((q_data.get("_ingest") or {}).get("anomalies"), q_data.get("anomalies_json")),
                    guard_version=(q_data.get("_ingest") or {}).get("guard_version"),
                    source_year=q_data.get("source_year", doc.year),
                    round_number=(q_data.get("_meta") or {}).get("round_number"),
                    image_refs=q_data.get("image_refs", []),
                    question_images=q_data.get("question_images", []),
                    answer_images=q_data.get("answer_images", []),
                    audio_refs=q_data.get("audio_refs", []),
                    question_audio=q_data.get("question_audio", []),
                    answer_audio=q_data.get("answer_audio", []),
                    video_refs=q_data.get("video_refs", []),
                    question_videos=q_data.get("question_videos", []),
                    answer_videos=q_data.get("answer_videos", []),
                    visual_clues=q_data.get("visual_clues"),
                    audio_transcript=q_data.get("audio_transcript"),
                    video_transcript=q_data.get("video_transcript"),
                    raw_media_refs=q_data.get("raw_media_refs", []),
                    source_slide_range=q_data.get("source_slide_range"),
                    duplicate_status=q_data.get("duplicate_status", "UNIQUE"),
                    duplicate_similarity=q_data.get("duplicate_similarity"),
                    duplicate_of_id=q_data.get("duplicate_of_id"),
                    embedding=emb or None,
                    embedding_model=embedding_model_label(self.embedding_provider) if emb else None,
                )
                db.add(q_obj)
                question_models.append(q_obj)

            # Assign question ids now: the metadata rows and the tagger both key on questions.id.
            db.flush()

            # These questions were created a moment ago, so they have no metadata row or topic path yet: queue every row
            # and let the commit below write them in a few batches, not a lookup and a flush per question.
            add_new_question_metadata(db, [(q_m, q_data.get("_meta")) for q_m, q_data in zip(question_models, unique_candidates)],
                                      deck_row, doc)
            # A note the extractor left for the reviewer (e.g. a written round's grouped answers) is not a column: keep it in
            # the edit history, never in the answer or explanation (explanations are printed on answer slides).
            from backend.app.services.question_meta_service import log_edit as _log_edit
            for q_m, q_data in zip(question_models, unique_candidates):
                if q_data.get("review_reason"):
                    _log_edit(db, q_m.id, "review_note", None, q_data["review_reason"], kind="NOTE", actor="system:ingest")
            for q_m in question_models:
                try:
                    topic_paths.add_new_question_paths(
                        db, q_m, [{"l1": q_m.topic, "l2": q_m.subtopic, "keywords": q_m.tags or []}], source="RULES")
                except Exception as tp_err:
                    logger.warning("rule topic-path seeding error: %s", tp_err)

            # Duplicate/reconciliation report for the upload page's post-upload dialog and the
            # "View upload report" link (GET /documents/{id}/upload-report). Set on `doc` here (not
            # a separate commit) so it rides the SAME Phase C1 commit below: a second commit here
            # would re-expire every already-bulk-reloaded question_models object right before the
            # tagging stage reads each one's attributes, reintroducing the N+1 query-per-question
            # pattern commit c2a1491 (M4) fixed.
            from backend.app.services.deduplication.deduplicator import build_duplicate_report
            duplicate_report = build_duplicate_report(
                deck_title=doc_title, extracted=len(raw_questions), saved=len(question_models),
                exact_duplicates=duplicates, final_candidates=unique_candidates,
                provenance_warnings=dedup_warnings,
                skipped_media_slides=list(getattr(self.extractor, "skipped_media_slides", None) or []),
                unused_slides=list(getattr(self.extractor, "unused_slides", None) or []),
                deck_check=deck_check, missing_media=missing_media)
            _skipped = duplicate_report.get("skipped_media_slides") or []
            if _skipped:
                progress.event(INGESTION_STATUS_REGISTRY[document_id],
                               "Audio/video on slide(s) " + ", ".join(str(n) for n in _skipped[:20])
                               + " did not become a question: check them in the deck")
            INGESTION_STATUS_REGISTRY[document_id]["duplicate_report"] = duplicate_report
            doc.duplicate_report = duplicate_report

            # Phase C1 done: questions + metadata are durable BEFORE tagging runs. A tagging hiccup
            # can no longer roll back the whole ingested deck, and the connection is released.
            db.commit()
            # The commit marks every question object as stale, and the tagger reads each one: reload them all with one
            # query (the large embedding column stays unloaded) instead of one query per question.
            if question_models:
                from sqlalchemy.orm import defer
                ids = [q_m.id for q_m in question_models]
                for i in range(0, len(ids), 500):
                    db.query(Question).options(defer(Question.embedding)).filter(Question.id.in_(ids[i:i + 500])).all()
            t0 = _stage_log(document_id, "C:dedup+persist", t0)
            # The questions are durable and searchable now; only the AI tags are still to come. Tell the upload page, so it
            # can link to them while tagging runs instead of making the uploader wait for the whole deck.
            INGESTION_STATUS_REGISTRY[document_id]["questions_saved"] = len(question_models)
            if question_models:
                progress.event(INGESTION_STATUS_REGISTRY[document_id],
                               f"Saved {len(question_models)} questions. They can be opened in the question bank now; "
                               f"AI tags are still being added")

            # Tagging (phase C2). Chunked batch calls (one Gemini call per ~12 questions) instead of
            # one call per question: fast, and small enough that no single response overflows the
            # output-token ceiling. Each result is routed through the same draft/confirmed gate, so
            # low-confidence questions still land in the review queue. A failed chunk parks its
            # questions in review rather than taking the deck down.
            tag_stats = {"confirmed": 0, "draft": 0, "failed_chunks": 0}
            if USE_QSHALA_TAGGER and question_models:
                raise_if_cancelled(document_id)
                INGESTION_STATUS_REGISTRY[document_id]["current_step"] = "8. Tagging questions"
                progress.update(INGESTION_STATUS_REGISTRY[document_id],
                                detail=f"AI tagging {len(question_models)} questions in batches")
                try:
                    from backend.app.services.tagging.qshala_batch import tag_questions_batched
                    tag_stats = await tag_questions_batched(
                        db, question_models,
                        provider=self.qshala_tagger.provider,
                        model=self.qshala_tagger.model,
                        actor="deck_upload",
                    )
                    if tag_stats.get("calls"):
                        from backend.app.services.ai.usage_cost import save_usage
                        save_usage(db, document_id, "tagging", self.qshala_tagger.model,
                                   {"calls": tag_stats["calls"], "in": tag_stats["tokens_in"],
                                    "out": tag_stats["tokens_out"], "think": tag_stats.get("tokens_think", 0),
                                    "cached": tag_stats.get("tokens_cached", 0)})
                        progress.event(INGESTION_STATUS_REGISTRY[document_id],
                                       f"Tagging AI usage: {tag_stats['calls']} calls, {tag_stats['tokens_in']:,} input / "
                                       f"{tag_stats['tokens_out']:,} output / {tag_stats.get('tokens_think', 0):,} thinking tokens")
                    # A weak or missing topic keeps a question out of the main list without anyone noticing: try those once
                    # more with more thinking, then name what is still weak in the upload report.
                    weak = _weakly_tagged(db, question_models)
                    if weak:
                        again = await tag_questions_batched(
                            db, weak, provider=self.qshala_tagger.provider, model=self.qshala_tagger.model,
                            actor="deck_upload", thinking_level="medium")
                        for k in ("calls", "tokens_in", "tokens_out", "tokens_think", "tokens_cached"):
                            tag_stats[k] = tag_stats.get(k, 0) + again.get(k, 0)
                        if again.get("calls"):
                            from backend.app.services.ai.usage_cost import save_usage
                            save_usage(db, document_id, "tagging", self.qshala_tagger.model,
                                       {"calls": again["calls"], "in": again.get("tokens_in", 0),
                                        "out": again.get("tokens_out", 0), "think": again.get("tokens_think", 0),
                                        "cached": again.get("tokens_cached", 0)})     # its own row, not the total
                        still = _weakly_tagged(db, weak)
                        tag_stats["draft"] = max(0, tag_stats.get("draft", 0) - (len(weak) - len(still)))
                        if still:
                            duplicate_report = {**duplicate_report, "weak_topics": [
                                {"question_text": (q_m.question_text or "")[:160], "topic": q_m.topic} for q_m in still]}
                            INGESTION_STATUS_REGISTRY[document_id]["duplicate_report"] = duplicate_report
                            doc.duplicate_report = duplicate_report
                    # Mirror each question's resulting tag onto its metadata row (geography, year, ...).
                    try:
                        apply_latest_tags_to_meta(db, [q_m.id for q_m in question_models])
                    except Exception as meta_err:
                        logger.warning("copying tags to question metadata failed: %s", safe_error(meta_err))
                    # Re-run canonical guard AFTER tagging so anomalies_json & format_needs_review reflect final tags.
                    from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm
                    for q_m in question_models:
                        canonicalize_question_orm(q_m, has_embedding=(q_m.embedding is not None))
                    db.commit()
                except IngestionCancelled:
                    raise
                except Exception as tag_err:
                    # Tagging is best-effort: questions are already stored. Park the deck's tags for
                    # review rather than failing the whole ingestion or leaving zero QshalaTag rows.
                    db.rollback()
                    logger.warning("batch tagging failed, parking questions for review: %s",
                                   safe_error(tag_err))
                    try:
                        from backend.app.services.tagging.qshala_batch import park_untagged_for_review
                        park_untagged_for_review(
                            db, question_models,
                            model=getattr(self.qshala_tagger, "model", "unknown"),
                            reason=f"batch tagging failed: {safe_error(tag_err)}",
                        )
                        db.commit()
                    except Exception:
                        db.rollback()
                t0 = _stage_log(document_id, "C2:tagging", t0)

            with short_session() as fin:
                raise_if_cancelled(document_id)
                fin_doc = fin.query(Document).filter(Document.id == document_id).first()
                if fin_doc:
                    if fin_doc.cancel_requested:
                        raise IngestionCancelled("Cancelled by user")
                    from backend.app.services.ingestion.canonical_gate import sync_document_question_count
                    synced_cnt = sync_document_question_count(fin, document_id)
                    fin_doc.question_count = synced_cnt if synced_cnt is not None else len(question_models)
                    fin_doc.processing_status = "COMPLETED"
                    if len(slide_models) >= 10 and len(question_models) == 0 and len(duplicates) == 0:
                        fin_doc.processing_error = (
                            f"Warning: 0 questions extracted from {len(slide_models)} slides — verify deck layout"
                        )
                        progress.event(INGESTION_STATUS_REGISTRY[document_id], fin_doc.processing_error)
                    if fin_doc.sharepoint_file_id:
                        from backend.app.models.sharepoint import SharePointFile
                        fin_sp = fin.query(SharePointFile).filter(SharePointFile.id == fin_doc.sharepoint_file_id).first()
                        if fin_sp:
                            fin_sp.sync_status = "COMPLETED"

            _review_n = tag_stats.get("draft", 0)
            _summary = (f"Saved {len(question_models)} questions from {len(slide_models)} slides"
                        + (f", {len(duplicates)} duplicate(s) skipped" if duplicates else "")
                        + (f", {_review_n} flagged for review" if _review_n else ""))
            progress.event(INGESTION_STATUS_REGISTRY[document_id], _summary, detail="Finishing up")
            _tag_note = ""
            if USE_QSHALA_TAGGER and question_models and tag_stats.get("draft"):
                _tag_note = (f" ({tag_stats['draft']} of {len(question_models)} questions flagged for "
                             f"review; {tag_stats.get('failed_chunks', 0)} chunk(s) failed)")
            INGESTION_STATUS_REGISTRY[document_id].update({
                "progress_percentage": 100,
                "status": "COMPLETED",
                "current_step": "Ingestion completed successfully" + _tag_note,
                "slides_processed": len(slide_models),
                "questions_extracted": len(question_models),
                "duplicates_filtered": len(duplicates),
                "_ts": time.time(),
            })
            try:
                from backend.app.routers.stats import invalidate_stats_cache
                invalidate_stats_cache()
            except Exception:
                pass

        except IngestionCancelled:
            logger.info(f"[CANCEL] ingestion of {document_id} cancelled by user, cleaning up")
            try:
                db.rollback()
            except Exception:
                pass
            purge_document(db, document_id)
            clear_doc_cancel(document_id)
            INGESTION_STATUS_REGISTRY[document_id].update({
                "status": "CANCELLED",
                "error": None,
                "current_step": "Upload cancelled",
            })
        except Exception as e:
            logger.exception(f"Error processing document {document_id}: {e}")
            try:
                db.rollback()
                doc.processing_status = "FAILED"
                doc.processing_error = str(e)
                db.commit()
            except Exception:
                pass

            INGESTION_STATUS_REGISTRY[document_id].update({
                "status": "FAILED",
                "error": str(e),
                "current_step": f"Error: {str(e)}",
                "_ts": time.time(),
            })
        finally:
            try:
                _cscope.__exit__(None, None, None)
            except Exception as _ce:
                logger.error("CostScope exit failed for doc=%s: %s", document_id, _ce)
            if own_session:
                try:
                    db.close()
                except Exception:
                    pass
