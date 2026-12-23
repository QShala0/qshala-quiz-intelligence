# 03 — Ingestion & Hybrid Retrieval

## 1. Document Ingestion Pipeline (`backend/app/services/ingestion/`)

```mermaid
flowchart TD
    Source["Manual Upload or SharePoint Import"] -->|Stream multipart| R2["Cloudflare R2: raw-uploads/"]
    R2 --> Job["Cloud Run Worker: qshala-ingestion-worker"]
    Job --> Parse["Parse PPTX / PDF (python-pptx, pdfplumber)"]
    Parse --> Classify["Slide Classifier & Cross-Slide Q&A Matcher"]
    Classify --> Formats["Normalize format_payload (STEPPED_CLUE, CONNECT, LIST_IT)"]
    Formats --> Embed["Generate 768-dim Embeddings & Auto-Tag"]
    Embed --> DB[("Persist to Neon Postgres + R2 media")]
```

### Key Mechanics
- **SharePoint Streaming**: The API service downloads items from Microsoft Graph and streams them to R2 using multipart uploads (`stream_item_to_r2`, `SHAREPOINT_PART_MB=128`, `SHAREPOINT_MAX_INFLIGHT=4`, `SHAREPOINT_BATCH_MAX=25`). Memory per file stays around two parts rather than the full deck size.
- **Worker Execution**: The Cloud Run Job (`qshala-ingestion-worker`, `8Gi` RAM) downloads the deck from R2, parses slides, and cleans up partial rows on retry (`RESET_PARTIAL_ON_RETRY=1`).
- **Canonical `format_payload` Shapes**:
  - Every structured question carries a `format_payload` with an `extraction` dict (otherwise renderers fall back to merged question text).
  - `STEPPED_CLUE`: `clues: [{step, text, correct, wrong, images}]` + `scoring_ladder_ok` (one clue per slide).
  - `CONNECT` (never `CONNECT_4` in canonical form): `items: [{order, image}]`, `text_hint`, `answer`. Timer media is excluded from clues.
  - Frontend type guards in `frontend/src/lib/formatPayloads.ts` must remain in sync with `backend/.../format_slides.py`.

---

## 2. Hybrid Retrieval & Bank Search (`backend/app/services/retrieval/`)

### Hybrid Retrieval Engine (`hybrid_retriever.py`, `vector_search.py`, `context_builder.py`)
Used to surface relevant historical slides and questions for quiz generation:
1. **Dense Vector Search**: Cosine similarity over 768-dimensional embeddings (`pgvector` ANN index in Postgres; in-memory/JSON fallback in SQLite).
2. **Sparse Lexical & Synonym Search**: Keyword matching expanded via `synonym_expansions.json`.
3. **Reciprocal Rank Fusion (RRF)**: Combines dense and sparse rankings into a single candidate score.

### Question Bank Search (`GET /questions`)
- **`match=exact` (default)**: Every typed word must appear (matched from the start of a word); deck names are not matched. The UI highlights matched words.
- **`match=smart`**: Uses the semantic/hybrid ranking engine.
