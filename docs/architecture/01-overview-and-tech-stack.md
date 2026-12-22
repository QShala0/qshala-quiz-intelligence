# 01 — Overview & Tech Stack

The **QShala Quiz Intelligence Platform** ingests historical tournament quiz decks (`.pptx`, `.pdf`), extracts structured questions and media into a searchable knowledge base, tags them with domain taxonomy, and generates/exports new or curated quizzes.

---

## System Topology

```mermaid
flowchart LR
    User["Quizmaster / Admin Browser"] --> FE["Frontend: Next.js 16 (Vercel)"]
    FE -->|REST API /api| API["Backend API: FastAPI (Cloud Run Service)"]
    API --> DB[("Neon PostgreSQL + pgvector")]
    API --> R2[("Cloudflare R2 Object Storage")]
    API --> AI["AI Providers: Gemini / OpenAI / Local"]
    SP["Microsoft SharePoint (Graph API)"] -->|Stream multipart| API
    API -->|Stages raw-uploads/| R2
    API -->|Triggers| Worker["Ingestion Worker: Cloud Run Job"]
    Worker --> R2
    Worker --> DB
    Worker --> AI
```

---

## Tech Stack Breakdown

| Layer | Technology | Where It Runs | Key Directory |
|---|---|---|---|
| **Frontend** | Next.js 16.3.5 (App Router), React 19, Tailwind CSS v4, TypeScript 5, Vitest | **Vercel** (auto-deploys on `main`) | `frontend/src/` |
| **Backend API** | Python 3.12, FastAPI, SQLAlchemy, Pydantic Settings | **GCP Cloud Run Service** `qshala-quiz-intelligence` (`asia-southeast1`, `4Gi` RAM, `2 vCPU`, min 1 / max 1 instance) | `backend/app/` |
| **Ingestion Worker** | Python 3.12 (same container image as API) | **GCP Cloud Run Job** `qshala-ingestion-worker` (`asia-southeast1`, `8Gi` RAM, `3600s` timeout) | `backend/app/services/ingestion/` |
| **Database** | PostgreSQL + `pgvector` (prod) / SQLite (local fallback) | **Neon** (prod) / `backend/qshala.db` (local) | `backend/app/database.py`, `backend/app/models/` |
| **Object Storage** | S3-compatible object storage | **Cloudflare R2** | `backend/app/services/storage/` |
| **AI / LLM** | Google Gemini (`gemini-3.5-flash-lite` default), OpenAI, Local mock | External APIs via `backend/app/services/ai/` | `backend/app/services/ai/` |
| **CI/CD** | GitHub Actions (`ci.yml`) + GCP Cloud Build (`deploy/cloudbuild.yaml`) | GitHub & GCP `qshala-quiz` | `.github/workflows/`, `deploy/` |

---

## Local vs. Production Runtime Behavior

`backend/app/config.py` detects the runtime environment automatically:
- **Local Development**: `VERCEL` and `K_SERVICE` are unset. Storage defaults to `backend/storage/` (`uploads/`, `slides/`, `exports/`, `blobs/`) and `DATABASE_URL` falls back to `sqlite:///./backend/qshala.db` when `REQUIRE_POSTGRES="False"`.
- **Cloud Run (`K_SERVICE` set)** / **Serverless (`VERCEL` set)**: Writable local disk is `/tmp/storage` (which is memory-backed on Cloud Run). Media is stored in Cloudflare R2, and `DATABASE_URL` points to Neon PostgreSQL.
