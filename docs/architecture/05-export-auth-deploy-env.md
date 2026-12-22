# 05 — Export, Auth, Deployment & Env Reference

## 1. School PPTX Exporter (`backend/app/services/export/`)

- Built on `templates/qshala_school_master.pptx` (regenerated via `backend/scripts/build_school_master.py`).
- **Layouts**: Cover = Title Slide, Answer divider = Section Header, Question/Answer slides = Blank (artwork stays in the slide master).
- **Typography**: `Causten Round` (body) and `Causten Round Bold` (headings); answer text is black, never green.
- **Answer-Leak Prevention**: Answer images are strictly excluded from question slides; `CONNECT` questions render as a loop on one slide (`connect_layout.py`, falling back to a plain grid if >10 pictures).

---

## 2. Authentication & Security (`backend/app/services/auth/`)

- Controlled by `AUTH_ENFORCED` (off/soft by default in repo, `on` in prod).
- **Session Cookie**: `qs_session` (32-byte token, 7-day sliding window, 30-day absolute ceiling).
- **CSRF Protection**: Mutating cookie requests enforce an `Origin` check (exempt when presenting a valid `X-API-Key`).
- **Roles**: Admin privileges require Microsoft OAuth accounts; the last active admin is protected from demotion/deletion.

---

## 3. CI/CD & Deployment Pipeline

- **GitHub Actions (`.github/workflows/ci.yml`)**: Runs on every push and PR to `main` — `ruff` + `pytest backend/tests` for backend, `npm run build` + `npm run lint` for frontend.
- **Frontend (Vercel)**: Automatically builds and deploys `frontend/` when commits land on `main`.
- **Backend (GCP Cloud Build `deploy/cloudbuild.yaml`)**: Triggered on push to `main` (`qshala-test-gated-deploy`). Runs the full `pytest backend/tests` suite first; **any failing test blocks the backend deploy**. If green, builds one Docker image, deploys `qshala-quiz-intelligence` (service), and updates `qshala-ingestion-worker` (job).

---

## 4. Non-Secret Environment Variable & Console Reference

> [!CAUTION]
> Never commit actual secret values. Secret values live in **GCP Secret Manager**, **Cloud Run env**, **Vercel env**, or local `.env` (gitignored).

| Variable | Where Used | Purpose / Non-Secret Default |
|---|---|---|
| `DATABASE_URL` | Backend (Cloud Run secret / `.env`) | Neon Postgres URL in prod; `sqlite:///./backend/qshala.db` locally |
| `REQUIRE_POSTGRES` | Backend | `"True"` in prod (refuses SQLite boot); `"False"` locally |
| `LLM_PROVIDER` / `EMBEDDING_PROVIDER` | Backend | `gemini`, `openai`, or `local` |
| `GEMINI_API_KEY` / `OPENAI_API_KEY` | Backend (Secret Manager) | External AI provider credentials |
| `GEMINI_MODEL` / `QSHALA_TAGGER_MODEL` | Backend | Default `gemini-3.5-flash-lite` |
| `R2_ACCOUNT_ID`, `R2_BUCKET_NAME`, `R2_PUBLIC_BASE_URL` | Backend | Cloudflare R2 bucket config (`R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` are secrets) |
| `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` | Backend (Secret Manager) | SharePoint / Microsoft Graph credentials |
| `SHAREPOINT_SITE_ID`, `SHAREPOINT_DRIVE_ID`, `SHAREPOINT_ROOT_FOLDER` | Backend | Target SharePoint location (`Quizzes`) |
| `SHAREPOINT_PART_MB`, `SHAREPOINT_MAX_INFLIGHT`, `SHAREPOINT_BATCH_MAX` | Backend (Cloud Run) | Streaming tuning: `128` MB parts, `4` concurrent, `25` max batch |
| `AUTH_ENFORCED`, `AUTH_ALLOWED_EMAIL_DOMAINS`, `AUTH_PUBLIC_BASE_URL` | Backend | Auth enforcement (`on`/`off`), allowed domain (`walnuts.co.in`), public URL |
| `CORS_ORIGINS` | Backend | Comma-separated allowed Vercel frontend origins |
| `UPLOAD_QUEUE_ENABLED`, `INGESTION_MAX_CONCURRENCY` | Backend | `"False"` / `1` default |
| `STARTUP_MAINTENANCE_MODE` | Backend | `off` on Cloud Run; `background` for one-off startup repair |
| `BACKEND_API_KEY` / `API_KEY_SECRET` | Frontend / Backend | Optional shared API key (`frontend/src/proxy.ts` injects on `/api`) |
