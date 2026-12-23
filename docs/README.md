# Krushala / QShala Documentation Hub

Welcome to the **QShala Quiz Intelligence Platform** documentation. If you are new to the codebase or setting up a new laptop, start here and read the architecture guides in order.

---

## 1. Running Engineering Logbook

- **[Engineering Logbook Index (`docs/LOGBOOK.md`)](LOGBOOK.md)** — Rules, two-laptop `git pull` workflow, current baseline snapshot, and links to all monthly logs.
- **[Current Month Log (`docs/logbook/2026-12.md`)](logbook/2026-12.md)** — Continuous running record of architecture changes, root causes & fixes, console settings, and env var updates.

---

## 2. Platform Architecture & Onboarding (Read in Order)

1. **[01 — Overview & Tech Stack](architecture/01-overview-and-tech-stack.md)**
   System diagram, Vercel + Cloud Run + Neon + R2 topology, local vs production runtime modes.
2. **[02 — Database & Storage](architecture/02-database-and-storage.md)**
   How SQLAlchemy connects to Neon Postgres (`pgvector`) and local SQLite, core tables, and Cloudflare R2 media layout.
3. **[03 — Ingestion & Retrieval](architecture/03-ingestion-and-retrieval.md)**
   PPTX/PDF parsing, SharePoint streaming to R2 + Cloud Run worker job, canonical `format_payload` shapes, and Hybrid Search (RRF).
4. **[04 — Prompting, Generation & Tagging](architecture/04-prompting-and-ai.md)**
   AI provider abstraction, Prompt-to-Quiz pipeline, Classic Quiz Generator, 7-stage validation, and QShala Tagger v4.
5. **[05 — Export, Auth, Deploy & Env Reference](architecture/05-export-auth-deploy-env.md)**
   School PPTX exporter, session auth & CSRF, CI/CD test gates, and non-secret environment variable reference.

---

## 3. Existing Operational & Reference Guides

| Guide | Purpose |
|---|---|
| [GIT_AND_DEPLOY_GUIDE.md](GIT_AND_DEPLOY_GUIDE.md) | Beginner-friendly Git, PR, and deployment workflow |
| [DEPLOY.md](DEPLOY.md) | Cloud Run deployment, Cloud Build trigger, and rollback steps |
| [BACKUPS.md](BACKUPS.md) | Automated Neon backups and restore drill procedures |
| [dev_setup.md](dev_setup.md) | Local backend & frontend environment setup |
| [api_contract.md](api_contract.md) | REST API endpoint contracts |
| [DESIGN.md](DESIGN.md) | Frontend UI design tokens and styling standards |
| [../QSHALA_HANDOFF.md](../QSHALA_HANDOFF.md) | Deep-dive background on QShala Tagger v4 and gold eval set |
