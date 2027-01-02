import json
import logging
import time
import os
import threading
from typing import List, Optional
from sqlalchemy import create_engine, TypeDecorator, Text
from sqlalchemy.orm import sessionmaker, declarative_base
from sqlalchemy.pool import NullPool
from backend.app.config import settings

logger = logging.getLogger(__name__)

# Check if using PostgreSQL and normalize URL scheme
raw_db_url = settings.DATABASE_URL
if raw_db_url.startswith("postgres://"):
    raw_db_url = raw_db_url.replace("postgres://", "postgresql://", 1)

is_postgres = raw_db_url.startswith("postgresql")

# Custom JSON-backed Vector type for SQLite and fallback
class VectorType(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, (list, tuple)):
            return json.dumps([float(x) for x in value])
        return str(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, str):
            try:
                return json.loads(value)
            except Exception:
                return []
        return value

# Try importing pgvector if postgres
PG_VECTOR_AVAILABLE = False
def build_pg_engine_kwargs(is_serverless: bool = False) -> dict:
    """Build SQLAlchemy create_engine kwargs for Postgres."""
    if is_serverless:
        return dict(echo=False, poolclass=NullPool)
    return dict(
        echo=False,
        pool_pre_ping=True,
        pool_recycle=280,
        pool_size=int(os.environ.get("DB_POOL_SIZE", "20")),
        max_overflow=int(os.environ.get("DB_MAX_OVERFLOW", "30")),
        pool_timeout=15,
    )


if is_postgres:
    try:
        from pgvector.sqlalchemy import Vector
        PG_VECTOR_AVAILABLE = True
    except (ImportError, Exception):
        logger.warning("pgvector package not loaded, using custom VectorType fallback")

def get_vector_column_type(dim: int = 768):
    if is_postgres and PG_VECTOR_AVAILABLE:
        try:
            from pgvector.sqlalchemy import Vector
            return Vector(dim)
        except Exception:
            return VectorType()
    return VectorType()

def _ensure_vector_index(engine) -> None:
    """Enables pgvector and creates an ANN index on questions.embedding.

    Search ranks every candidate by vector distance on this column, on every
    request. Without an index Postgres has to sequentially scan the whole
    table to do that -- fine for a handful of rows, but it gets slower (and
    pulls more into memory) as the question bank grows. HNSW is tried first
    (better recall, no retraining needed as data grows); if the pgvector
    version installed on the server is too old to support it, IVFFlat is used
    instead. Either way this is best-effort: if it fails (missing privileges,
    extension unavailable, etc.) dense search simply falls back to scoring
    candidates in Python, same as it always has.
    """
    if not (engine is not None and engine.dialect.name == "postgresql" and PG_VECTOR_AVAILABLE):
        return

    try:
        with engine.connect() as conn:
            existing_idx = conn.exec_driver_sql(
                "SELECT 1 FROM pg_indexes "
                "WHERE schemaname = current_schema() "
                "AND tablename = 'questions' "
                "AND indexname IN ('ix_questions_embedding_hnsw', 'ix_questions_embedding_ivfflat') "
                "LIMIT 1;"
            ).fetchone()
            if existing_idx:
                return
    except Exception as e:
        logger.debug(f"Vector index existence check skipped ({e})")

    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL lock_timeout = '2s';")
            conn.exec_driver_sql("SET LOCAL statement_timeout = '5s';")
            conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector;")
    except Exception as e:
        logger.warning(f"Could not enable the pgvector extension ({e}); dense search will fall back to in-app scoring.")
        return

    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL lock_timeout = '2s';")
            conn.exec_driver_sql("SET LOCAL statement_timeout = '10s';")
            conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_questions_embedding_hnsw "
                "ON questions USING hnsw (embedding vector_cosine_ops) "
                "WITH (m = 16, ef_construction = 64);"
            )
        logger.info("pgvector HNSW index ready on questions.embedding")
        return
    except Exception as e:
        logger.debug(f"HNSW index creation failed ({e}), trying IVFFlat instead.")

    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL lock_timeout = '2s';")
            conn.exec_driver_sql("SET LOCAL statement_timeout = '10s';")
            conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_questions_embedding_ivfflat "
                "ON questions USING ivfflat (embedding vector_cosine_ops) "
                "WITH (lists = 100);"
            )
        logger.info("pgvector IVFFlat index ready on questions.embedding")
    except Exception as e:
        logger.warning(f"Could not create a vector index on questions.embedding ({e}); dense search will fall back to in-app scoring.")

# Database engine with automatic fallback
_is_serverless = bool(os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"))
engine = None
def build_pg_engine_kwargs(is_serverless: bool = False) -> dict:
    """Build SQLAlchemy create_engine kwargs for Postgres."""
    if is_serverless:
        return dict(echo=False, poolclass=NullPool)
    return dict(
        echo=False,
        pool_pre_ping=True,
        pool_recycle=280,
        pool_size=int(os.environ.get("DB_POOL_SIZE", "20")),
        max_overflow=int(os.environ.get("DB_MAX_OVERFLOW", "30")),
        pool_timeout=15,
    )


if is_postgres:
    # Disable Postgres' idle-in-transaction killer for this app's connections. It is a backstop only:
    # the ingestion pipeline is structured so no transaction is ever held open across a slow AI stage
    # (see IngestionPipeline.run). NOTE: through Neon's pooled (-pooler) endpoint PgBouncer may ignore
    # or reject this startup option, so we never let it drop us to SQLite — if the option is refused we
    # retry the engine without it.
    # NOTE: Neon's pooled (-pooler) endpoint runs PgBouncer in transaction mode, which strictly
    # rejects startup options like idle_in_transaction_session_timeout. Attempting it causes psycopg
    # to fail sequentially across all resolved IPv6 and IPv4 addresses (6+ attempts), taking 5-15s
    # and causing Cloud Run startup TCP probes to fail with DEADLINE_EXCEEDED.
    # Therefore, skip startup options if connecting through a pooler.
    is_pooled = "-pooler" in raw_db_url or "neon.tech" in raw_db_url
    _pg_base = build_pg_engine_kwargs(_is_serverless)
    _pg_connect_args = (
        {"connect_timeout": 10}
        if is_pooled
        else {"connect_timeout": 10, "options": "-c idle_in_transaction_session_timeout=0"}
    )
    _attempts = (
        (_pg_connect_args,)
        if is_pooled
        else (_pg_connect_args, {"connect_timeout": 10})
    )
    for _idx, _attempt_args in enumerate(_attempts):
        _has_fallback = (_idx + 1) < len(_attempts)
        try:
            _kwargs = dict(_pg_base)
            if _attempt_args:
                _kwargs["connect_args"] = _attempt_args
            engine = create_engine(raw_db_url, **_kwargs)
            with engine.connect() as conn:
                pass
            if _attempt_args and "options" in _attempt_args:
                logger.info("PostgreSQL engine ready (idle-in-transaction timeout disabled)")
            else:
                logger.info("PostgreSQL engine ready (plain; startup option skipped or not accepted by endpoint)")
            break
        except Exception as exc:
            if engine is not None:
                try:
                    engine.dispose()
                except Exception:
                    pass
            engine = None
            if _has_fallback:
                logger.warning(f"PostgreSQL connect with idle-timeout option failed ({exc}); retrying without it")
                continue
            logger.warning(f"PostgreSQL connection failed ({exc}), falling back to SQLite")
            is_postgres = False

if engine is None:
    # About to use SQLite. On a deployed host this is a DATA-LOSS trap: the file lives on the
    # container's ephemeral disk and is wiped on every restart/sleep. Refuse to start if the operator
    # declared this environment must be persistent (REQUIRE_POSTGRES=1); otherwise run but warn loudly.
    if getattr(settings, "REQUIRE_POSTGRES", False) and not ((os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV")) and not os.environ.get("DATABASE_URL")):
        raise RuntimeError(
            "REQUIRE_POSTGRES is set but no PostgreSQL connection is available. "
            "DATABASE_URL is missing/empty or Neon was unreachable at startup, so the app would fall "
            "back to SQLite on an ephemeral disk and LOSE all data on the next restart. "
            "Set DATABASE_URL to your Neon connection string (…?sslmode=require) and redeploy."
        )
    from backend.app.config import default_db_url
    sqlite_url = raw_db_url if (raw_db_url and raw_db_url.startswith("sqlite")) else default_db_url
    connect_args = {"check_same_thread": False, "timeout": 30}
    engine = create_engine(sqlite_url, connect_args=connect_args, echo=False)
    logger.warning(
        "=" * 78 + "\n"
        "  DATA IS NOT PERSISTENT: running on SQLite (%s).\n"
        "  On Google Cloud Run/Render this file is deleted on restart or sleep — uploads will vanish.\n"
        "  Set DATABASE_URL (Neon) and REQUIRE_POSTGRES=1 for a persistent database.\n"
        + "=" * 78, sqlite_url)

# What database are we actually on? Read by the /health endpoint so the operator can verify
# persistence without guessing.
DB_BACKEND = "postgres" if is_postgres else "sqlite"
DB_PERSISTENT = is_postgres

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


from contextlib import contextmanager


@contextmanager
def short_session():
    """A short-lived DB session that commits on success, rolls back on error, and always closes.

    Use this for a bounded unit of DB work (insert a batch, run a query) — never hold one open
    across a slow AI/network call. Keeping sessions short is what prevents the idle-in-transaction
    connection drops that Neon enforces on long-running ingestion jobs.
    """
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

_schema_lock = threading.RLock()
_ensured_schema_keys: set[tuple[int, str]] = set()


def _expected_extra_columns(eng_is_postgres: bool) -> dict[str, list[tuple[str, str]]]:
    """Column additions introduced after initial table creation."""
    return {
        "held_decks": [
            ("last_rerun", "JSONB" if eng_is_postgres else "TEXT"),
        ],
        "questions": [
            ("content_hash", "VARCHAR(64)"),
            ("topics", "TEXT"),
            ("tags", "TEXT"),
            ("difficulty_score", "FLOAT DEFAULT 0.50"),
            ("cognitive_level", "VARCHAR(50) DEFAULT 'Recall / Remember'"),
            ("audience_suitability", "TEXT"),
            ("question_hook", "VARCHAR(50) DEFAULT 'DIRECT_TRIVIA'"),
            ("curiosity_score", "INTEGER DEFAULT 7"),
            ("temporal_nature", "VARCHAR(20) DEFAULT 'EVERGREEN'"),
            ("provenance_decks", "TEXT"),
            ("occurrence_count", "INTEGER DEFAULT 1"),
            ("round_number", "INTEGER"),
            ("image_refs", "TEXT DEFAULT '[]'"),
            ("question_images", "TEXT DEFAULT '[]'"),
            ("answer_images", "TEXT DEFAULT '[]'"),
            ("audio_refs", "TEXT DEFAULT '[]'"),
            ("question_audio", "TEXT DEFAULT '[]'"),
            ("answer_audio", "TEXT DEFAULT '[]'"),
            ("video_refs", "TEXT DEFAULT '[]'"),
            ("question_videos", "TEXT DEFAULT '[]'"),
            ("answer_videos", "TEXT DEFAULT '[]'"),
            ("visual_clues", "TEXT"),
            ("audio_transcript", "TEXT"),
            ("video_transcript", "TEXT"),
            ("raw_media_refs", "TEXT DEFAULT '[]'"),
            ("source_slide_range", "VARCHAR(50)"),
            ("duplicate_status", "VARCHAR(50) DEFAULT 'UNIQUE'"),
            ("duplicate_similarity", "FLOAT"),
            ("duplicate_of_id", "VARCHAR(36)"),
            ("format_payload", "JSON"),
            ("question_format", "VARCHAR(20) DEFAULT 'STANDARD_QA'"),
            ("format_data", "JSON"),
            ("embedding_model", "VARCHAR(64)"),
            ("play_mode", "VARCHAR(16)"),
            ("round_type", "VARCHAR(16)"),
            ("slot", "VARCHAR(10) NOT NULL DEFAULT 'LIVE'"),
            ("topic_label", "VARCHAR(100)"),
            ("format_needs_review", "BOOLEAN NOT NULL DEFAULT FALSE"),
            ("anomalies_json", "JSON"),
            ("guard_version", "VARCHAR(16)"),
        ],
        "slides": [
            ("layout_json", "JSON"),
        ],
        "ingestion_jobs": [
            ("batch_id", "VARCHAR(36)"),
            ("client_item_id", "VARCHAR(64)"),
            ("execution_name", "VARCHAR(255)"),
        ],
        "generated_questions": [
            ("image_refs", "TEXT DEFAULT '[]'"),
            ("question_images", "TEXT DEFAULT '[]'"),
            ("answer_images", "TEXT DEFAULT '[]'"),
            ("audio_refs", "TEXT DEFAULT '[]'"),
            ("question_audio", "TEXT DEFAULT '[]'"),
            ("answer_audio", "TEXT DEFAULT '[]'"),
            ("visual_clues", "TEXT"),
            ("format_payload", "JSON"),
        ],
        "quizzes": [
            ("quiz_format", "VARCHAR(50) DEFAULT 'TOURNAMENT_PRELIMS'"),
            ("audience_type", "VARCHAR(50) DEFAULT NULL"),
            ("grades", "TEXT DEFAULT '[]'"),
            ("age_range", "VARCHAR(50) DEFAULT NULL"),
            ("grade_min", "INTEGER DEFAULT NULL"),
            ("created_by_user_id", "VARCHAR(36) DEFAULT NULL"),
            ("created_by_name", "VARCHAR(255) DEFAULT NULL"),
            ("last_modified_by_user_id", "VARCHAR(36) DEFAULT NULL"),
            ("last_modified_by_name", "VARCHAR(255) DEFAULT NULL"),
            ("last_modified_at", "TIMESTAMP WITH TIME ZONE" if eng_is_postgres else "DATETIME"),
            ("grade_max", "INTEGER DEFAULT NULL"),
            ("tags", "TEXT"),
            ("personality", "VARCHAR(50) DEFAULT NULL"),
        ],
        "upload_batches": [
            ("last_seen_at", "TIMESTAMP WITH TIME ZONE" if eng_is_postgres else "DATETIME"),
            ("client_id", "VARCHAR(64)"),
        ],
        "documents": [
            ("blob_url", "TEXT"),
            ("source", "VARCHAR(50) DEFAULT 'MANUAL'"),
            ("sharepoint_file_id", "VARCHAR(255)"),
            ("cancel_requested", "BOOLEAN DEFAULT FALSE"),
            ("progress_detail", "JSON"),
            ("file_sha256", "VARCHAR(64)"),
            ("duplicate_report", "JSON"),
            ("uploaded_by_user_id", "VARCHAR(36) DEFAULT NULL"),
            ("uploaded_by_name", "VARCHAR(255) DEFAULT NULL"),
        ],
        "qshala_question_metadata": [
            ("round_number", "INTEGER"),
            ("question_in_round", "INTEGER"),
            ("city_name", "VARCHAR(100)"),
            ("deck_year", "INTEGER"),
            ("is_varsity", "BOOLEAN DEFAULT FALSE" if eng_is_postgres else "BOOLEAN DEFAULT 0"),
            ("relevant_year", "INTEGER"),
            ("geo_region", "VARCHAR(100)"),
            ("india_international", "VARCHAR(8)"),
            ("manual_fields", "TEXT"),
        ],
        "qshala_tags": [
            ("relevant_year", "INTEGER"),
            ("cached_tokens", "INTEGER"),
        ],
        "sharepoint_files": [
            ("sp_created_at", "TIMESTAMP WITH TIME ZONE" if eng_is_postgres else "DATETIME"),
            ("drive_id", "VARCHAR(255)"),
            ("folder_path", "TEXT"),
            ("quick_xor_hash", "VARCHAR(128)"),
            ("file_sha256", "VARCHAR(64)"),
            ("match_document_id", "VARCHAR(36)"),
            ("batch_id", "VARCHAR(36)"),
            ("selected_at", "TIMESTAMP WITH TIME ZONE" if eng_is_postgres else "DATETIME"),
            ("importer_user_id", "VARCHAR(36) DEFAULT NULL"),
            ("importer_name", "VARCHAR(255) DEFAULT NULL"),
        ],
    }


def _inspect_existing_schema(eng, eng_is_postgres: bool) -> tuple[set[str], dict[str, set[str]], dict[str, str]]:
    """Inspect existing tables and columns with read-only queries before issuing any DDL."""
    cols_by_table: dict[str, set[str]] = {}
    upload_session_types: dict[str, str] = {}
    with eng.connect() as conn:
        if eng_is_postgres:
            rows = conn.exec_driver_sql(
                "SELECT table_name, column_name, data_type "
                "FROM information_schema.columns "
                "WHERE table_schema = current_schema();"
            ).fetchall()
            for tbl_name, col_name, data_type in rows:
                cols_by_table.setdefault(tbl_name, set()).add(col_name)
                if tbl_name == "upload_sessions" and col_name in ("r2_upload_id", "raw_key"):
                    upload_session_types[col_name] = (data_type or "").lower()
            existing_tables = set(cols_by_table.keys())
        else:
            existing_tables = {
                row[0]
                for row in conn.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='table';"
                ).fetchall()
            }
            for tbl_name in existing_tables:
                safe_tbl = tbl_name.replace('"', '""')
                cols = conn.exec_driver_sql(f'PRAGMA table_info("{safe_tbl}");').fetchall()
                cols_by_table[tbl_name] = {col[1] for col in cols}
    return existing_tables, cols_by_table, upload_session_types


def _run_ddl_isolated(eng, sql_stmt: str, eng_is_postgres: bool, pg_statement_timeout: str = "5s") -> None:
    """Execute one DDL statement inside an isolated transaction so failures cannot poison later statements."""
    with eng.begin() as conn:
        if eng_is_postgres:
            conn.exec_driver_sql("SET LOCAL lock_timeout = '2s';")
            conn.exec_driver_sql(f"SET LOCAL statement_timeout = '{pg_statement_timeout}';")
        conn.exec_driver_sql(sql_stmt)


def inspect_schema_status(target_engine=None) -> dict:
    """Return read-only counts/lists of missing ORM tables and extra columns."""
    eng = target_engine or engine
    if eng is None:
        return {"missing_tables": [], "missing_columns": {}}
    import backend.app.models  # noqa: F401
    eng_is_postgres = eng.dialect.name == "postgresql"
    existing_tables, cols_by_table, _ = _inspect_existing_schema(eng, eng_is_postgres)
    expected_tables = set(Base.metadata.tables.keys()) | {"upload_sessions"}
    missing_tables = sorted(expected_tables - existing_tables)
    expected_cols = _expected_extra_columns(eng_is_postgres)
    missing_columns = {}
    for table_name, col_defs in expected_cols.items():
        if table_name not in existing_tables:
            continue
        existing_cols = cols_by_table.get(table_name, set())
        missing = [col_name for col_name, _ in col_defs if col_name not in existing_cols]
        if missing:
            missing_columns[table_name] = missing
    return {"missing_tables": missing_tables, "missing_columns": missing_columns}


def deck_reextract_repair_enabled() -> bool:
    """The deck re-extraction repair ADDS, REWRITES and DELETES questions, tags them by rules only and creates no
    embeddings. It runs only when someone asks for it with DECK_REEXTRACT_REPAIR=on: never by default, neither at
    startup nor from any scheduled job."""
    return (os.environ.get("DECK_REEXTRACT_REPAIR") or "").strip().lower() in ("1", "on", "true", "yes")


def startup_maintenance_mode(target_engine=None) -> str:
    """Whole-vault repair passes (legacy backfill, bilingual repair, specialised-question heal). Each one scans every
    question, so each start of a process that runs them costs a full read of the table over the network.
      'off'        (default on Cloud Run, service and Job): they do not run at startup.
      'background' they run in a thread after the app is already serving.
      'sync'       (default on a local SQLite database, so local dev and tests behave as before): they run before the app starts.
    A process outside Cloud Run that points at PostgreSQL (a laptop connected to the live database) also defaults to 'off'.
    Override with STARTUP_MAINTENANCE_MODE=sync|background|off. To run them once on Cloud Run (for example after
    importing old data), set STARTUP_MAINTENANCE_MODE=background for one deploy, then remove it."""
    v = (os.environ.get("STARTUP_MAINTENANCE_MODE") or "").strip().lower()
    if v in ("0", "false", "no", "none"):
        v = "off"
    if v in ("sync", "background", "off"):
        return v
    # A Cloud Run Job container sets CLOUD_RUN_JOB (not K_SERVICE); without this it would scan the vault on every run.
    if os.environ.get("K_SERVICE") or os.environ.get("CLOUD_RUN_JOB"):
        return "off"
    eng = target_engine or engine
    return "off" if eng is not None and eng.dialect.name == "postgresql" else "sync"


def _widen_held_deck_statuses(eng) -> None:
    """A table keeps the status list it was created with, so new statuses need the constraint replaced.

    Postgres: one statement, so the table is never without its check. SQLite (local files) cannot alter a constraint:
    the table is rebuilt in one transaction, with foreign keys off so dropping the old copy does not delete candidates.
    """
    from backend.app.models.held_deck import HELD_DECK_STATUSES, HELD_DECK_STATUS_CHECK, HeldDeck
    is_pg = eng.dialect.name == "postgresql"
    with eng.connect() as conn:
        current = conn.exec_driver_sql(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname = 'ck_held_decks_status' AND conrelid = 'held_decks'::regclass;" if is_pg else
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'held_decks';").scalar()
    if current and all(f"'{s}'" in current for s in HELD_DECK_STATUSES):
        return
    if is_pg:
        _run_ddl_isolated(eng, "ALTER TABLE held_decks DROP CONSTRAINT IF EXISTS ck_held_decks_status, "
                               f"ADD CONSTRAINT ck_held_decks_status CHECK ({HELD_DECK_STATUS_CHECK});", True)
        return
    from sqlalchemy.schema import CreateIndex, CreateTable
    table = HeldDeck.__table__
    create = str(CreateTable(table).compile(eng)).replace("CREATE TABLE held_decks", "CREATE TABLE held_decks_new", 1)
    raw = eng.raw_connection()
    try:
        raw.rollback()
        cur = raw.cursor()
        fk_on = cur.execute("PRAGMA foreign_keys").fetchone()[0]
        old_cols = [r[1] for r in cur.execute("PRAGMA table_info(held_decks)").fetchall()]
        cols = ", ".join(c.name for c in table.columns if c.name in old_cols)
        cur.execute("PRAGMA foreign_keys=OFF")
        try:
            cur.execute("BEGIN IMMEDIATE")
            cur.execute(create)
            cur.execute(f"INSERT INTO held_decks_new ({cols}) SELECT {cols} FROM held_decks")
            cur.execute("DROP TABLE held_decks")
            cur.execute("ALTER TABLE held_decks_new RENAME TO held_decks")
            for index in table.indexes:
                cur.execute(str(CreateIndex(index).compile(eng)))
            raw.commit()
        except Exception:
            raw.rollback()
            raise
        finally:
            cur.execute(f"PRAGMA foreign_keys={'ON' if fk_on else 'OFF'}")
    finally:
        raw.close()


def schema_is_ensured(target_engine=None) -> bool:
    eng = target_engine or engine
    return eng is not None and (id(eng), str(eng.url)) in _ensured_schema_keys


def run_startup_repairs(target_engine=None) -> None:
    """Legacy-row backfill and the idempotent bilingual/extraction repair. Both scan the whole vault, so on a database
    reached over a slow link they take a long time; callers decide whether to wait for them (see startup_maintenance_mode)."""
    eng = target_engine or engine
    if eng is None:
        return
    session_factory = (
        SessionLocal
        if eng is engine
        else sessionmaker(autocommit=False, autoflush=False, bind=eng)
    )
    try:
        from backend.app.services.deduplication.deduplicator import Deduplicator
        from backend.app.services.tagging.auto_tagger import AutoTagger
        from backend.app.services.tagging.difficulty_engine import DifficultyEngine
        from backend.app.models.question import Question

        _BACKFILL_BATCH = 200
        sess = session_factory()
        try:
            has_legacy = (
                sess.query(Question.id)
                .filter(Question.content_hash.is_(None))
                .limit(1)
                .first()
                is not None
            )
            if has_legacy:
                tagger = AutoTagger()
                diff_eng = DifficultyEngine()
                for _ in range(1000):
                    batch = (
                        sess.query(Question)
                        .filter(Question.content_hash.is_(None))
                        .limit(_BACKFILL_BATCH)
                        .all()
                    )
                    if not batch:
                        break
                    for q in batch:
                        q.content_hash = Deduplicator.compute_hash(q.question_text, q.answer)
                        t_data = tagger.tag_question(q.question_text, q.answer, q.explanation or "")
                        d_data = diff_eng.evaluate(q.question_text, q.answer, q.explanation or "")
                        q.topics = t_data["topics"]
                        q.tags = t_data["tags"]
                        q.question_hook = t_data["question_hook"]
                        q.curiosity_score = t_data["curiosity_score"]
                        q.temporal_nature = t_data["temporal_nature"]
                        q.difficulty = d_data["difficulty"]
                        q.difficulty_score = d_data["difficulty_score"]
                        q.cognitive_level = d_data["cognitive_level"]
                        q.audience_suitability = d_data["audience_suitability"]
                        q.provenance_decks = [{"document_id": q.document_id, "slide_id": q.slide_id}]
                        q.occurrence_count = 1
                    sess.commit()
        finally:
            sess.close()
    except Exception as be:
        logger.debug(f"Legacy backfill notice: {be}")

    # Repair pass for broken bilingual / Agastya-style deck extractions. Opt-in: see deck_reextract_repair_enabled.
    if not deck_reextract_repair_enabled():
        logger.info("Deck re-extraction repair skipped (set DECK_REEXTRACT_REPAIR=on to run it)")
        return
    try:
        from backend.app.services.ingestion.repair_bilingual import repair_broken_deck_extractions
        sess = session_factory()
        try:
            rep_summary = repair_broken_deck_extractions(sess)
            if rep_summary.get("repaired_docs") or (rep_summary.get("kannada_fallback") or {}).get("repaired"):
                logger.info(f"Bilingual/extraction auto-repair summary: {rep_summary}")
        finally:
            sess.close()
    except Exception as re_err:
        logger.debug(f"Bilingual repair notice: {re_err}")


def ensure_schema_columns(
    force: bool = False,
    target_engine=None,
    run_repairs: Optional[bool] = None,
) -> bool:
    """Safely ensures tables, vector index, extra columns, and startup repairs exist."""
    eng = target_engine or engine
    if eng is None:
        return True

    if run_repairs is None:
        run_repairs = not _is_serverless and startup_maintenance_mode(eng) == "sync"

    eng_is_postgres = eng.dialect.name == "postgresql"
    cache_key = (id(eng), str(eng.url))

    with _schema_lock:
        if not force and cache_key in _ensured_schema_keys:
            return True

        _t_schema = time.monotonic()
        try:
            # Create all tables that do not exist yet (including sharepoint and job tables)
            import backend.app.models  # noqa: F401

            existing_tables, cols_by_table, upload_session_types = _inspect_existing_schema(eng, eng_is_postgres)
            missing_orm_tables = set(Base.metadata.tables.keys()) - existing_tables
            if missing_orm_tables:
                Base.metadata.create_all(bind=eng)
                existing_tables, cols_by_table, upload_session_types = _inspect_existing_schema(eng, eng_is_postgres)

            if not _is_serverless and eng_is_postgres and PG_VECTOR_AVAILABLE:
                _ensure_vector_index(eng)

            # Ensure upload_sessions table exists only when absent (avoid unconditional DDL locks)
            if "upload_sessions" not in existing_tables:
                try:
                    ts_type = "TIMESTAMP WITH TIME ZONE" if eng_is_postgres else "DATETIME"
                    _run_ddl_isolated(
                        eng,
                        f"""
                        CREATE TABLE IF NOT EXISTS upload_sessions (
                            upload_id VARCHAR(64) PRIMARY KEY,
                            doc_id VARCHAR(64) NOT NULL,
                            raw_key TEXT NOT NULL,
                            r2_upload_id TEXT NOT NULL,
                            parts JSON,
                            total_bytes BIGINT DEFAULT 0,
                            filename VARCHAR(255) NOT NULL,
                            title VARCHAR(255),
                            year INTEGER,
                            batch_id VARCHAR(64),
                            client_item_id VARCHAR(64),
                            status VARCHAR(32) DEFAULT 'OPEN',
                            document_id VARCHAR(64),
                            created_at {ts_type},
                            updated_at {ts_type}
                        );
                        """,
                        eng_is_postgres,
                    )
                    _run_ddl_isolated(
                        eng,
                        "CREATE INDEX IF NOT EXISTS ix_upload_sessions_batch_id ON upload_sessions (batch_id);",
                        eng_is_postgres,
                    )
                    _run_ddl_isolated(
                        eng,
                        "CREATE INDEX IF NOT EXISTS ix_upload_sessions_status ON upload_sessions (status);",
                        eng_is_postgres,
                    )
                    existing_tables.add("upload_sessions")
                except Exception as e:
                    logger.debug(f"upload_sessions table creation notice: {e}")
            elif eng_is_postgres:
                for col_name in ("r2_upload_id", "raw_key"):
                    if upload_session_types.get(col_name) not in (None, "text"):
                        try:
                            _run_ddl_isolated(
                                eng,
                                f"ALTER TABLE upload_sessions ALTER COLUMN {col_name} TYPE TEXT;",
                                eng_is_postgres,
                            )
                        except Exception:
                            pass

            expected_cols = _expected_extra_columns(eng_is_postgres)
            for table_name, col_defs in expected_cols.items():
                if table_name not in existing_tables:
                    continue
                existing_cols = cols_by_table.get(table_name, set())
                for col_name, col_type in col_defs:
                    if col_name in existing_cols:
                        continue
                    try:
                        if eng_is_postgres:
                            stmt = f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS {col_name} {col_type};"
                        else:
                            stmt = f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type};"
                        _run_ddl_isolated(eng, stmt, eng_is_postgres)
                    except Exception:
                        pass  # column added concurrently or table altered concurrently

            if "held_decks" in existing_tables:
                try:
                    _widen_held_deck_statuses(eng)
                except Exception as e:
                    logger.error("held_decks status list not updated, Defer and Admit will fail: %s", type(e).__name__)

            # One-time backfill and deck auto-repair (whole-vault scans). Skipped on serverless request paths, and
            # deferred to a background thread on Cloud Run (see startup_maintenance_mode), so they never block startup.
            if run_repairs and "questions" in existing_tables:
                run_startup_repairs(eng)

            _ensured_schema_keys.add(cache_key)
            logger.info("[startup] schema check finished in %.1fs (repairs inline: %s)", time.monotonic() - _t_schema, bool(run_repairs))
            return True
        except Exception as e:
            logger.debug(f"Schema auto-check notice: {e}")
            return False


# Ensure schema columns are initialized immediately on non-Vercel runtimes
# (local, tests, Cloud Run); Vercel initializes lazily on first non-diagnostic request.
if not _is_serverless:
    try:
        ensure_schema_columns(run_repairs=startup_maintenance_mode() == "sync")
    except Exception as e:
        logger.warning(f"Database auto-migration notice: {e}")

def get_db():
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

