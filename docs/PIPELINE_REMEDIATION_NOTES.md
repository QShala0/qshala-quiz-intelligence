# Pipeline Remediation & Database Incident Notes

Living engineering record documenting:
1. Problems discovered in the live **6,218-question bank** (across 338 completed documents).
2. Fixes applied to existing PostgreSQL rows via `backend/scripts/remediate_bank.py`.
3. Why the current ingestion/tagging/review pipeline allowed them, and what code patches were implemented vs. what remains for future follow-ups.

---

## 1. Summary of Live Bank Audit (Pre-Remediation)

- **Total questions:** `6,218` (`338` completed documents)
- **Trusted (`trusted_question_clause()`):** `5,044` (`81.1%`)
- **Rows with anomalies (`anomaly_scan.py`):** `974` (`15.7%`), including **`407` `HIGH`-severity** rows
- **Critical Segregation Failures:**
  - **`144` `HIGH`-severity rows leaked into `Trusted`** (actively served in quizzes & Knowledge Base).
  - **`144` rows held with `format_needs_review=True` had ZERO `HIGH` anomalies** (`56` already had `format_payload.extraction.route == "accept"`).
  - **`731` items in `Needs Review`** mixed **`308` format/content bugs**, **`341` tag-only issues**, and **`82` both** in a single flat queue.
- **Zero-Question Completed Decks:** `40` documents (`question_count == 0`), including **5 ZVQ tournament decks** (`517` slides total) whose PPTX files lived on legacy Render disk (`/opt/render/...`) while their extracted `Slide` rows + R2 media remained in PostgreSQL.

---

## 2. DB Fixes Applied & Corresponding Pipeline Changes

### Issue #1: `Needs Review` Leak (`144` HIGH Rows) & Stale Format Holds (`56` `route="accept"` Rows)
- **What was fixed in DB:**
  - Synced `Question.format_needs_review = True` for all leaked `HIGH`-severity anomalies.
  - Cleared `Question.format_needs_review = False` for healed rows where `extraction.route == "accept"` and zero `HIGH` anomalies remain.
  - Updated `review_queue.py` so `trusted_question_clause()` rejects format/round labels (`Potpourri`), `CONNECT_4`, and empty question/answer strings even if `format_needs_review` was stale.
- **Why pipeline produced/missed it:**
  - `apply_ingest_guard()` only ran at upload time (never retroactively on historical rows).
  - `heal_specialized.py` and `fix_connect_payloads.py` rewrote `format_payload.extraction.route = "accept"` without clearing `Question.format_needs_review`.
  - `well_tagged_ids()` only excluded `Uncategorized`/`None`/`Unknown`, letting `Potpourri` (`83` rows) through as `confirmed`.
- **Pipeline implementation status:** **IMPLEMENTED** in [review_queue.py](file:///c:/Users/aaksh/Downloads/qshala/backend/app/services/review_queue.py), [questions.py](file:///c:/Users/aaksh/Downloads/qshala/backend/app/routers/questions.py), [heal_specialized.py](file:///c:/Users/aaksh/Downloads/qshala/backend/app/services/ingestion/heal_specialized.py), [fix_connect_payloads.py](file:///c:/Users/aaksh/Downloads/qshala/backend/scripts/fix_connect_payloads.py), and split UI tabs in [knowledge-base/page.tsx](file:///c:/Users/aaksh/Downloads/qshala/frontend/src/app/knowledge-base/page.tsx).

### Issue #2: `SLIDES_MERGED` — 9–23 Slides Merged Into One Question (`131` Rows, #1 HIGH Bug)
- **What was fixed in DB:**
  - Ensured all `SLIDES_MERGED` rows remain flagged `format_needs_review = True` so they never reach live quizzes until re-split or trimmed.
  - Pure single/two-slide junk non-questions (`TEXT_EMPTY`, `PROMO_SLIDE`, `INSTRUCTION_SLIDE` with no merged Q&A answer) were snapshotted to Trash (`trash.snapshot_questions`, 30-day restore window) and removed.
  - Multi-slide merges that still contain a real Q1 answer (e.g., Slides 2–9 QShala intro + Q1 `"Cracking Knuckles"`) were **preserved in Needs Review** rather than deleted so no real quiz content is lost.
- **Why pipeline produced it:**
  - [slide_roles.py](file:///c:/Users/aaksh/Downloads/qshala/backend/app/services/ingestion/slide_roles.py) walked backward blindly from `ANSWER_MARKER` across all unclaimed `CONTENT` slides (`while j > last_boundary_idx`), gluing entire written rounds (10–23 questions) or intro slides into one `Unit`.
  - Promotional/social slides (`"Social Media Share your experience..."`, `"Presented By"`, `"Who are we? We are a Bangalore-based..."`) and scoring slides (`"Scoring Correct main answer..."`) were classified as `CONTENT` instead of `DECOR`/`RULES`.
- **Pipeline implementation status:** **IMPLEMENTED** in `slide_roles.py` (promo/intro `DECOR` patterns + `is_explicit_instr` rule bypass + multi-question run trim guard).
- **Recommended next pipeline enhancement:** For written rounds (10+ numbered questions before a single `"ANSWERS"` summary slide with numbered answers `1. ... 2. ...`), add a dedicated `parse_numbered_summary_answers()` splitter in `format_extractors.py` so written prelim rounds auto-split into 10 individual questions instead of 1 trimmed question.

### Issue #3: `TOPIC_IS_FORMAT_LABEL` (`89` HIGH, `83` Leaked) & `no_QshalaTag_row` (`33`)
- **What was fixed in DB:**
  - Re-tagged `TOPIC_IS_FORMAT_LABEL` (`Potpourri`/`POTPOURRI`) and missing-`QshalaTag` rows via `tag_questions_batched` (`remediate_bank.py --ai`), syncing `Question.topic` / `subtopic`.
- **Why pipeline produced it:**
  - `qshala_tagger._route()` accepted `subtopic_l2="Potpourri"` as `"confirmed"` with `fit="good"` when Gemini echoed the round label.
  - When `tag_questions_batched()` threw an exception in `pipeline.py`, the catch block rolled back without calling `park_untagged_for_review()`, leaving `33` rows with zero `QshalaTag` rows.
- **Pipeline implementation status:** **IMPLEMENTED** in [qshala_tagger.py](file:///c:/Users/aaksh/Downloads/qshala/backend/app/services/tagging/qshala_tagger.py) (`is_format_or_round_label` draft gate) and [pipeline.py](file:///c:/Users/aaksh/Downloads/qshala/backend/app/services/ingestion/pipeline.py) (`park_untagged_for_review` fallback).
- **Recommended next pipeline enhancement:** Re-tag the **`415` `TOPIC_GENERIC` (`"General Knowledge"`)** rows in a low-priority batch pass once Needs Review is cleared.

### Issue #4: Legacy `CONNECT_4`, `QA`, Missing `extraction` Blocks & Fake Stepped Clues (`49` + `20` + `22` + `7` Rows)
- **What was fixed in DB:**
  - Converted `QA` → `STANDARD_QA` (`22` rows) and `CONNECT_4` → `CONNECT` (`7` rows).
  - Rebuilt canonical `CONNECT` payloads (`items`, `text_hint`, `extraction`) for un-extracted connect questions.
  - Stripped fake `"Additional context clue"` / `"Direct giveaway clue"` entries (`20` `STEPPED_PLACEHOLDER_CLUE` rows) and held them for review.
  - Cleared `options = []` → `None` on non-MCQs (`30`), stripped MCQ `A.`/`B.` answer prefixes (`22`), and removed duplicate `answer_images` overlapping `question_images` (`15`).
- **Why pipeline produced it:**
  - Legacy fallback path in `question_extractor._infer_qtype_and_payload()` still emitted `CONNECT_4`, `SLIDE_QA`, and `LIST_IT`/`IMAGE_REVEAL` without `format_payload.extraction`.
  - `question_formats.build_format_payload()` hardcoded `"Additional context clue"` / `"Direct giveaway clue"` when `parse_stepped_clues()` failed.
- **Pipeline implementation status:** **IMPLEMENTED** in [question_extractor.py](file:///c:/Users/aaksh/Downloads/qshala/backend/app/services/ingestion/question_extractor.py) and [question_formats.py](file:///c:/Users/aaksh/Downloads/qshala/backend/app/services/ingestion/question_formats.py).

### Issue #5: Silent Zero-Question ZVQ Tournament Decks (`5` Decks, `517` Slides) & Missing Embeddings (`22`)
- **What was fixed in DB:**
  - Re-extracted all `5` zero-question ZVQ tournament decks directly from their stored PostgreSQL `Slide` rows (using the hardened `slide_roles` + `QuestionExtractor`), embedded, deduplicated, and tagged them.
  - Backfilled the `22` `NO_EMBEDDING` rows.
- **Why pipeline produced it:**
  - Those decks were ingested in Oct 2026 before structured/ZVQ extraction fixes; `pipeline.py` marked `processing_status = "COMPLETED"` with `question_count = 0` and no warning even when `slide_count >= 10`.
- **Pipeline implementation status:** **IMPLEMENTED** zero-question warning in [pipeline.py](file:///c:/Users/aaksh/Downloads/qshala/backend/app/services/ingestion/pipeline.py).
### Verification Results (Before vs. After `remediate_bank.py --apply`)

| Metric | Before | After |
| --- | ---: | ---: |
| Total questions | 6,218 | **6,230** (+20 ZVQ recovered, -8 junk soft-deleted to Trash `20261214093042bbcc`) |
| Trusted (live quizzes & bank) | 5,044 | **4,965** |
| **Leaked `HIGH` anomalies in Trusted** | **144** | **0 (100% eliminated)** |
| `rows_with_anomalies` | 974 | **785** |
| `rows_with_high` | 407 | **287** (all cleanly held in `Format & Answer Issues`) |
| `TOPIC_IS_FORMAT_LABEL` | 89 | **0** |
| `STEPPED_PLACEHOLDER_CLUE` | 20 | **0** |
| `NONCANONICAL_FORMAT` (`QA`) | 22 | **0** |
| `NO_EMBEDDING` | 22 | **0** |
| `PICTURE_OVERLAP` | 15 | **0** |
| `OPTIONS_EMPTY_NON_MCQ` | 30 | **0** |
| `ANSWER_MCQ_PREFIX` | 22 | **0** |
| `LEGACY_CONNECT_4` | 7 | **2** (missing clue images, held in `Format & Answer Issues`) |
| `Needs Review` split | 731 mixed | **487** Format & Answer Issues / **330** Topic Tag Review |

- **Recommended next pipeline enhancement:** Persist uploaded raw `.pptx` files in Cloudflare R2 for every deck upload (not only SharePoint/upload-queue batches) so any historical deck can be re-parsed cleanly from `Document.storage_path` even after container restarts.
