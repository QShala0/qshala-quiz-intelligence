import os
from unittest.mock import patch

from backend.app.database import build_pg_engine_kwargs


def test_postgres_pool_defaults():
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("DB_POOL_SIZE", None)
        os.environ.pop("DB_MAX_OVERFLOW", None)
        kwargs = build_pg_engine_kwargs(is_serverless=False)
    assert kwargs["pool_size"] == 20
    assert kwargs["max_overflow"] == 30
    assert kwargs["pool_timeout"] == 15


def test_postgres_pool_env_overrides():
    with patch.dict(os.environ, {"DB_POOL_SIZE": "3", "DB_MAX_OVERFLOW": "2"}, clear=False):
        kwargs = build_pg_engine_kwargs(is_serverless=False)
    assert kwargs["pool_size"] == 3
    assert kwargs["max_overflow"] == 2
    assert kwargs["pool_timeout"] == 15
