import json
import os
import re
import logging
from collections import OrderedDict
from pathlib import Path
from typing import List, Dict, Any, Optional, Set
import numpy as np
from sqlalchemy.orm import Session, selectinload, defer
from sqlalchemy import or_, and_, not_, func, String, text, cast
from backend.app.database import is_postgres, PG_VECTOR_AVAILABLE
from backend.app.models.question import Question
from backend.app.models.document import Document, Slide
from backend.app.services.ai.factory import get_embedding_provider
from backend.app.services.retrieval.vector_search import batch_cosine_similarities

logger = logging.getLogger(__name__)

TAXONOMY_FILE = Path(__file__).resolve().parent.parent / "tagging" / "taxonomy.json"
# Search-query synonym expansions, externalized to its own editable file (QShala priority plan
# P3-3): this used to be a dict hardcoded into this module with one customer's domain
# (Australian quiz content) baked in, which silently polluted search for every other topic
# domain. A missing/unreadable file now falls back to {} -- no synonym expansion at all -- rather
# than silently reintroducing that single-customer bias as a code-level default.
SYNONYM_EXPANSIONS_FILE = Path(__file__).resolve().parent / "synonym_expansions.json"

# How hard the vector index looks for neighbours. pgvector's defaults (ivfflat.probes = 1, hnsw.ef_search = 40) made
# the IVFFlat index search a single one of its 100 lists, so a request for 60 candidates came back with about 4.
# Iterative scan (pgvector 0.8+) keeps scanning until LIMIT rows are found, also when filters remove some.
VECTOR_IVFFLAT_PROBES: int = int(os.getenv("VECTOR_IVFFLAT_PROBES", "20"))
VECTOR_HNSW_EF_SEARCH: int = int(os.getenv("VECTOR_HNSW_EF_SEARCH", "100"))
VECTOR_ITERATIVE_SCAN: str = os.getenv("VECTOR_ITERATIVE_SCAN", "relaxed_order").strip().lower()
# Smart search without a query embedding (the embedding call failed) ranks by keywords only. Only rows that contain at
# least one search word are loaded, at most this many (it used to load up to 2000 full rows: 8-9 s on production).
SMART_FALLBACK_CAP: int = int(os.getenv("SMART_FALLBACK_CAP", "300"))


def vector_scan_settings() -> Dict[str, str]:
    settings_ = {"ivfflat.probes": str(max(1, VECTOR_IVFFLAT_PROBES)),
                 "hnsw.ef_search": str(max(1, VECTOR_HNSW_EF_SEARCH))}
    if VECTOR_ITERATIVE_SCAN in ("relaxed_order", "strict_order"):
        settings_["hnsw.iterative_scan"] = VECTOR_ITERATIVE_SCAN
        settings_["ivfflat.iterative_scan"] = VECTOR_ITERATIVE_SCAN
    return settings_


def tune_vector_scan(db: Session) -> bool:
    """Raise the vector index search width for the current transaction only (set_config(..., true) is SET LOCAL, so it
    is safe through Neon's transaction pooler and never leaks to another request). All settings go in ONE query: each
    extra statement is a full network round trip to the database. Returns False when they could not be set."""
    pairs = vector_scan_settings()
    sql = "SELECT " + ", ".join(f"set_config('{k}', :v{i}, true)" for i, k in enumerate(pairs))
    try:
        db.execute(text(sql), {f"v{i}": v for i, v in enumerate(pairs.values())})
        return True
    except Exception as e:
        logger.warning("vector search settings not applied (%s); using the server defaults", type(e).__name__)
        try:
            db.rollback()
        except Exception:
            pass
        return False

def keyword_terms(query: str) -> List[Dict[str, str]]:
    """Split a search box value into terms: "quoted phrases" stay whole, everything else is one word per term."""
    terms: List[Dict[str, str]] = []
    for phrase, word in re.findall(r'"([^"]+)"|(\w+)', query or "", re.UNICODE):
        if phrase.strip():
            terms.append({"kind": "phrase", "text": phrase.strip()})
        elif word:
            terms.append({"kind": "word", "text": word})
    return terms


def apply_keyword_filter(query_builder, query: str):
    """Exact-words search: every typed word (or quoted phrase) must appear in the question, answer, options, topic,
    subtopic or tags. Deck names are NOT matched here (the deck resolver handles those), otherwise every question in a deck called "Space" would match the word "space". A word matches from the start of a word, so "astro" finds "astronomy" but "cat" does
    not find "location"."""
    from sqlalchemy import cast
    cols = [Question.question_text, Question.answer, Question.topic, Question.subtopic,
            cast(Question.tags, String), cast(Question.options, String)]
    for term in keyword_terms(query):
        text = term["text"]
        if term["kind"] == "word" and is_postgres:
            pattern = r"\m" + re.escape(text)
            clauses = [c.op("~*")(pattern) for c in cols]
        else:
            like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            clauses = [c.ilike(like, escape="\\") for c in cols]
        query_builder = query_builder.filter(or_(*clauses))
    return query_builder


def filter_by_question_format(query_builder, question_format: str):
    """Keep rows of one format (with its legacy aliases). Shared by bank search and the Needs Review queue so both
    tabs read the format filter the same way.

    Canonical column only (wave 12): the legacy `question_type` (VIDEO_CLUE there is a badge hint) and the metadata
    copy are display/denormalised fields; OR-ing them in put rows under the wrong format (144 non-visual rows under
    VISUAL_CLUE, 46 non-video rows under VIDEO_CLUE)."""
    fmt_str = question_format.strip().upper()
    target_fmts = [fmt_str]
    if fmt_str in ("CONNECT_4", "CONNECT"):
        target_fmts = ["CONNECT_4", "CONNECT"]
    elif fmt_str in ("THREE_CLUE", "STEPPED_CLUE"):
        target_fmts = ["THREE_CLUE", "STEPPED_CLUE"]
    elif fmt_str in ("AUDIO", "AUDIO_CLUE"):
        target_fmts = ["AUDIO", "AUDIO_CLUE"]
    elif fmt_str in ("STANDARD_QA", "QA"):
        target_fmts.extend(["STANDARD_QA", "QA", "SLIDE_QA"])
    return query_builder.filter(Question.question_format.in_(target_fmts))


def apply_question_scope_filters(
    query_builder,
    *,
    document_id: Optional[str] = None,
    document_ids: Optional[List[str]] = None,
    document_title: Optional[str] = None,
    duplicate_status: Optional[str] = None,
    subtopic: Optional[str] = None,
    tag: Optional[str] = None,
    difficulty: Optional[str] = None,
    slot: Optional[str] = None,
    play_mode: Optional[str] = None,
    round_type: Optional[str] = None,
    question_format: Optional[str] = None,
    include_untrusted: bool = False,
    only_trusted: bool = False,
    require_completed_doc: bool = False,
):
    """Apply hard Question/Document scope filters to a SQLAlchemy query with Document joined."""
    if not include_untrusted:
        from sqlalchemy import not_
        from backend.app.services.review_queue import (
            format_or_content_review_clause,
            not_possible_duplicate_clause,
            trusted_question_clause,
        )
        if only_trusted:
            query_builder = query_builder.filter(trusted_question_clause())
        else:
            query_builder = query_builder.filter(not_(format_or_content_review_clause()))
            if not duplicate_status:
                query_builder = query_builder.filter(not_possible_duplicate_clause())
        if not slot:
            query_builder = query_builder.filter(or_(Question.slot == "LIVE", Question.slot.is_(None)))
        if require_completed_doc:
            query_builder = query_builder.filter(Document.processing_status == "COMPLETED")
        else:
            query_builder = query_builder.filter(
                or_(
                    Document.id.is_(None),
                    Document.processing_status.is_(None),
                    ~Document.processing_status.in_(("FAILED", "CANCELLED")),
                )
            )
    effective_doc_ids: List[str] = []
    if document_id and isinstance(document_id, str) and document_id.strip():
        effective_doc_ids.append(document_id.strip())
    if document_ids:
        for did in document_ids:
            if isinstance(did, str) and did.strip() and did.strip() not in effective_doc_ids:
                effective_doc_ids.append(did.strip())

    if effective_doc_ids:
        query_builder = query_builder.filter(Question.document_id.in_(effective_doc_ids))
    if document_title and isinstance(document_title, str) and document_title.strip():
        dt = document_title.strip()
        query_builder = query_builder.filter(
            or_(Document.title.ilike(f"%{dt}%"), Document.filename.ilike(f"%{dt}%"))
        )
    if duplicate_status:
        query_builder = query_builder.filter(Question.duplicate_status == duplicate_status)
    if subtopic:
        query_builder = query_builder.filter(Question.subtopic.ilike(f"%{subtopic}%"))
    if tag:
        clean_tag = tag.strip().lstrip("#").strip()
        if clean_tag:
            query_builder = query_builder.filter(func.cast(Question.tags, String).ilike(f"%{clean_tag}%"))
    if difficulty:
        query_builder = query_builder.filter(Question.difficulty.ilike(difficulty))
    if slot:
        query_builder = query_builder.filter(Question.slot == slot)
    if play_mode:
        query_builder = query_builder.filter(Question.play_mode == play_mode)
    if round_type:
        query_builder = query_builder.filter(Question.round_type == round_type)
    if question_format:
        query_builder = filter_by_question_format(query_builder, question_format)
    return query_builder


class HybridRetriever:
    """
    State-of-the-art hybrid retriever for the QShala Knowledge Vault.
    Combines:
    - Direct pedagogical metadata filtering (for exact topic/difficulty compilations)
    - Dense vector cosine semantic search
    - Sparse token lexical matching with dynamic taxonomy query expansions
    - Reciprocal Rank Fusion (RRF)
    """

    # Shared across requests in this process -- HybridRetriever is re-built
    # per request, so the cache lives on the class rather than the instance.
    # Repeated search terms then skip the live embedding API call entirely.
    _embedding_cache: "OrderedDict[str, List[float]]" = OrderedDict()
    _EMBED_CACHE_MAX = 256
    _DENSE_POOL_SIZE = 60

    def __init__(self, db: Session):
        self.db = db
        self.embedding_provider = get_embedding_provider()
        self.expansions = self._load_synonym_expansions()

    async def _get_query_embedding(self, query: str) -> Optional[List[float]]:
        """Embeds the query, reusing a recent result for the same text.

        Search is expected to be the dominant, latency-sensitive traffic on
        this service, and the same handful of queries get typed a lot -- this
        avoids hitting the embedding API (and its latency/cost) more than
        once per distinct query within the cache window.
        """
        cache_key = query.strip().lower()
        cached = HybridRetriever._embedding_cache.get(cache_key)
        if cached is not None:
            HybridRetriever._embedding_cache.move_to_end(cache_key)
            return cached

        try:
            embedding = await self.embedding_provider.get_embedding(query)
        except Exception as e:
            # No real query vector: skip dense ranking for this request instead of comparing a made-up vector
            # against the stored ones. Nothing is cached, so the next search tries again.
            logger.warning("query embedding unavailable (%s); using keyword ranking only for this search",
                           type(e).__name__)
            return None

        HybridRetriever._embedding_cache[cache_key] = embedding
        HybridRetriever._embedding_cache.move_to_end(cache_key)
        while len(HybridRetriever._embedding_cache) > HybridRetriever._EMBED_CACHE_MAX:
            HybridRetriever._embedding_cache.popitem(last=False)

        return embedding

    def _load_synonym_expansions(self) -> Dict[str, List[str]]:
        expansions: Dict[str, List[str]] = {}
        if SYNONYM_EXPANSIONS_FILE.exists():
            try:
                with open(SYNONYM_EXPANSIONS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    expansions.update({
                        k.lower(): v for k, v in data.items() if not k.startswith("_")
                    })
            except Exception:
                logger.warning(
                    "Failed to load %s; continuing with no synonym expansions",
                    SYNONYM_EXPANSIONS_FILE,
                )
        # Separately, the taxonomy file's own categories (if it defines any) also expand
        # queries -- this part isn't domain-specific, it's just reusing whatever taxonomy the
        # deployment is already configured with.
        if TAXONOMY_FILE.exists():
            try:
                with open(TAXONOMY_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for cat, keywords in data.get("categories", {}).items():
                        expansions[cat.lower()] = keywords[:10]
            except Exception:
                pass
        return expansions

    def _expand_query(self, query: str) -> List[str]:
        tokens = re.sub(r"[^\w\s]", " ", query.lower()).split()
        expanded_terms = set(tokens)
        q_lower = query.lower()
        for term, synonyms in self.expansions.items():
            if term in q_lower:
                expanded_terms.update(synonyms)
            for tok in tokens:
                if tok in term:
                    expanded_terms.update(synonyms)
        return list(expanded_terms)

    def fetch_by_filters(
        self,
        topic: Optional[str] = None,
        difficulty: Optional[str] = None,
        grade_min: Optional[int] = None,
        grade_max: Optional[int] = None,
        subtopic: Optional[str] = None,
        tags: Optional[List[str]] = None,
        has_visual: Optional[bool] = None,
        has_audio: Optional[bool] = None,
        exclude_ids: Optional[List[str]] = None,
        limit: int = 10,
        include_untrusted: bool = False,
        only_trusted: bool = False,
        require_completed_doc: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Direct SQL retrieval by pedagogical filters and tags for compiling quizzes straight from the vault.
        Prioritizes tag matches and exact topic alignments without vector fuzzy drift.
        """
        query_builder = self.db.query(Question, Document, Slide).\
            options(
                selectinload(Question.duplicate_of),
                defer(Question.embedding),
                defer(Slide.embedding),
                defer(Document.progress_detail),
            ).\
            join(Document, Question.document_id == Document.id).\
            outerjoin(Slide, Question.slide_id == Slide.id)
        query_builder = apply_question_scope_filters(
            query_builder,
            include_untrusted=include_untrusted,
            only_trusted=only_trusted,
            require_completed_doc=require_completed_doc,
        )

        # Topic filter (if provided)
        if topic:
            query_builder = query_builder.filter(
                or_(
                    Question.topic.ilike(f"%{topic}%"),
                    Question.subtopic.ilike(f"%{topic}%"),
                    Question.visual_clues.ilike(f"%{topic}%")
                )
            )

        if subtopic:
            query_builder = query_builder.filter(Question.subtopic.ilike(f"%{subtopic}%"))

        if difficulty:
            query_builder = query_builder.filter(Question.difficulty.ilike(difficulty))

        if has_visual is True:
            query_builder = query_builder.filter(
                or_(
                    and_(Question.visual_clues.isnot(None), Question.visual_clues != ""),
                    and_(Question.question_images.isnot(None), cast(Question.question_images, String) != "[]")
                )
            )
        elif has_visual is False:
            query_builder = query_builder.filter(
                or_(Question.visual_clues.is_(None), Question.visual_clues == "")
            )

        if has_audio is True:
            query_builder = query_builder.filter(
                or_(
                    and_(Question.audio_refs.isnot(None), cast(Question.audio_refs, String) != "[]"),
                    and_(Question.question_audio.isnot(None), cast(Question.question_audio, String) != "[]")
                )
            )
        elif has_audio is False:
            query_builder = query_builder.filter(
                or_(Question.audio_refs.is_(None), cast(Question.audio_refs, String) == "[]")
            )

        if grade_min is not None and grade_max is not None:
            query_builder = query_builder.filter(
                and_(
                    Question.grade_min <= (grade_max + 1),
                    Question.grade_max >= (grade_min - 1)
                )
            )

        if exclude_ids:
            query_builder = query_builder.filter(not_(Question.id.in_(exclude_ids)))

        candidates = query_builder.all()
        if not candidates:
            return []

        clean_tags = [t.strip().lstrip("#").lower() for t in (tags or []) if isinstance(t, str) and t.strip()]

        # Score candidates with tag-overlap priority
        scored_candidates = []
        for q, doc, slide in candidates:
            q_tags_lower = [t.strip().lstrip("#").lower() for t in (q.tags or []) if isinstance(t, str)]
            tag_overlap = sum(1 for t in clean_tags if t in q_tags_lower)
            relevance = 100.0 + (tag_overlap * 50.0)
            scored_candidates.append((relevance, tag_overlap, q, doc, slide))

        # Sort by tag_overlap descending, then relevance
        scored_candidates.sort(key=lambda x: (x[1], x[0]), reverse=True)

        results = []
        for relevance, tag_overlap, q, doc, slide in scored_candidates[:limit]:
            results.append({
                "question": q,
                "document": doc,
                "slide": slide,
                "relevance_score": relevance,
                "tag_overlap": tag_overlap,
                "dense_similarity": 1.0,
                "quote": slide.extracted_text if slide else q.question_text
            })

        return results

    def _join_query(self, skip_question_embedding: bool = False):
        # The deck's progress log and the slide vectors are never read by a search; the question vector is only read
        # by the in-process ranking (no pgvector), so the database-ranked path leaves it behind too.
        opts = [selectinload(Question.duplicate_of), defer(Document.progress_detail), defer(Slide.embedding)]
        if skip_question_embedding:
            opts.append(defer(Question.embedding))
        return self.db.query(Question, Document, Slide).\
            options(*opts).\
            join(Document, Question.document_id == Document.id).\
            outerjoin(Slide, Question.slide_id == Slide.id)

    def _keyword_prefilter(self, query_builder, words: List[str]):
        """Keep only rows that contain at least one of the search words (3+ letters) somewhere the keyword ranking
        looks. Rows without any of them would score zero there anyway."""
        words = [w for w in dict.fromkeys(words) if len(w) >= 3][:40]
        if not words:
            return query_builder
        cols = [Question.question_text, Question.answer, Question.topic, Question.subtopic, Question.visual_clues,
                func.cast(Question.tags, String), Slide.extracted_text]
        clauses = []
        for w in words:
            like = "%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            clauses.extend(c.ilike(like, escape="\\") for c in cols)
        return query_builder.filter(or_(*clauses))

    def _apply_grade_filter(self, query_builder, grade_min: Optional[int], grade_max: Optional[int]):
        if grade_min is not None and grade_max is not None:
            query_builder = query_builder.filter(
                and_(
                    Question.grade_min <= (grade_max + 1),
                    Question.grade_max >= (grade_min - 1)
                )
            )
        elif grade_min is not None:
            query_builder = query_builder.filter(Question.grade_min >= grade_min)
        elif grade_max is not None:
            query_builder = query_builder.filter(Question.grade_max <= grade_max)
        return query_builder

    def _apply_topic_filter(self, query_builder, topic: Optional[str]):
        if topic:
            query_builder = query_builder.filter(
                or_(
                    Question.topic.ilike(f"%{topic}%"),
                    Question.subtopic.ilike(f"%{topic}%"),
                    Question.question_text.ilike(f"%{topic}%"),
                    Question.visual_clues.ilike(f"%{topic}%")
                )
            )
        return query_builder

    async def search(
        self,
        query: str,
        topic: Optional[str] = None,
        tags: Optional[List[str]] = None,
        grade_min: Optional[int] = None,
        grade_max: Optional[int] = None,
        difficulty: Optional[str] = None,
        limit: int = 15,
        document_id: Optional[str] = None,
        document_ids: Optional[List[str]] = None,
        document_title: Optional[str] = None,
        subtopic: Optional[str] = None,
        duplicate_status: Optional[str] = None,
        slot: Optional[str] = None,
        play_mode: Optional[str] = None,
        round_type: Optional[str] = None,
        question_format: Optional[str] = None,
        difficulty_strict: bool = False,
        require_tag_match: bool = False,
        allow_relax: bool = True,
        include_untrusted: bool = False,
        only_trusted: bool = False,
        require_completed_doc: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Executes hybrid dense + sparse retrieval with Reciprocal Rank Fusion (RRF) and Tag-Overlap Boost.

        The dense candidate pool is ranked by Postgres itself (pgvector's
        cosine_distance, backed by the HNSW/IVFFlat index on
        questions.embedding) when running on Postgres, so only the nearest
        _DENSE_POOL_SIZE rows are ever pulled into this process -- memory and
        latency stay flat regardless of how many questions are in the vault.
        On SQLite (local/dev, no pgvector) it falls back to the original
        in-process scan over the filtered candidate set.
        """
        pool_size = max(self._DENSE_POOL_SIZE, limit)

        # Step 1: Dense Query Embedding (cached -- a repeated search term
        # skips the live embedding API call).
        query_emb = await self._get_query_embedding(query)

        clean_tags = [t.strip().lstrip("#").lower() for t in (tags or []) if isinstance(t, str) and t.strip()]

        use_pg_ann = bool(is_postgres and PG_VECTOR_AVAILABLE and query_emb)

        def _scoped_query():
            return apply_question_scope_filters(
                self._join_query(skip_question_embedding=use_pg_ann),
                document_id=document_id,
                document_ids=document_ids,
                document_title=document_title,
                duplicate_status=duplicate_status,
                subtopic=subtopic,
                tag=(clean_tags[0] if require_tag_match and clean_tags else None),
                difficulty=(difficulty if difficulty_strict else None),
                slot=slot,
                play_mode=play_mode,
                round_type=round_type,
                question_format=question_format,
                include_untrusted=include_untrusted,
                only_trusted=only_trusted,
                require_completed_doc=require_completed_doc,
            )

        candidate_distances: Dict[str, float] = {}

        if use_pg_ann:
            # Step 2 (Postgres): let the database find the nearest questions --
            # nothing else is loaded into this process.
            tune_vector_scan(self.db)
            distance_col = Question.embedding.cosine_distance(query_emb)
            query_builder = self._apply_topic_filter(
                self._apply_grade_filter(_scoped_query(), grade_min, grade_max),
                topic
            ).add_columns(distance_col.label("_distance")).order_by(distance_col).limit(pool_size)

            rows = query_builder.all()
            candidates = [(q, doc, slide) for (q, doc, slide, _dist) in rows]
            candidate_distances = {q.id: float(_dist) for (q, doc, slide, _dist) in rows if _dist is not None}

            # If topic/grade filters matched nothing, relax only topic/grade while
            # strictly preserving source/deck and vault scope filters.
            if not candidates and allow_relax:
                rows = _scoped_query().add_columns(distance_col.label("_distance")).\
                    order_by(distance_col).limit(pool_size).all()
                candidates = [(q, doc, slide) for (q, doc, slide, _dist) in rows]
                candidate_distances = {q.id: float(_dist) for (q, doc, slide, _dist) in rows if _dist is not None}
        else:
            # Step 2 (fallback): no pgvector available -- score matching rows
            # in Python. Cap at 2000 to avoid OOM on large vaults.
            _FALLBACK_CAP = 2000
            if not query_emb:
                # No query embedding at all (the embedding call failed): ranking is keyword-only, so only rows holding
                # a search word can rank, and a small cap keeps this as fast as an exact search.
                _FALLBACK_CAP = max(1, SMART_FALLBACK_CAP)
                _words = self._expand_query(query)

                def _narrow(qb):
                    return self._keyword_prefilter(qb, _words)
            else:
                def _narrow(qb):
                    return qb
            query_builder = _narrow(self._apply_topic_filter(
                self._apply_grade_filter(_scoped_query(), grade_min, grade_max),
                topic
            ))
            candidates = query_builder.limit(_FALLBACK_CAP).all()

            if not candidates and allow_relax:
                candidates = _narrow(_scoped_query()).limit(_FALLBACK_CAP).all()

        if not candidates:
            return []

        tag_query_str = " ".join(clean_tags)
        expanded_keywords = self._expand_query(f"{query} {topic or ''} {tag_query_str}")

        # Path A: Dense Vector similarities
        if not query_emb:
            # Query embedding unavailable: every candidate gets the same dense rank, so the order comes from
            # the keyword/tag path alone.
            dense_scores = np.zeros(len(candidates))
        elif candidate_distances:
            # pgvector's cosine_distance is (1 - cosine_similarity); convert back.
            # A candidate with no stored embedding (no distance returned) scores
            # as fully dissimilar rather than being dropped -- it can still
            # surface via the keyword/tag path below.
            dense_scores = np.array([1.0 - candidate_distances.get(q.id, 1.0) for q, doc, slide in candidates])
        else:
            candidate_embs = []
            for q, doc, slide in candidates:
                emb = q.embedding
                if isinstance(emb, list) and len(emb) == len(query_emb):
                    candidate_embs.append(emb)
                else:
                    candidate_embs.append([0.0] * len(query_emb))
            dense_scores = batch_cosine_similarities(query_emb, candidate_embs)

        if query_emb:
            dense_ranked_indices = list(np.argsort(-dense_scores))
            dense_rank_map = {idx: rank + 1 for rank, idx in enumerate(dense_ranked_indices)}
        else:
            dense_rank_map = {idx: 1 for idx in range(len(candidates))}

        # Path B: Sparse Lexical & Keyword Matching + Tag Overlap
        sparse_scores = []
        tag_overlaps = []
        for i, (q, doc, slide) in enumerate(candidates):
            content_text = f"{q.question_text} {q.answer} {q.topic} {q.subtopic or ''} {q.visual_clues or ''} {slide.extracted_text if slide else ''}".lower()
            q_tags_lower = [t.strip().lstrip("#").lower() for t in (q.tags or []) if isinstance(t, str)]
            tag_overlap = sum(1 for t in clean_tags if t in q_tags_lower)
            tag_overlaps.append(tag_overlap)

            score = 0.0
            for kw in expanded_keywords:
                if kw in content_text:
                    score += 1.0
            if difficulty and q.difficulty and q.difficulty.lower() == (difficulty or "").lower():
                score += 0.5
            # Heavy bonus for tag match
            score += tag_overlap * 5.0
            sparse_scores.append(score)

        sparse_ranked_indices = list(np.argsort(-np.array(sparse_scores)))
        sparse_rank_map = {idx: rank + 1 for rank, idx in enumerate(sparse_ranked_indices)}

        # Step 3: Reciprocal Rank Fusion (RRF) with Tag Multiplier
        rrf_scores = []
        k_rrf = 60.0
        for idx in range(len(candidates)):
            r_dense = dense_rank_map[idx]
            r_sparse = sparse_rank_map[idx]
            overlap_boost = 1.0 + (0.5 * tag_overlaps[idx])
            score = ((1.0 / (k_rrf + r_dense)) + (1.0 / (k_rrf + r_sparse))) * overlap_boost
            rrf_scores.append((score, idx))

        rrf_scores.sort(key=lambda x: x[0], reverse=True)

        results = []
        for score, idx in rrf_scores[:limit]:
            q, doc, slide = candidates[idx]
            results.append({
                "question": q,
                "document": doc,
                "slide": slide,
                "relevance_score": round(score * 100, 3),
                "dense_similarity": round(float(dense_scores[idx]), 3),
                "tag_overlap": tag_overlaps[idx],
                "quote": slide.extracted_text if slide else q.question_text
            })

        return results

