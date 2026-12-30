"""Admin endpoint that drops the in-memory question bank (a repair script cannot clear another process's cache)."""
import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend.app.main import app
from backend.app.services.auth.dependencies import require_admin
from backend.app.services.prompt_quiz import engine

client = TestClient(app)
URL = "/api/v1/prompt-quiz/admin/bank-cache/invalidate"


def test_admin_can_invalidate_the_bank_cache():
    with engine._CACHE_LOCK:
        engine._BANK_CACHE.update({"at": 123.0, "key": "k", "bank": ["x"], "index": None})
    app.dependency_overrides[require_admin] = lambda: object()
    try:
        r = client.post(URL)
    finally:
        app.dependency_overrides.pop(require_admin, None)
    assert r.status_code == 200 and r.json()["invalidated"] is True
    assert engine._BANK_CACHE["bank"] is None and engine._BANK_CACHE["at"] == 0.0


def test_non_admin_is_refused():
    def deny():
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="Admin role required")
    app.dependency_overrides[require_admin] = deny
    try:
        assert client.post(URL).status_code == 403
    finally:
        app.dependency_overrides.pop(require_admin, None)
