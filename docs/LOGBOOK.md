# Krushala / QShala Engineering Logbook

A continuous, version-controlled running log of every noteworthy change to the **QShala Quiz Intelligence Platform** — architecture updates, day-to-day problem root causes and fixes, database/schema changes, cloud console settings, environment variables, and tech stack updates.

> [!CAUTION]
> **Public Repository — Never Log Secrets**
> `QShala0/qshala-quiz-intelligence` is a **public** GitHub repository.
> **NEVER** write API keys, passwords, database connection strings, tokens, client secrets, or personal emails into any logbook file.
> Log only **variable names**, **non-secret config values** (e.g. `4Gi`, `min_instances=1`, `SHAREPOINT_PART_MB=128`), and **where secrets live** (e.g. `GCP Secret Manager: azure-client-secret`).

---

## Mandatory Two-Laptop Workflow (GB & Akshay)

Because both laptops push to the same GitHub repository (`QShala0/qshala-quiz-intelligence`):

1. **Always `git pull` first**: Before making *any* code, config, or logbook change on your local machine, run:
   ```bash
   git checkout main && git pull
   ```
   (Or `git pull` on your active feature branch.)
2. **Work on a branch, never directly on `main`**: Pushing to `main` triggers immediate Vercel + Cloud Build production deploys.
3. **Log every noteworthy change**:
   - **With an AI assistant**: The repo rules (`CLAUDE.md`, `ANTIGRAVITY.md`, `AGENTS.md`, `GEMINI.md`) require the AI to add an entry to the current monthly logbook before committing.
   - **Manually (code, console, or env changes)**: Run the CLI helper from the repo root:
     ```bash
     python scripts/logbook.py
     ```
     Or add an entry directly to the current month's file under `docs/logbook/YYYY-MM.md`.

---

## Monthly Logbooks

<!-- MONTHLY_INDEX_START -->
- [2027-01 (January 2027)](logbook/2027-01.md)
- [2026-12 (December 2026)](logbook/2026-12.md) — Current active logbook
<!-- MONTHLY_INDEX_END -->

---

## Current Baseline Snapshot (as of 2026-12-22)

- **Frontend**: Next.js 16.3.5 (App Router, React 19, Tailwind v4) hosted on **Vercel**.
- **Backend API**: FastAPI + SQLAlchemy on **Google Cloud Run** (`qshala-quiz-intelligence`, region `asia-southeast1` Singapore, `4Gi` RAM, `2 vCPU`, `min_instances=1`, `max_instances=1`).
- **Ingestion Worker**: Cloud Run Job (`qshala-ingestion-worker`, `8Gi` RAM, `3600s` timeout) — receives staged files from Cloudflare R2 (`raw-uploads/`).
- **Database**: **Neon PostgreSQL** + `pgvector` (`Vector(768)`) in production; local **SQLite** fallback (`backend/qshala.db`).
- **Media Storage**: **Cloudflare R2** (`raw-uploads/`, `slides/`).
- **AI Providers**: Google Gemini (`gemini-3.5-flash-lite` default for tagging/generation), OpenAI, and deterministic local fallback.
- **CI/CD**: Merging to `main` triggers Vercel frontend deploy + Cloud Build `qshala-test-gated-deploy` (`deploy/cloudbuild.yaml`), which runs `pytest backend/tests` before building and deploying both the Cloud Run service and worker job.

---

## Entry Template

When adding an entry manually, copy this structure into the top of `docs/logbook/YYYY-MM.md` (right below `<!-- LOGBOOK_ENTRIES_START -->`):

```markdown
### YYYY-MM-DD — <Short Title>
- **Author:** GB | Akshay | AI + <Author>
- **Category:** Architecture | Bugfix | Feature | Env & Console | Database | Prompting | Deploy
- **Summary:** What changed or what problem was encountered.
- **Root Cause & Solution:** Why it happened and how it was solved (or architectural decision made).
- **Env / Console / Config Impact:** None (or list variable names, non-secret values, and console settings changed).
- **Files / Ref:** `path/to/file` | branch or commit SHA
```
