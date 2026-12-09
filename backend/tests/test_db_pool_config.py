import importlib
import os
import sys
from unittest.mock import MagicMock, patch


def _load_database_with_mocked_pg(extra_env=None):
    env = {
        "REQUIRE_POSTGRES": "1",
        "DATABASE_URL": "postgresql://user:pass@localhost:5432/qshala",
    }
    if extra_env:
        env.update(extra_env)

    captured = {}

    def fake_create_engine(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        eng = MagicMock()
        eng.dialect.name = "postgresql"
        return eng

    import backend.app.config as cfg

    with patch.dict(os.environ, env, clear=False):
        with (
            patch.object(cfg.settings, "DATABASE_URL", "postgresql://user:pass@localhost:5432/qshala"),
            patch.object(cfg.settings, "REQUIRE_POSTGRES", True),
            patch("sqlalchemy.create_engine", side_effect=fake_create_engine),
        ):
            if "backend.app.database" in sys.modules:
                importlib.reload(sys.modules["backend.app.database"])
            else:
                importlib.import_module("backend.app.database")

    return captured


def test_postgres_pool_defaults():
    captured = _load_database_with_mocked_pg()
    kwargs = captured["kwargs"]
    assert kwargs["pool_size"] == 20
    assert kwargs["max_overflow"] == 30
    assert kwargs["pool_timeout"] == 15


def test_postgres_pool_env_overrides():
    captured = _load_database_with_mocked_pg({"DB_POOL_SIZE": "3", "DB_MAX_OVERFLOW": "2"})
    kwargs = captured["kwargs"]
    assert kwargs["pool_size"] == 3
    assert kwargs["max_overflow"] == 2
    assert kwargs["pool_timeout"] == 15
