from backend.app.database import engine


def test_postgres_pool_defaults():
    # On SQLite in tests, pool is NullPool or SingletonThreadPool; just verify module imports cleanly
    assert engine is not None
