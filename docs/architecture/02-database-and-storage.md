# 02 — Database & Storage Architecture

## How the Database Connects (`backend/app/database.py`)

1. **URL Normalization**: `DATABASE_URL` is read from `settings` (`backend/app/config.py`). Any `postgres://` prefix is normalized to `postgresql://` for SQLAlchemy.
2. **Connection Pooling (`build_pg_engine_kwargs`)**:
   - **Standard server (Cloud Run / local Postgres)**: Uses SQLAlchemy connection pooling with `pool_pre_ping=True`, `pool_recycle=280`, `pool_size=20` (`DB_POOL_SIZE`), `max_overflow=30` (`DB_MAX_OVERFLOW`), and `pool_timeout=15`.
   - **Serverless (`VERCEL` runtime)**: Uses `NullPool` so connections are not held across invocations.
3. **Vector Column Abstraction (`get_vector_column_type`)**:
   - On **PostgreSQL** with `pgvector` available: uses native `Vector(768)` and creates an Approximate Nearest Neighbor (ANN) index on `questions.embedding` via `_ensure_vector_index(engine)`.
   - On **SQLite** (local dev): falls back transparently to `VectorType`, a `TypeDecorator` storing embeddings as JSON text arrays.
4. **Data Safety Guard**: `REQUIRE_POSTGRES` prevents deployed environments from accidentally booting on ephemeral SQLite.
5. **Startup Maintenance Mode**: Heavy whole-table repair/backfill passes at startup are disabled by default on Cloud Run (`STARTUP_MAINTENANCE_MODE=off`) to avoid unnecessary Neon data transfer on cold starts. Set `STARTUP_MAINTENANCE_MODE=background` for a single deploy when a one-off repair pass is needed.

---

## Core Database Models (`backend/app/models/`)

All models are registered in `backend/app/main.py` before schema creation:

| Model File | Key Tables / Purpose |
|---|---|
| `document.py` | Ingested presentation decks (`documents`), status, metadata, soft-delete/trash |
| `question.py` | Extracted & generated `questions`, embeddings, `format_payload`, provenance |
| `quiz.py` | Saved/curated quizzes and question ordering |
| `qshala_tag.py` | `qshala_question_metadata` (1:1), `qshala_tags` (append-only tag runs), `qshala_tag_changes` (audit trail) |
| `question_meta.py` | `DeckMetadata`, `QuestionTopicPath`, `QuestionRepeat`, `QuestionEditHistory` |
| `upload_batch.py` / `job.py` | Server-side upload queue batches and ingestion job state |
| `sharepoint.py` / `sharepoint_index.py` | SharePoint sync state, indexed items, allowed/hidden folders |
| `auth.py` | `AuthTeam`, `AuthUser`, `AuthSession`, `AuthAudit` |
| `cost.py` / `usage.py` | `cost_*` ledger tables for Gemini token usage, Cloud Run runtime, and fixed accruals |
| `prompt_history.py` | Saved prompt-quiz generation requests and diagnostics |
| `custom_template.py` | Custom PPTX export templates |

---

## Media & Object Storage (Cloudflare R2)

- **Production**: Slide images, clue videos/audio, and staged raw decks live in **Cloudflare R2** (`R2_BUCKET_NAME`, `R2_PUBLIC_BASE_URL`).
  - `raw-uploads/<doc_id><ext>`: Staged decks streamed from SharePoint or uploads before worker ingestion.
  - `slides/...`: Extracted slide media assets served via R2 public URL or `/api/media` proxy.
- **Local Development**: When R2 env vars are blank, media is stored on disk under `backend/storage/` (`uploads/`, `slides/`, `exports/`, `blobs/`).
- **Backups**: Automated Neon backups and restore drills are managed by `.github/workflows/backup.yml` and `.github/workflows/restore-drill.yml` (see `docs/BACKUPS.md`).
