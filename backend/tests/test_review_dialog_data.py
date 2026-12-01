"""Data behind two UI fixes: an abandoned upload batch no longer waits forever, and the duplicate review dialog gets the
existing question's options and media."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models.document import Document
from backend.app.models.job import IngestionJob
from backend.app.models.question import Question
from backend.app.models.upload_batch import UploadBatch

client = TestClient(app)
API = "/api/v1"


# --- abandoned upload batches ------------------------------------------------------------------------------------------

@pytest.fixture()
def clean_batches():
    def wipe():
        db = SessionLocal()
        try:
            db.query(IngestionJob).delete(synchronize_session=False)
            db.query(UploadBatch).delete(synchronize_session=False)
            db.commit()
        finally:
            db.close()
    wipe()
    yield
    wipe()


def _batch(last_seen_minutes_ago, cancelled_second=False):
    items = [{"client_item_id": "a", "filename": "a.pptx", "size_bytes": 10},
             {"client_item_id": "b", "filename": "b.pptx", "size_bytes": 10, **({"cancelled": True} if cancelled_second else {})}]
    db = SessionLocal()
    try:
        b = UploadBatch(total_expected=2, items=items)
        db.add(b)
        db.commit()
        b.last_seen_at = datetime.now(timezone.utc) - timedelta(minutes=last_seen_minutes_ago)
        db.commit()
        return b.id
    finally:
        db.close()


def _status(batch_id):
    return client.get(f"{API}/jobs/upload-batch/{batch_id}").json()


def test_files_of_an_abandoned_batch_are_cancelled_not_waiting_forever(clean_batches):
    st = _status(_batch(last_seen_minutes_ago=30))
    assert [i["status"] for i in st["items"]] == ["CANCELLED", "CANCELLED"]
    assert "interrupted" in st["items"][0]["step"].lower()
    assert st["totals"]["waiting"] == 0 and st["totals"]["cancelled"] == 2


def test_files_of_a_live_batch_keep_waiting(clean_batches):
    st = _status(_batch(last_seen_minutes_ago=1))
    assert [i["status"] for i in st["items"]] == ["WAITING", "WAITING"]
    assert st["totals"]["waiting"] == 2


def test_a_user_cancel_keeps_its_own_message(clean_batches):
    st = _status(_batch(last_seen_minutes_ago=30, cancelled_second=True))
    assert st["items"][1]["status"] == "CANCELLED" and st["items"][1]["step"] == "Cancelled by user"


def test_an_abandoned_batch_is_not_adopted_as_active(clean_batches):
    _batch(last_seen_minutes_ago=30)
    assert client.get(f"{API}/jobs/upload-batches/active").json() == {"batch_id": None}


# --- duplicate review dialog ------------------------------------------------------------------------------------------

STEPPED = {"type": "STEPPED_CLUE", "scoring_ladder_ok": True, "answer": "Saving",
           "extraction": {"confidence": 1, "needs_review": False, "route": "accept", "reasons": []},
           "clues": [{"step": 1, "text": "It is kept", "correct": 3, "wrong": 0, "images": []}]}


@pytest.fixture()
def duplicate_pair():
    doc_a, doc_b = str(uuid.uuid4()), str(uuid.uuid4())
    orig_id, cand_id = str(uuid.uuid4()), str(uuid.uuid4())
    db = SessionLocal()
    try:
        for d, title in ((doc_a, "Existing Deck"), (doc_b, "New Deck")):
            db.add(Document(id=d, filename=f"{title}.pptx", title=title, year=2024, file_type="pptx", storage_path="x",
                            processing_status="COMPLETED"))
        db.flush()
        db.add(Question(id=orig_id, document_id=doc_a, topic="Finance", question_text="Which is the first step?",
                        answer="Saving", options=["A. Saving", "B. Investing", "C. Borrowing"],
                        question_images=["/static/slides/x/media/orig.png", "/static/slides/x/media/slide_41_img_1.png"],
                        question_audio=["/static/slides/x/media/orig.mp3"], video_refs=["/static/slides/x/media/orig.mp4"],
                        question_format="STEPPED_CLUE", format_payload=STEPPED))
        db.add(Question(id=cand_id, document_id=doc_b, topic="Finance", question_text="Which is the very first step?",
                        answer="Saving", duplicate_status="POSSIBLE_DUPLICATE", duplicate_similarity=0.97,
                        duplicate_of_id=orig_id))
        db.commit()
    finally:
        db.close()
    yield orig_id, cand_id
    db = SessionLocal()
    try:
        db.query(Question).filter(Question.id.in_([orig_id, cand_id])).delete(synchronize_session=False)
        db.query(Document).filter(Document.id.in_([doc_a, doc_b])).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


def test_the_duplicates_list_carries_the_existing_questions_options_and_media(duplicate_pair):
    orig_id, cand_id = duplicate_pair
    rows = client.get(f"{API}/questions/duplicates").json()
    row = next(r for r in rows if r["id"] == cand_id)
    d = row["duplicate_of_details"]
    assert row["duplicate_of_text"] == "Which is the first step?"
    assert d["options"] == ["A. Saving", "B. Investing", "C. Borrowing"]
    assert d["question_images"] == ["/static/slides/x/media/orig.png"]            # the placeholder camera icon is dropped
    assert d["question_audio"] == ["/static/slides/x/media/orig.mp3"]
    assert d["question_videos"] == ["/static/slides/x/media/orig.mp4"]            # video_refs fill in for question_videos
    assert d["document_title"] == "Existing Deck"


def test_the_list_endpoint_carries_the_same_details(duplicate_pair):
    _, cand_id = duplicate_pair
    rows = client.get(f"{API}/questions", params={"duplicate_status": "POSSIBLE_DUPLICATE", "limit": 200}).json()
    row = next(r for r in rows if r["id"] == cand_id)
    assert row["duplicate_of_details"]["options"][0] == "A. Saving"


def test_a_normal_question_has_no_duplicate_details(duplicate_pair):
    orig_id, _ = duplicate_pair
    rows = client.get(f"{API}/questions", params={"document_id": None, "limit": 200}).json()
    row = next((r for r in rows if r["id"] == orig_id), None)
    assert row is None or row["duplicate_of_details"] is None


def test_the_existing_questions_format_payload_reaches_the_dialog(duplicate_pair):
    _, cand_id = duplicate_pair
    row = next(r for r in client.get(f"{API}/questions/duplicates").json() if r["id"] == cand_id)
    d = row["duplicate_of_details"]
    assert d["question_format"] == "STEPPED_CLUE"
    assert d["format_payload"]["clues"][0]["text"] == "It is kept"
