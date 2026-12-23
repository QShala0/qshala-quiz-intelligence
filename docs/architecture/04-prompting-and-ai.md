# 04 — Prompting, Generation & Tagging

## 1. AI Provider Abstraction (`backend/app/services/ai/`)

All LLM and embedding calls go through a swappable provider layer (`factory.py`, `base.py`):
- **`gemini_provider.py`**: Primary production provider. Supports `generate_json_schema()` for enum-constrained structured JSON outputs, per-call model overrides, and thinking config (`thinking_level` for 3.x models, `thinking_budget` for 2.5 models).
- **`openai_provider.py`**: Optional OpenAI provider.
- **`local_provider.py`**: Deterministic offline/mock provider for zero-cost local development and CI tests.
- **`usage_cost.py`**: Records measured token usage from provider metadata into the `cost_*` ledger tables (fail-safe, off the request path).

---

## 2. Prompt-to-Quiz Engine (`backend/app/services/prompt_quiz/`)

When a user enters a natural-language prompt to build a quiz, `engine.py` orchestrates:

```mermaid
flowchart LR
    Prompt["User Prompt"] --> Interp["interpreter_llm.py (Parse intent, topic, count, formats)"]
    Interp --> Intent["intent_engine.py & audience.py"]
    Intent --> Ret["retrieval.py (Fetch bank candidates, exclude format_needs_review)"]
    Ret --> Curate["curator_llm.py & format_mix.py (Select & balance quiz)"]
    Curate --> Check["honesty.py & fulfillment.py (Verify constraints & report gaps)"]
```

- **Circuit Breaker (`llm_breaker.py`)**: Protects against cascading LLM failures/timeouts.
- **Bank Caching**: `PROMPT_QUIZ_BANK_TTL_S` (default `10`s) caches the question bank snapshot between requests.
- **Quality Gate**: `engine.py` automatically excludes questions flagged `format_needs_review`.

---

## 3. Classic Quiz Generator & 7-Stage Validation

- **Generator (`backend/app/services/generator/quiz_generator.py`)**: Supports 4 modes — **NEW** (grounded in historical facts), **REMIX** (fresh perspective/clues on existing facts), **HISTORICAL** (curated tournament questions), and **SIMILAR** (mirrors cognitive style of exemplars).
- **7-Stage Validation (`backend/app/services/validation/`)**: Checks Answer Consistency, Factual Grounding (`MIN_GROUNDING_SCORE=0.70`), Grade Suitability, Vector Duplicate Detection (`DUPLICATE_SIMILARITY_THRESHOLD=0.85`), Internal Consistency (4 distinct options), Difficulty Alignment, and Source Provenance.

---

## 4. QShala Domain Tagger v4 (`backend/app/services/tagging/`)

Built for business/finance/brand/Indian-context quizzes using **Taxonomy v4** (`qshala_taxonomy_v4.json`, 8 L1 / 38 L2 categories):
1. **Deterministic Rules (`qshala_rules.py`)**: Free local signals — city dictionary, brand hints, year patterns (`TIME_SENSITIVE` overrides LLM shelf life), and image-dependence checks.
2. **Duplicate Inheritance**: Inherits existing human-confirmed tags on identical question text.
3. **Answer-Led Tagging (`TAG_ANSWER_LED_ENABLED=true`)**: For visual formats (`CONNECT`, `IMAGE_REVEAL`, generic prompts), tags from the **answer** rather than boilerplate question text.
4. **LLM Call (`qshala_tagger.py`)**: Uses `QSHALA_TAGGER_MODEL` (default `gemini-3.5-flash-lite`) with `generate_json_schema()`.
5. **Routing**: Outputs `confirmed` or `draft` (for human review). Human overrides are never overwritten by automated runs.
