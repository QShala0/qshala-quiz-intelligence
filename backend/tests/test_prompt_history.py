"""Tests for personal per-user Prompt History isolation and CRUD endpoints."""
import os
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

os.environ["REQUIRE_POSTGRES"] = "0"
os.environ["DATABASE_URL"] = "sqlite:///:memory:"

from backend.app.database import Base, SessionLocal
from backend.app.main import app
from backend.app.models.auth import AuthUser
from backend.app.models.prompt_history import PromptHistory
from backend.app.services.auth.passwords import hash_password
from backend.app.services.auth.seeds import seed_auth
from backend.app.services.auth.sessions import SESSION_COOKIE_NAME, create_session
from backend.app.services.prompt_quiz import engine


_WORDS = "alpha bravo charlie delta echo foxtrot golf hotel india juliet".split()


def _sample_bank():
    return [
        {
            "id": f"q{i}",
            "question_text": f"Banking {_WORDS[i % 10]} question {i} about rbi",
            "answer": f"A{i}",
            "topic_l1": "Finance",
            "subtopic_l2": "Banks and Banking",
            "secondary_l2": [],
            "keywords": ["bank", "loan"],
            "difficulty_score": 0.5,
            "difficulty": "Medium",
            "tagged": True,
            "image_dependent": False,
        }
        for i in range(15)
    ]


@pytest.fixture(autouse=True)
def setup_db():
    db = SessionLocal()
    try:
        Base.metadata.create_all(bind=db.get_bind())
        seed_auth(db)
        db.query(PromptHistory).delete()
        db.commit()
    finally:
        db.close()
    yield
    db = SessionLocal()
    try:
        db.query(PromptHistory).delete()
        db.commit()
    finally:
        db.close()


def _make_user_cookie(email: str, username: str) -> tuple[str, str]:
    db = SessionLocal()
    try:
        user = db.query(AuthUser).filter(AuthUser.email == email).first()
        if not user:
            user = AuthUser(
                email=email,
                username=username,
                display_name=username.title(),
                team_id="QShala",
                role="member",
                status="active",
                provider="password",
                password_hash=hash_password("Pass1234!"),
                must_change_password=False,
            )
            db.add(user)
            db.commit()
            db.refresh(user)
        token, _ = create_session(db, user)
        return user.id, token
    finally:
        db.close()


def test_prompt_history_is_strictly_isolated_per_user():
    _, token_a = _make_user_cookie("history_a@qshala.com", "history_a")
    _, token_b = _make_user_cookie("history_b@qshala.com", "history_b")

    client_anon = TestClient(app)
    client_a = TestClient(app, cookies={SESSION_COOKIE_NAME: token_a}, headers={"Origin": "http://localhost:3000"})
    client_b = TestClient(app, cookies={SESSION_COOKIE_NAME: token_b}, headers={"Origin": "http://localhost:3000"})

    # Unauthenticated returns [] cleanly
    anon_res = client_anon.get("/api/v1/prompt-quiz/history")
    assert anon_res.status_code == 200
    assert anon_res.json() == {"items": []}

    with patch.object(engine, "_load_bank", lambda db, *a, **k: [dict(r) for r in _sample_bank()]), \
         patch("backend.app.config.settings.GEMINI_API_KEY", ""):
        res_a = client_a.post("/api/v1/prompt-quiz/draft", json={"prompt": "5 questions on banking"})
        assert res_a.status_code == 200

        # Duplicate consecutive prompt updates existing entry instead of duplicating
        res_a2 = client_a.post("/api/v1/prompt-quiz/draft", json={"prompt": "5 questions on banking"})
        assert res_a2.status_code == 200

        res_a3 = client_a.post("/api/v1/prompt-quiz/draft", json={"prompt": "10 questions on finance"})
        assert res_a3.status_code == 200

        res_b = client_b.post("/api/v1/prompt-quiz/draft", json={"prompt": "5 questions on rbi"})
        assert res_b.status_code == 200

    hist_a = client_a.get("/api/v1/prompt-quiz/history").json()["items"]
    hist_b = client_b.get("/api/v1/prompt-quiz/history").json()["items"]

    assert [item["prompt"] for item in hist_a] == [
        "10 questions on finance",
        "5 questions on banking",
    ]
    assert [item["prompt"] for item in hist_b] == ["5 questions on rbi"]
    assert all(item["engine_used"] == "local" for item in hist_a)

    # User B cannot delete User A's entry
    entry_a_id = hist_a[0]["id"]
    forbidden_del = client_b.delete(f"/api/v1/prompt-quiz/history/{entry_a_id}")
    assert forbidden_del.status_code == 404

    # User A can delete their own single entry
    ok_del = client_a.delete(f"/api/v1/prompt-quiz/history/{entry_a_id}")
    assert ok_del.status_code == 200
    assert [item["prompt"] for item in client_a.get("/api/v1/prompt-quiz/history").json()["items"]] == [
        "5 questions on banking"
    ]

    # User A clearing history does not affect User B
    clear_a = client_a.delete("/api/v1/prompt-quiz/history")
    assert clear_a.status_code == 200
    assert client_a.get("/api/v1/prompt-quiz/history").json()["items"] == []
    assert [item["prompt"] for item in client_b.get("/api/v1/prompt-quiz/history").json()["items"]] == [
        "5 questions on rbi"
    ]


def test_prompt_history_records_gemini_engine_when_configured():
    _, token_a = _make_user_cookie("history_gemini@qshala.com", "history_gemini")
    client_a = TestClient(app, cookies={SESSION_COOKIE_NAME: token_a}, headers={"Origin": "http://localhost:3000"})

    with patch.object(engine, "_load_bank", lambda db, *a, **k: [dict(r) for r in _sample_bank()]), \
         patch("backend.app.config.settings.GEMINI_API_KEY", "fake-gemini-key"):
        res = client_a.post("/api/v1/prompt-quiz/draft", json={"prompt": "5 questions on banking"})
        assert res.status_code == 200

    hist = client_a.get("/api/v1/prompt-quiz/history").json()["items"]
    assert len(hist) == 1
    assert hist[0]["engine_used"] == "gemini"
