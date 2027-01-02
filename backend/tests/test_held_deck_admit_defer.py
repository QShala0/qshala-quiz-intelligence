"""Admit, Defer and the saved re-run: the ways out of a hold added on top of Salvage and Discard."""
from __future__ import annotations

import hashlib
import importlib.util
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from backend.app.database import Base, SessionLocal
from backend.app.main import app
from backend.app.models.document import Document
from backend.app.models.held_deck import HELD_DECK_STATUSES, HeldDeck, HeldDeckCandidate
from backend.app.models.question import Question
from backend.app.models.question_meta import QuestionEditHistory
from backend.app.services import held_decks_service as svc
from backend.app.services.auth.seeds import seed_auth
from backend.app.services.ingestion import deck_gate
from backend.app.services.review_queue import format_or_content_review_clause
from backend.tests.test_held_decks import _FakeR2Service, _auth_cookies, _make_synthetic_pptx_bytes

ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def deck():
    """Make held decks with their HELD document, and remove only those afterwards."""
    made = []

    def make(cands=(("What is the capital of {u}?", "City {u}"),), status="held", **kw):
        u = uuid.uuid4().hex[:10]
        db = SessionLocal()
        try:
            doc = Document(id=str(uuid.uuid4()), filename=f"adm_{u}.pptx", title=f"adm {u}", file_type="pptx", storage_path="x",
                           processing_status="HELD", processing_error="Held", file_sha256=uuid.uuid4().hex * 2, slide_count=14)
            values = {"filename": doc.filename, "source_sha256": doc.file_sha256, "parser_version": "old",
                      "gate_version": "gate-v1", "reason_code": "NEAR_ZERO_YIELD", "slide_count": 14,
                      "reason_text": "1 question extracted from 14 slides", "candidate_count": len(cands),
                      "status": status, "document_id": doc.id, **kw}
            hd = HeldDeck(id=str(uuid.uuid4()), held_at=datetime.now(timezone.utc), **values)
            db.add_all([doc, hd])
            db.flush()
            for i, (q, a) in enumerate(cands):
                db.add(HeldDeckCandidate(held_deck_id=hd.id, position=i, slide_range=f"Slide {i + 1}",
                                         question_text=q.format(u=u), answer_text=a.format(u=u), salvageable=bool(a), fault_codes=[],
                                         payload={"question_format": "STANDARD_QA", "format_payload": {
                                             "extraction": {"needs_review": True, "reasons": ["check it"]}}}))
            db.commit()
            made.append((hd.id, doc.id))
            return hd.id, doc.id
        finally:
            db.close()

    yield make
    db = SessionLocal()
    try:
        for hid, did in made:
            db.query(HeldDeckCandidate).filter(HeldDeckCandidate.held_deck_id == hid).delete()
            db.query(HeldDeck).filter(HeldDeck.id == hid).delete()
            for q in db.query(Question).filter(Question.document_id == did).all():
                db.query(QuestionEditHistory).filter(QuestionEditHistory.question_id == q.id).delete()
                db.delete(q)
            d = db.get(Document, did)
            if d:
                db.delete(d)
        db.commit()
    finally:
        db.close()


@pytest.fixture
def admin():
    db = SessionLocal()
    try:
        seed_auth(db)
    finally:
        db.close()
    return TestClient(app, cookies=_auth_cookies("admin"))


def _post(client, deck_id, action, reason="I read it, it is a real quiz"):
    return client.post(f"/held-decks/{deck_id}/{action}", json={"reason": reason}, headers=ORIGIN)


# ------------------------------------------------------------------ admit

def test_admit_imports_every_candidate_without_the_review_flag(deck, admin, monkeypatch):
    tagged = []
    monkeypatch.setattr(svc, "_tag_admitted", lambda db, doc_id, qs: tagged.extend(q.id for q in qs))
    hid, did = deck([("Who wrote book {u}?", "Writer {u}"), ("Which river crosses {u}?", "River {u}"), ("Unanswered {u}?", "")])
    res = _post(admin, hid, "admit")
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["status"], body["admitted_count"], body["already_in_bank"]) == ("resolved_admitted", 3, 0)
    db = SessionLocal()
    try:
        qs = db.query(Question).filter(Question.document_id == did).all()
        assert len(qs) == 3 and not any(q.format_needs_review for q in qs)
        assert not any(q.format_payload["extraction"]["needs_review"] for q in qs)
        # A question without an answer can never be played: the bank keeps it in Needs Review by itself.
        flagged = db.query(Question).filter(Question.document_id == did, format_or_content_review_clause()).all()
        assert [q.answer for q in flagged] == [""]
        assert sorted(tagged) == sorted(q.id for q in qs)
        d, h = db.get(Document, did), db.get(HeldDeck, hid)
        assert (d.processing_status, d.processing_error, d.question_count) == ("COMPLETED", None, 3)
        assert h.status == "resolved_admitted" and h.resolution == "I read it, it is a real quiz" and h.resolved_by and h.resolved_at
        assert all(c.salvaged_question_id for c in h.candidates)
        history = db.query(QuestionEditHistory).filter(QuestionEditHistory.question_id.in_([q.id for q in qs])).all()
        assert {(e.kind, e.new_value) for e in history} == {("ADMIT", "I read it, it is a real quiz")} and len(history) == 3
    finally:
        db.close()


def test_admit_survives_a_failed_ai_call(deck, admin, monkeypatch):
    from backend.app.services.tagging import qshala_batch

    async def boom(*a, **k):
        raise RuntimeError("AI down")

    monkeypatch.setattr(qshala_batch, "tag_questions_batched", boom)
    hid, did = deck()
    body = _post(admin, hid, "admit").json()
    assert (body["admitted_count"], body["needs_review_count"]) == (1, 1)        # saved, and honest about the topic
    db = SessionLocal()
    try:
        assert db.query(Question).filter(Question.document_id == did).one().format_needs_review is False
    finally:
        db.close()


def test_admit_links_exact_repeats_instead_of_adding_them_twice(deck, admin, monkeypatch):
    monkeypatch.setattr(svc, "_tag_admitted", lambda *a: None)
    shared = uuid.uuid4().hex[:8]
    q = (f"What is the secret fruit of {shared} island?", f"Mango {shared}")
    first, first_doc = deck([q])
    assert _post(admin, first, "admit").json()["admitted_count"] == 1
    second, second_doc = deck([q, ("A new one about {u}?", "New {u}")])
    body = _post(admin, second, "admit").json()
    assert (body["admitted_count"], body["already_in_bank"]) == (1, 1)
    db = SessionLocal()
    try:
        original = db.query(Question).filter(Question.document_id == first_doc).one()
        assert original.occurrence_count == 2
        assert original.id in {c.salvaged_question_id for c in db.get(HeldDeck, second).candidates}
    finally:
        db.close()


def test_admit_works_once_and_then_the_deck_is_closed(deck, admin, monkeypatch):
    monkeypatch.setattr(svc, "_tag_admitted", lambda *a: None)
    hid, did = deck()
    assert _post(admin, hid, "admit").status_code == 200
    for action in ("admit", "defer"):
        assert _post(admin, hid, action).status_code == 409
    assert admin.delete(f"/held-decks/{hid}", headers=ORIGIN).status_code == 409
    db = SessionLocal()
    try:
        cid = db.query(HeldDeckCandidate.id).filter(HeldDeckCandidate.held_deck_id == hid).scalar()
        assert admin.post(f"/held-decks/{hid}/salvage", json={"candidate_ids": [cid], "reason": "x"}, headers=ORIGIN).status_code == 409
        assert db.query(Question).filter(Question.document_id == did).count() == 1
    finally:
        db.close()


def test_two_admits_at_the_same_moment_import_once(deck, monkeypatch):
    """The second click passes the first check, then loses the claim."""
    from fastapi import HTTPException
    monkeypatch.setattr(svc, "_tag_admitted", lambda *a: None)
    hid, did = deck()
    slow, real_embed = SessionLocal(), svc._embed

    def other_admin_wins(rows):
        monkeypatch.setattr(svc, "_embed", real_embed)
        fast = SessionLocal()
        try:
            svc.admit_held_deck(fast, fast.get(HeldDeck, hid), "first", None)
        finally:
            fast.close()
        return real_embed(rows)

    monkeypatch.setattr(svc, "_embed", other_admin_wins)
    try:
        with pytest.raises(HTTPException) as err:
            svc.admit_held_deck(slow, slow.get(HeldDeck, hid), "second", None)
        assert err.value.status_code == 409
        slow.expire_all()
        assert slow.query(Question).filter(Question.document_id == did).count() == 1
        assert slow.get(HeldDeck, hid).resolution == "first"
    finally:
        slow.close()


@pytest.mark.parametrize("action", ["admit", "defer"])
def test_admit_and_defer_need_an_admin_a_reason_and_an_open_deck(deck, admin, action):
    hid, _ = deck()
    member = TestClient(app, cookies=_auth_cookies("member"))
    assert _post(member, hid, action).status_code == 403
    assert _post(admin, hid, action, "").status_code == 422
    assert _post(admin, hid, action, "   ").status_code == 422
    assert _post(admin, str(uuid.uuid4()), action).status_code == 404
    shadow, _ = deck(status="shadow")
    assert _post(admin, shadow, action).status_code == 409


def test_admit_refuses_a_deck_with_nothing_stored(deck, admin):
    hid, did = deck([], reason_code="SECRET_IN_DECK", reason_text="Credential pattern detected on slide(s): 9")
    res = _post(admin, hid, "admit")
    assert res.status_code == 422 and "nothing to admit" in res.json()["detail"]
    db = SessionLocal()
    try:
        assert (db.get(HeldDeck, hid).status, db.get(Document, did).processing_status) == ("held", "HELD")
    finally:
        db.close()


# ------------------------------------------------------------------ defer

def test_defer_leaves_the_queue_and_stays_findable(deck, admin):
    before = admin.get("/held-decks/counts").json()
    hid, did = deck()
    res = _post(admin, hid, "defer", "LVC clues are not readable yet")
    assert res.status_code == 200 and res.json()["status"] == "deferred"
    assert res.json()["resolution"] == "LVC clues are not readable yet" and res.json()["resolved_by"]
    after = admin.get("/held-decks/counts").json()
    assert after["held_decks_count"] == before["held_decks_count"]
    assert after["deferred_decks_count"] == before["deferred_decks_count"] + 1
    assert hid not in [d["id"] for d in admin.get("/held-decks").json()]
    assert hid in [d["id"] for d in admin.get("/held-decks?status=deferred").json()]
    db = SessionLocal()
    try:
        assert db.get(Document, did).processing_status == "HELD"
        assert db.query(Question).filter(Question.document_id == did).count() == 0
    finally:
        db.close()


def test_a_deferred_deck_can_still_be_admitted_or_discarded(deck, admin, monkeypatch):
    monkeypatch.setattr(svc, "_tag_admitted", lambda *a: None)
    a, _ = deck(status="deferred")
    b, _ = deck(status="deferred")
    assert _post(admin, a, "admit").status_code == 200
    assert admin.delete(f"/held-decks/{b}", headers=ORIGIN).json()["status"] == "resolved_deleted"


def test_sharepoint_shows_a_deferred_deck_as_held_not_new(deck):
    from backend.app.models.sharepoint import SharePointFile
    from backend.app.services.sharepoint import importer
    hid, did = deck(status="deferred")
    sp = f"sp-{uuid.uuid4().hex[:8]}"
    db = SessionLocal()
    try:
        doc = db.get(Document, did)
        doc.sharepoint_file_id, doc.source = sp, "SHAREPOINT"
        db.add(SharePointFile(id=sp, name=doc.filename, etag="e1", sync_status="HELD"))
        db.commit()
        cands = [{"id": sp, "name": doc.filename, "etag": "e1", "size": 1}]
        importer.classify(db, cands)
        assert cands[0]["status"] == "HELD"
    finally:
        db.query(SharePointFile).filter(SharePointFile.id == sp).delete()
        db.commit()
        db.close()


# ------------------------------------------------------------------ re-run

def _pinned(monkeypatch, name="rerun.pptx", data=None):
    r2 = _FakeR2Service()
    data = data if data is not None else _make_synthetic_pptx_bytes()
    sha = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(svc, "get_r2_service", lambda: r2)
    return {"filename": name, "source_sha256": sha, "quarantine_r2_key": r2.pin_quarantine_source(sha, name, data=data)}


def test_rerun_saves_what_it_reads_so_admit_imports_the_new_questions(deck, admin, monkeypatch):
    """A parser fix must reach the bank: admitting after a re-run imports today's reading, not the one that got held."""
    monkeypatch.setattr(svc, "_tag_admitted", lambda *a: None)
    hid, did = deck([("garbled text {u}", "garbled")], status="deferred", resolution="waiting", **_pinned(monkeypatch))
    body = admin.post(f"/held-decks/{hid}/rerun", headers=ORIGIN).json()
    assert body["newly_found"] + body["newly_held"] + body["now_clean"] + body["still_failing"] == body["candidate_count"] == 2
    row = next(d for d in admin.get("/held-decks?status=deferred").json() if d["id"] == hid)      # never releases by itself
    assert row["candidate_count"] == 2 and row["last_rerun"]["passes_gate"] is body["passes_gate"] is True
    assert row["resolution"] == "waiting"
    stored = [c["answer_text"] for c in admin.get(f"/held-decks/{hid}").json()["candidates"]]
    assert [a.split(",")[0] for a in stored] == ["Mercury", "Iron"]
    done = _post(admin, hid, "admit").json()
    assert done["admitted_count"] + done["already_in_bank"] == 2


def test_rerun_keeps_candidate_ids_and_updates_the_reason(deck, admin, monkeypatch):
    hid, _ = deck([("Which planet is closest to the Sun in our solar system?", "Mercury")], **_pinned(monkeypatch))
    admin.post(f"/held-decks/{hid}/rerun", headers=ORIGIN)
    before = [c["id"] for c in admin.get(f"/held-decks/{hid}").json()["candidates"]]
    monkeypatch.setattr(deck_gate, "YIELD_GAP_MIN_Q_SLIDES", 2)
    monkeypatch.setattr(deck_gate, "YIELD_GAP_LOW_RATIO", 1.0)
    body = admin.post(f"/held-decks/{hid}/rerun", headers=ORIGIN).json()
    assert (body["passes_gate"], body["reason_code"]) == (False, "YIELD_GAP")
    assert len(before) == 2 and before == [c["id"] for c in admin.get(f"/held-decks/{hid}").json()["candidates"]]


def test_rerun_that_finds_nothing_keeps_the_old_candidates(deck, admin, monkeypatch):
    hid, _ = deck(**_pinned(monkeypatch))
    monkeypatch.setattr(svc, "_read_deck", lambda *a: ([], deck_gate.GateEvaluation(
        True, "NEAR_ZERO_YIELD", "0 questions extracted from 14 slides", [("NEAR_ZERO_YIELD", "")]), 14))
    assert admin.post(f"/held-decks/{hid}/rerun", headers=ORIGIN).json()["candidate_count"] == 1


def test_rerun_stores_no_candidates_for_a_deck_with_a_secret(deck, admin, monkeypatch):
    hid, _ = deck([], **_pinned(monkeypatch))
    monkeypatch.setattr(svc, "_read_deck", lambda *a: (
        [{"question_text": "Q", "answer": "A"}], deck_gate.GateEvaluation(
            True, "SECRET_IN_DECK", "Credential pattern detected on slide(s): 9", [("SECRET_IN_DECK", "")]), 18))
    assert admin.post(f"/held-decks/{hid}/rerun", headers=ORIGIN).json()["candidate_count"] == 0


def test_rerun_of_an_unreadable_file_says_so(deck, admin, monkeypatch):
    hid, _ = deck([], reason_code="CORRUPT_OR_EMPTY", reason_text="x", **_pinned(monkeypatch, data=b"not a deck"))
    res = admin.post(f"/held-decks/{hid}/rerun", headers=ORIGIN)
    assert res.status_code == 422 and "can't be opened" in res.json()["detail"]


# ------------------------------------------------------------------ reasons and schema

def _evaluate(n_questions, slide_types, answers=True):
    return deck_gate.evaluate_deck_gate(
        filename="x.pptx", slides=[{"slide_number": i + 1, "slide_type": t} for i, t in enumerate(slide_types)],
        extracted_questions=[{"answer": "a" if answers else ""} for _ in range(n_questions)])


def test_hold_reasons_read_back_the_texts_the_gate_writes():
    """The card explains a hold from the stored text. If someone rewords a reason, this fails before the card goes blank."""
    def facts(ev):
        return {r["code"]: r["facts"] for r in deck_gate.hold_reasons(ev.reason_code, ev.reason_text)}

    assert facts(_evaluate(1, ["OTHER"] * 14)) == {"NEAR_ZERO_YIELD": {"found": 1, "slides": 14, "minimum": 3, "from_slides": 12}}
    assert facts(_evaluate(0, ["OTHER"] * 5))["ZERO_QUESTIONS"]["slides"] == 5
    assert facts(_evaluate(6, ["QUESTION"] * 12))["YIELD_GAP"] == {"found": 6, "question_slides": 12, "minimum": 8, "maximum": 17}
    assert facts(_evaluate(19, ["QUESTION"] * 10))["YIELD_GAP"]["maximum"] == 14
    both = facts(_evaluate(3, ["QUESTION"] * 12, answers=False))
    assert list(both) == ["BULK_FAULT", "YIELD_GAP"] and both["BULK_FAULT"]["without_answer"] == 3
    checked = deck_gate.evaluate_deck_gate(filename="x", slides=[{}], extracted_questions=[{"answer": "a"}], deck_check={
        "whole_deck_held": True, "questions": 6, "questions_without_answer": 2, "answer_slides_without_question": [4, 9], "held": 6})
    assert facts(checked)["BULK_FAULT"] == {"found": 6, "without_answer": 2, "unpaired_answers": 2, "flagged": 6}
    secret = deck_gate.hold_reasons("SECRET_IN_DECK", "Credential pattern detected on slide(s): 9, 12")
    assert secret[0]["facts"] == {"slides_with_login": ["9", "12"]}
    assert deck_gate.hold_reasons("OLD_CODE", "anything") == [{"code": "OLD_CODE", "text": "anything", "facts": {}}]


def test_migration_0021_allows_the_new_statuses_and_back(tmp_path):
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    def load(name):
        path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / name
        spec = importlib.util.spec_from_file_location(name[:4], path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    eng = create_engine(f"sqlite:///{(tmp_path / 'm.db').as_posix()}")
    Base.metadata.create_all(bind=eng, tables=[Document.__table__, Question.__table__])
    insert = ("insert into held_decks (id, filename, source_sha256, parser_version, gate_version, reason_code, reason_text, "
              "slide_count, candidate_count, status, held_at) values ('{s}','f','s','p','g','c','t',1,0,'{s}','2027-01-02')")
    m20, m21 = load("0020_held_decks_store.py"), load("0021_held_deck_defer_admit.py")
    assert set(m21.NEW) == set(HELD_DECK_STATUSES)
    with eng.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        m20.upgrade()
    with pytest.raises(IntegrityError), eng.begin() as conn:
        conn.execute(text(insert.format(s="deferred")))
    with eng.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        m21.upgrade()
        conn.execute(text(insert.format(s="deferred")))
        conn.execute(text(insert.format(s="resolved_admitted")))
        assert "last_rerun" in {c["name"] for c in inspect(conn).get_columns("held_decks")}
        m21.downgrade()
        assert {r[0] for r in conn.execute(text("select status from held_decks"))} == {"held", "resolved_salvaged"}
    eng.dispose()


def test_boot_upgrades_an_old_sqlite_table_and_keeps_its_rows(tmp_path):
    from sqlalchemy import event
    from backend.app.database import _widen_held_deck_statuses, ensure_schema_columns
    from sqlalchemy.schema import CreateTable

    eng = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    event.listen(eng, "connect", lambda c, _: c.execute("PRAGMA foreign_keys=ON"))
    old = str(CreateTable(HeldDeck.__table__).compile(eng)).replace(", 'deferred', 'resolved_admitted'", "")
    old = old.replace("\tlast_rerun JSON, \n", "")
    assert "deferred" not in old and "last_rerun" not in old
    add = ("insert into held_decks (id, filename, source_sha256, parser_version, gate_version, reason_code, reason_text, "
           "slide_count, candidate_count, status, held_at) values ('{i}','f','s','p','g','c','t',1,0,'{s}','2027-01-02')")
    with eng.begin() as conn:
        conn.execute(text(old))
        conn.execute(text(add.format(i="a", s="held")))
    Base.metadata.create_all(bind=eng, tables=[Document.__table__, Question.__table__, HeldDeckCandidate.__table__])
    with eng.begin() as conn:
        conn.execute(text("insert into held_deck_candidates (id, held_deck_id, position, question_text, answer_text, "
                          "fault_codes, salvageable) values ('c','a',0,'q','a','[]',1)"))
    assert ensure_schema_columns(force=True, target_engine=eng, run_repairs=False)
    with eng.begin() as conn:
        conn.execute(text(add.format(i="b", s="deferred")))
        assert conn.execute(text("select count(*) from held_decks")).scalar() == 2
        assert conn.execute(text("select held_deck_id from held_deck_candidates")).scalar() == "a"
    with pytest.raises(IntegrityError), eng.begin() as conn:
        conn.execute(text(add.format(i="x", s="nonsense")))
    with eng.begin() as conn:                                # the link to the rebuilt table still works
        conn.execute(text("delete from held_decks where id = 'a'"))
        assert conn.execute(text("select count(*) from held_deck_candidates")).scalar() == 0
    _widen_held_deck_statuses(eng)                           # a second boot changes nothing
    assert "ix_held_decks_status_held_at" in {i["name"] for i in inspect(eng).get_indexes("held_decks")}
    eng.dispose()
