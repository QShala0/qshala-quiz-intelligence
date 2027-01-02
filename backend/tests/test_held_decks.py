"""Tests for the Phase 1 Held Decks quarantine store, R2 pinning, migration 0020, and API endpoints."""
from __future__ import annotations

import hashlib
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from pptx import Presentation
from sqlalchemy import create_engine, inspect

from backend.app.database import Base, SessionLocal
from backend.app.main import app
from backend.app.models.auth import AuthUser
from backend.app.models.document import Document
from backend.app.models.held_deck import HeldDeck, HeldDeckCandidate
from backend.app.models.question import Question
from backend.app.models.question_meta import QuestionEditHistory
from backend.app.services.auth.seeds import seed_auth
from backend.app.services.auth.sessions import SESSION_COOKIE_NAME, create_session
from backend.app.services.held_decks_service import pin_deck_to_quarantine
from backend.app.services.storage import r2_storage


class _FakeR2Service:
    """In-memory mock matching CloudflareR2Service's quarantine/download interface."""

    def __init__(self) -> None:
        self.is_configured = True
        self.objects: Dict[str, bytes] = {}
        self.deleted_keys: list[str] = []

    def quarantine_key(self, source_sha256: str, filename: str) -> str:
        from backend.app.services.storage.r2_storage import CloudflareR2Service

        return CloudflareR2Service.quarantine_key(self, source_sha256, filename)

    def object_exists(self, key: str) -> bool:
        return key in self.objects

    def pin_quarantine_source(
        self,
        source_sha256: str,
        filename: str,
        *,
        file_path=None,
        data=None,
        source_r2_key=None,
    ) -> str:
        key = self.quarantine_key(source_sha256, filename)
        if key not in self.objects:
            if file_path is not None:
                self.objects[key] = Path(file_path).read_bytes()
            elif data is not None:
                self.objects[key] = bytes(data)
            elif source_r2_key:
                clean_src = source_r2_key.lstrip("/").replace("\\", "/")
                if clean_src not in self.objects:
                    raise FileNotFoundError(clean_src)
                self.objects[key] = self.objects[clean_src]
            else:
                raise ValueError("file_path, data, or source_r2_key required")
        return key

    def download(self, key_or_url: str) -> bytes:
        if key_or_url not in self.objects:
            raise FileNotFoundError(key_or_url)
        return self.objects[key_or_url]

    def download_to_file(self, key_or_url: str, dest_path) -> Path:
        raw = self.download(key_or_url)
        p = Path(dest_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
        return p

    def delete_object(self, key: str) -> None:
        self.deleted_keys.append(key)
        self.objects.pop(key, None)

    def delete(self, keys) -> None:
        self.deleted_keys.extend(keys)


def _make_synthetic_pptx_bytes() -> bytes:
    """Create a small invented quiz deck (.pptx) for quarantine/rerun tests."""
    prs = Presentation()
    blank = prs.slide_layouts[1]

    s1 = prs.slides.add_slide(blank)
    s1.shapes.title.text = "Q1. Which planet is closest to the Sun in our solar system?"
    s1.placeholders[1].text = "Which planet is closest to the Sun in our solar system?"

    s2 = prs.slides.add_slide(blank)
    s2.shapes.title.text = "Answer: Mercury"
    s2.placeholders[1].text = "The answer is Mercury."

    s3 = prs.slides.add_slide(blank)
    s3.shapes.title.text = "Q2. Which chemical element has the symbol Fe?"
    s3.placeholders[1].text = "Which chemical element has the symbol Fe?"

    s4 = prs.slides.add_slide(blank)
    s4.shapes.title.text = "Answer: Iron"
    s4.placeholders[1].text = "The answer is Iron."

    with tempfile.NamedTemporaryFile(suffix=".pptx", delete=False) as tf:
        tmp = tf.name
    try:
        prs.save(tmp)
        return Path(tmp).read_bytes()
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


@pytest.fixture(autouse=True)
def _clean_held_decks_and_seed_auth():
    def _cleanup():
        db = SessionLocal()
        try:
            Base.metadata.create_all(bind=db.get_bind())
            seed_auth(db)
            db.query(HeldDeckCandidate).delete()
            db.query(HeldDeck).delete()
            test_docs = (
                db.query(Document)
                .filter(
                    (Document.source == "QUARANTINE_SALVAGE")
                    | (Document.filename.in_(["legacy_null_sha.pptx", "other_null.pptx", "existing_hashed.pptx"]))
                )
                .all()
            )
            for td in test_docs:
                q_ids = [q.id for q in db.query(Question.id).filter(Question.document_id == td.id).all()]
                if q_ids:
                    db.query(QuestionEditHistory).filter(QuestionEditHistory.question_id.in_(q_ids)).delete(synchronize_session=False)
                    db.query(Question).filter(Question.id.in_(q_ids)).delete(synchronize_session=False)
                db.delete(td)
            db.commit()
        finally:
            db.close()

    _cleanup()
    yield
    _cleanup()


def _auth_cookies(role: str) -> Dict[str, str]:
    db = SessionLocal()
    try:
        user = db.query(AuthUser).filter(AuthUser.role == role, AuthUser.status == "active").first()
        assert user is not None
        raw_token, _ = create_session(db, user)
        return {SESSION_COOKIE_NAME: raw_token}
    finally:
        db.close()


def _create_sample_held_deck(
    *,
    filename: str = "sample_synthetic_quiz.pptx",
    sha256: str = "a" * 64,
    status: str = "held",
    held_at: datetime | None = None,
    quarantine_r2_key: str | None = None,
) -> tuple[str, str, str]:
    db = SessionLocal()
    try:
        hd = HeldDeck(
            id=str(uuid.uuid4()),
            filename=filename,
            source_sha256=sha256,
            quarantine_r2_key=quarantine_r2_key or f"quarantine/{sha256}/{filename}",
            parser_version="2026-12.2",
            gate_version="gate-v1",
            reason_code="BULK_FAULT",
            reason_text="45% or more extracted items failed structural checks.",
            slide_count=12,
            candidate_count=2,
            status=status,
            held_at=held_at or datetime.now(timezone.utc),
        )
        db.add(hd)
        db.flush()

        c_good = HeldDeckCandidate(
            id=str(uuid.uuid4()),
            held_deck_id=hd.id,
            position=0,
            slide_range="Slide 1-2",
            question_text="Which planet is closest to the Sun in our solar system?",
            answer_text="Mercury",
            payload={"question_format": "STANDARD_QA", "topic": "Science"},
            fault_codes=["LOW_CONFIDENCE_FORMAT"],
            salvageable=True,
        )
        c_bad = HeldDeckCandidate(
            id=str(uuid.uuid4()),
            held_deck_id=hd.id,
            position=1,
            slide_range="Slide 3-4",
            question_text="Identify the synthetic landmark shown here.",
            answer_text="",
            payload={"question_format": "STANDARD_QA", "anomalies": ["BLANK_ANSWER"]},
            fault_codes=["BLANK_ANSWER"],
            salvageable=False,
        )
        db.add(c_good)
        db.add(c_bad)
        db.commit()
        return hd.id, c_good.id, c_bad.id
    finally:
        db.close()


def test_alembic_0020_runs_clean_from_empty_and_current_schema_copy(tmp_path):
    """Migration 0020 applies cleanly both on an empty schema and on a 0019-stamped schema copy."""
    backend_dir = Path(__file__).resolve().parents[1]
    alembic_ini = backend_dir / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    assert "0020_held_decks_store" in [rev.revision for rev in script.walk_revisions()]

    # Case 1: Fresh empty database -> upgrade only 0020 directly via migration module
    empty_db = tmp_path / "empty.db"
    eng_empty = create_engine(f"sqlite:///{empty_db.as_posix()}")
    # Minimal questions FK target + alembic upgrade to 0020 from 0019
    Base.metadata.create_all(bind=eng_empty, tables=[Document.__table__, Question.__table__])
    with eng_empty.begin() as conn:
        cfg_empty = Config(str(alembic_ini))
        cfg_empty.attributes["connection"] = conn
        from alembic.runtime.migration import MigrationContext
        from alembic.operations import Operations
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "m0020",
            Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0020_held_decks_store.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()
            insp = inspect(conn)
            assert "held_decks" in insp.get_table_names()
            assert "held_deck_candidates" in insp.get_table_names()
            mod.downgrade()
            insp_after = inspect(conn)
            assert "held_decks" not in insp_after.get_table_names()
            assert "held_deck_candidates" not in insp_after.get_table_names()
            mod.upgrade()
    eng_empty.dispose()

    # Case 2: Current 0019 schema copy (all existing tables EXCEPT held_decks/held_deck_candidates)
    copy_db = tmp_path / "schema_0019.db"
    eng_copy = create_engine(f"sqlite:///{copy_db.as_posix()}")
    pre_tables = [t for name, t in Base.metadata.tables.items() if name not in ("held_decks", "held_deck_candidates")]
    Base.metadata.create_all(bind=eng_copy, tables=pre_tables)
    q_cols_before = {c["name"] for c in inspect(eng_copy).get_columns("questions")}
    d_cols_before = {c["name"] for c in inspect(eng_copy).get_columns("documents")}
    with eng_copy.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()
    insp_copy = inspect(eng_copy)
    assert "held_decks" in insp_copy.get_table_names()
    assert "held_deck_candidates" in insp_copy.get_table_names()
    assert {c["name"] for c in insp_copy.get_columns("questions")} == q_cols_before
    assert {c["name"] for c in insp_copy.get_columns("documents")} == d_cols_before
    eng_copy.dispose()

    # Verify Postgres DDL emits JSONB for payload and TEXT[] for fault_codes
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateTable

    pg_ddl = str(CreateTable(HeldDeckCandidate.__table__).compile(dialect=postgresql.dialect()))
    assert "JSONB" in pg_ddl
    assert "TEXT[]" in pg_ddl


def test_pin_source_to_quarantine_prefix_by_sha256():
    fake_r2 = _FakeR2Service()
    payload = b"synthetic-pptx-bytes"
    sha = hashlib.sha256(payload).hexdigest()

    key1 = pin_deck_to_quarantine(sha, "../unsafe path/Quarterly Quiz.pptx", data=payload, r2=fake_r2)
    key2 = pin_deck_to_quarantine(sha, "../unsafe path/Quarterly Quiz.pptx", data=payload, r2=fake_r2)

    assert key1 == key2
    assert key1.startswith(f"quarantine/{sha}/")
    assert ".." not in key1
    assert fake_r2.objects[key1] == payload


def test_pin_quarantine_source_copies_from_r2_key_when_no_local_file():
    from backend.app.services.storage.r2_storage import CloudflareR2Service

    payload = b"worker-raw-upload-bytes"
    sha = hashlib.sha256(payload).hexdigest()
    raw_key = "raw-uploads/doc-worker-1.pptx"

    fake_r2 = _FakeR2Service()
    fake_r2.objects[raw_key] = payload
    pinned = pin_deck_to_quarantine(sha, "Worker Deck.pptx", source_r2_key=raw_key, r2=fake_r2)
    assert pinned == f"quarantine/{sha}/Worker_Deck.pptx"
    assert fake_r2.objects[pinned] == payload

    class _FakeBotoClient:
        def __init__(self):
            self.existing = {raw_key}
            self.copied = []

        def head_object(self, *, Bucket, Key):
            if Key not in self.existing:
                raise RuntimeError("NoSuchKey")
            return {"ContentLength": len(payload)}

        def copy_object(self, *, Bucket, CopySource, Key):
            self.copied.append((Bucket, CopySource, Key))
            self.existing.add(Key)

    svc = CloudflareR2Service.__new__(CloudflareR2Service)
    svc.bucket_name = "test-bucket"
    svc.is_configured = True
    svc._client = _FakeBotoClient()

    copied_key = svc.pin_quarantine_source(sha, "Worker Deck.pptx", source_r2_key=raw_key)
    assert copied_key == f"quarantine/{sha}/Worker_Deck.pptx"
    assert svc._client.copied == [
        (
            "test-bucket",
            {"Bucket": "test-bucket", "Key": raw_key},
            f"quarantine/{sha}/Worker_Deck.pptx",
        )
    ]


def test_held_decks_auth_and_list_filter_order():
    now = datetime.now(timezone.utc)
    id_old, _, _ = _create_sample_held_deck(filename="older.pptx", sha256="1" * 64, held_at=now - timedelta(days=2))
    id_new, _, _ = _create_sample_held_deck(filename="newer.pptx", sha256="2" * 64, held_at=now)
    id_shadow, _, _ = _create_sample_held_deck(filename="shadow_one.pptx", sha256="3" * 64, status="shadow", held_at=now + timedelta(minutes=1))

    anon = TestClient(app)
    assert anon.get("/held-decks").status_code == 401
    assert anon.get(f"/held-decks/{id_new}").status_code == 401

    member_cookies = _auth_cookies("member")
    member = TestClient(app, cookies=member_cookies)

    res_default = member.get("/held-decks")
    assert res_default.status_code == 200
    assert [row["id"] for row in res_default.json()] == [id_new, id_old]

    res_held = member.get("/held-decks?status=held")
    assert res_held.status_code == 200
    assert [r["id"] for r in res_held.json()] == [id_new, id_old]

    res_shadow = member.get("/held-decks?status=shadow")
    assert res_shadow.status_code == 200
    assert [r["id"] for r in res_shadow.json()] == [id_shadow]

    res_counts = member.get("/held-decks/counts")
    assert res_counts.status_code == 200
    assert res_counts.json()["held_decks_count"] == 2

    res_detail = member.get(f"/held-decks/{id_new}")
    assert res_detail.status_code == 200
    assert len(res_detail.json()["candidates"]) == 2

    # Member cannot invoke admin writes
    headers = {"Origin": "http://testserver"}
    assert member.post(f"/held-decks/{id_new}/rerun", headers=headers).status_code == 403
    assert member.delete(f"/held-decks/{id_new}", headers=headers).status_code == 403


def test_salvage_rejects_unsalvageable_with_422_naming_candidates():
    deck_id, c_good_id, c_bad_id = _create_sample_held_deck(sha256="b" * 64)
    admin = TestClient(app, cookies=_auth_cookies("admin"))
    headers = {"Origin": "http://testserver"}

    res = admin.post(
        f"/held-decks/{deck_id}/salvage",
        json={"candidate_ids": [c_good_id, c_bad_id], "reason": "Manually checked stem"},
        headers=headers,
    )
    assert res.status_code == 422
    assert c_bad_id in res.json()["detail"]

    db = SessionLocal()
    try:
        hd = db.query(HeldDeck).filter(HeldDeck.id == deck_id).first()
        assert hd is not None
        assert hd.status == "held"
        assert hd.document_id is None
    finally:
        db.close()


def test_salvage_writes_question_creates_document_and_preserves_provenance_decks():
    sha = "c" * 64
    deck_id, c_good_id, _ = _create_sample_held_deck(filename="salvage_deck.pptx", sha256=sha)
    admin = TestClient(app, cookies=_auth_cookies("admin"))
    headers = {"Origin": "http://testserver"}

    # Ensure a pre-existing Document with NULL file_sha256 is NOT matched/reused
    db = SessionLocal()
    try:
        null_doc = Document(
            id=str(uuid.uuid4()),
            filename="legacy_null_sha.pptx",
            title="Legacy Null SHA",
            file_type="pptx",
            storage_path="legacy/null.pptx",
            source="MANUAL",
            file_sha256=None,
            processing_status="COMPLETED",
        )
        db.add(null_doc)
        db.commit()
        null_doc_id = null_doc.id
    finally:
        db.close()

    res = admin.post(
        f"/held-decks/{deck_id}/salvage",
        json={"candidate_ids": [c_good_id], "reason": "Approved single clean item"},
        headers=headers,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["salvaged_count"] == 1
    assert body["document_id"] != null_doc_id
    assert body["status"] == "resolved_salvaged"
    assert body["document_question_count"] == 1
    assert body["held_candidate_count"] == 2
    q_id = body["question_ids"][0]

    db = SessionLocal()
    try:
        doc = db.query(Document).filter(Document.id == body["document_id"]).first()
        assert doc is not None
        assert doc.source == "QUARANTINE_SALVAGE"
        assert doc.file_sha256 == sha
        assert doc.question_count == 1

        q = db.query(Question).filter(Question.id == q_id).first()
        assert q is not None
        assert q.format_needs_review is True
        # provenance_decks keeps clean {document_id, slide_id} entries only (no overloading)
        assert q.provenance_decks == [{"document_id": doc.id, "slide_id": None}]
        assert "SALVAGE_OVERRIDE" not in (q.anomalies_json or [])

        hist = (
            db.query(QuestionEditHistory)
            .filter(QuestionEditHistory.question_id == q.id, QuestionEditHistory.kind == "SALVAGE")
            .first()
        )
        assert hist is not None
        assert hist.field == "salvage"
        assert hist.old_value is None
        assert hist.new_value == "Approved single clean item"

        cand = db.query(HeldDeckCandidate).filter(HeldDeckCandidate.id == c_good_id).first()
        assert cand is not None and cand.salvaged_question_id == q.id
    finally:
        db.close()

    # Check Documents API & Stats API expose held_candidate_count cleanly (Step 3a)
    docs_res = admin.get("/api/v1/documents")
    assert docs_res.status_code == 200
    matched_docs = [d for d in docs_res.json() if d["id"] == body["document_id"]]
    assert matched_docs and matched_docs[0]["held_candidate_count"] == 2


def test_salvage_null_sha256_never_matches_null_sha256_document():
    """Guard against matching NULL source_sha256 to existing NULL file_sha256 documents."""
    db = SessionLocal()
    try:
        null_doc = Document(
            id=str(uuid.uuid4()),
            filename="other_null.pptx",
            title="Other Null",
            file_type="pptx",
            storage_path="legacy/other.pptx",
            source="MANUAL",
            file_sha256=None,
            processing_status="COMPLETED",
        )
        db.add(null_doc)
        db.commit()
        null_doc_id = null_doc.id
    finally:
        db.close()

    deck_id, c_good_id, _ = _create_sample_held_deck(filename="unhashed.pptx", sha256="")
    admin = TestClient(app, cookies=_auth_cookies("admin"))
    res = admin.post(
        f"/held-decks/{deck_id}/salvage",
        json={"candidate_ids": [c_good_id], "reason": "Manual check"},
        headers={"Origin": "http://testserver"},
    )
    assert res.status_code == 200
    assert res.json()["document_id"] != null_doc_id


def test_salvage_reuses_matching_nonnull_sha256_document():
    """Matching non-null file_sha256 reuses the existing Document rather than duplicating it."""
    sha = "d" * 64
    db = SessionLocal()
    try:
        existing_doc = Document(
            id=str(uuid.uuid4()),
            filename="existing_hashed.pptx",
            title="Existing Hashed",
            file_type="pptx",
            storage_path="raw-uploads/existing.pptx",
            source="MANUAL",
            file_sha256=sha,
            question_count=0,
            processing_status="COMPLETED",
        )
        db.add(existing_doc)
        db.commit()
        existing_doc_id = existing_doc.id
    finally:
        db.close()

    deck_id, c_good_id, _ = _create_sample_held_deck(filename="existing_hashed.pptx", sha256=sha)
    admin = TestClient(app, cookies=_auth_cookies("admin"))
    res = admin.post(
        f"/held-decks/{deck_id}/salvage",
        json={"candidate_ids": [c_good_id], "reason": "Reuse matched SHA deck"},
        headers={"Origin": "http://testserver"},
    )
    assert res.status_code == 200
    assert res.json()["document_id"] == existing_doc_id
    assert res.json()["document_question_count"] == 1


def test_soft_delete_keeps_row_and_pinned_r2_object(monkeypatch):
    fake_r2 = _FakeR2Service()
    payload = _make_synthetic_pptx_bytes()
    sha = hashlib.sha256(payload).hexdigest()
    key = fake_r2.pin_quarantine_source(sha, "soft_delete_quiz.pptx", data=payload)
    monkeypatch.setattr(r2_storage, "get_r2_service", lambda: fake_r2)

    deck_id, c_good_id, _ = _create_sample_held_deck(
        filename="soft_delete_quiz.pptx",
        sha256=sha,
        quarantine_r2_key=key,
    )
    admin = TestClient(app, cookies=_auth_cookies("admin"))
    headers = {"Origin": "http://testserver"}

    res = admin.delete(f"/held-decks/{deck_id}?reason=Duplicate%20deck", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "resolved_deleted"
    assert body["quarantine_r2_key"] == key
    assert fake_r2.deleted_keys == []
    assert key in fake_r2.objects

    db = SessionLocal()
    try:
        hd = db.query(HeldDeck).filter(HeldDeck.id == deck_id).first()
        assert hd is not None
        assert hd.status == "resolved_deleted"
        assert hd.resolution == "Duplicate deck"
        assert db.query(HeldDeckCandidate).filter(HeldDeckCandidate.id == c_good_id).first() is not None
    finally:
        db.close()


def test_rerun_held_deck_downloads_quarantine_and_returns_diff(monkeypatch):
    fake_r2 = _FakeR2Service()
    pptx_bytes = _make_synthetic_pptx_bytes()
    sha = hashlib.sha256(pptx_bytes).hexdigest()
    key = fake_r2.pin_quarantine_source(sha, "rerun_quiz.pptx", data=pptx_bytes)
    monkeypatch.setattr("backend.app.services.held_decks_service.get_r2_service", lambda: fake_r2)

    deck_id, _, _ = _create_sample_held_deck(
        filename="rerun_quiz.pptx",
        sha256=sha,
        quarantine_r2_key=key,
    )
    admin = TestClient(app, cookies=_auth_cookies("admin"))
    q_before = SessionLocal()
    try:
        count_before = q_before.query(Question).count()
    finally:
        q_before.close()

    res = admin.post(f"/held-decks/{deck_id}/rerun", headers={"Origin": "http://testserver"})
    assert res.status_code == 200
    data = res.json()
    assert data["held_deck_id"] == deck_id
    assert data["now_clean"] >= 1
    assert data["now_clean"] + data["still_failing"] + data["changed_unmatched"] >= 2

    q_after = SessionLocal()
    try:
        assert q_after.query(Question).count() == count_before
    finally:
        q_after.close()


def test_rerun_unmatched_text_and_slide_range_goes_to_changed_unmatched_bucket(monkeypatch):
    """Condition 2: candidate whose text and slide_range both fail to match lands in changed_unmatched."""
    fake_r2 = _FakeR2Service()
    pptx_bytes = _make_synthetic_pptx_bytes()
    sha = hashlib.sha256(pptx_bytes).hexdigest()
    key = fake_r2.pin_quarantine_source(sha, "changed_layout.pptx", data=pptx_bytes)
    monkeypatch.setattr("backend.app.services.held_decks_service.get_r2_service", lambda: fake_r2)

    db = SessionLocal()
    try:
        hd = HeldDeck(
            id=str(uuid.uuid4()),
            filename="changed_layout.pptx",
            source_sha256=sha,
            quarantine_r2_key=key,
            parser_version="2026-12.1",
            gate_version="gate-v1",
            reason_code="BULK_FAULT",
            reason_text="Held before parser fix.",
            slide_count=4,
            candidate_count=1,
            status="held",
            held_at=datetime.now(timezone.utc),
        )
        db.add(hd)
        db.flush()
        # Neither stem/answer nor slide_range ("Slide 99-100") matches anything in _make_synthetic_pptx_bytes()
        cand = HeldDeckCandidate(
            id=str(uuid.uuid4()),
            held_deck_id=hd.id,
            position=0,
            slide_range="Slide 99-100",
            question_text="Legacy garbled text before splitter fix",
            answer_text="Legacy garbled answer",
            payload={"question_format": "STANDARD_QA"},
            fault_codes=["LOW_CONFIDENCE_FORMAT"],
            salvageable=True,
        )
        db.add(cand)
        db.commit()
        deck_id = hd.id
        cand_id = cand.id
    finally:
        db.close()

    admin = TestClient(app, cookies=_auth_cookies("admin"))
    res = admin.post(f"/held-decks/{deck_id}/rerun", headers={"Origin": "http://testserver"})
    assert res.status_code == 200
    data = res.json()
    assert data["changed_unmatched"] == 1
    assert data["still_failing"] == 0
    matched_items = [it for it in data["items"] if it["candidate_id"] == cand_id]
    assert len(matched_items) == 1
    assert matched_items[0]["bucket"] == "changed_unmatched"


def test_shadow_held_deck_blocks_rerun_salvage_and_delete_with_409():
    """Shadow rows record ingest-time observations for decks already in `questions`; edits return 409."""
    db = SessionLocal()
    try:
        hd = HeldDeck(
            id=str(uuid.uuid4()),
            filename="shadow_quiz.pptx",
            source_sha256="a" * 64,
            quarantine_r2_key=None,
            parser_version="2026-12.2",
            gate_version="shadow-v1",
            reason_code="YIELD_GAP",
            reason_text="Shadow observation: yield gap.",
            slide_count=15,
            candidate_count=1,
            status="shadow",
            held_at=datetime.now(timezone.utc),
        )
        db.add(hd)
        db.flush()
        cand = HeldDeckCandidate(
            id=str(uuid.uuid4()),
            held_deck_id=hd.id,
            position=0,
            slide_range="Slide 1-2",
            question_text="Synthetic shadow question?",
            answer_text="Synthetic shadow answer",
            payload={"question_format": "STANDARD_QA"},
            fault_codes=[],
            salvageable=True,
        )
        db.add(cand)
        db.commit()
        deck_id = hd.id
        cand_id = cand.id
    finally:
        db.close()

    admin = TestClient(app, cookies=_auth_cookies("admin"))
    hdrs = {"Origin": "http://testserver"}

    rerun_res = admin.post(f"/held-decks/{deck_id}/rerun", headers=hdrs)
    assert rerun_res.status_code == 409

    salvage_res = admin.post(
        f"/held-decks/{deck_id}/salvage",
        json={"candidate_ids": [cand_id], "reason": "Should be blocked on shadow row"},
        headers=hdrs,
    )
    assert salvage_res.status_code == 409

    del_res = admin.delete(f"/held-decks/{deck_id}", headers=hdrs)
    assert del_res.status_code == 409

    verify = SessionLocal()
    try:
        row = verify.query(HeldDeck).filter(HeldDeck.id == deck_id).first()
        assert row is not None
        assert row.status == "shadow"
    finally:
        verify.close()


def test_shadow_row_excluded_from_default_list_and_counts():
    """Shadow rows are not holds: never appear in default GET /held-decks and never increment counts."""
    member = TestClient(app, cookies=_auth_cookies("member"))
    before_counts = member.get("/held-decks/counts")
    assert before_counts.status_code == 200
    base_count = before_counts.json()["held_decks_count"]

    shadow_id, _, _ = _create_sample_held_deck(
        filename="shadow_hidden.pptx",
        sha256="9" * 64,
        status="shadow",
    )

    default_list = member.get("/held-decks")
    assert default_list.status_code == 200
    assert shadow_id not in [r["id"] for r in default_list.json()]

    shadow_list = member.get("/held-decks?status=shadow")
    assert shadow_list.status_code == 200
    assert shadow_id in [r["id"] for r in shadow_list.json()]

    after_counts = member.get("/held-decks/counts")
    assert after_counts.status_code == 200
    assert after_counts.json()["held_decks_count"] == base_count
