"""Import stage E: checks on the whole deck before anything is saved, and search that follows an edit.

All wording is made up. The numbers in the test names are the causes in docs/IMPORT_FAULT_CAUSES.md."""
import types

import pytest

from backend.app.services.deduplication.deduplicator import Deduplicator, build_duplicate_report
from backend.app.services.embedding_refresh import embedding_fields, refresh_after_edit
from backend.app.services.ingestion import deck_check as dc
from backend.app.services.ingestion.pdf_parser import is_non_quiz_pdf
from test_answer_finder import LONG, deck, held, pic, run


def q(i):
    return f"{LONG}, part {i}. Which made-up town was it?"


def good(*parts):
    return [r for i in parts for r in (q(i), "Answer", f"Town {i}")]


# ------------------------------------------------------------------------------------ counting answers

def test_a_clean_deck_has_nothing_to_report():
    qs, ex = run(deck("Made-up quiz", *good(1, 2, 3, 4)))
    assert not any(held(x) for x in qs)
    c = ex.deck_check
    assert (c["answer_slides"], c["questions"], c["held"]) == (4, 4, 0)
    assert c["answer_slides_without_question"] == [] and c["whole_deck_held"] is False and c["copies_dropped"] == 0


def test_question_beside_an_answer_slide_without_a_question_is_held():
    qs, ex = run(deck("Made-up quiz", *good(1, 2, 3), "Score", "Answer", "Lost Town", *good(4), "Score", "Break", "Winners", *good(5, 6)))
    assert ex.deck_check["answer_slides_without_question"] == [12]
    by = {x["answer"]: held(x) for x in qs}
    assert by["Town 3"] and by["Town 4"]
    assert not any(by[f"Town {i}"] for i in (1, 2, 5, 6))
    assert ex.deck_check["whole_deck_held"] is False and ex.deck_check["held_near"] == 2
    reason = next(x for x in qs if x["answer"] == "Town 4")
    assert "check the pairing" in reason["review_reason"] and reason["format_payload"]["extraction"]["needs_review"] is True


def test_answers_slide_of_a_written_round_is_not_a_lost_one():
    rows = [f"{i}. {q(i)}" for i in (1, 2, 3)] + ["Answers!"]
    for i in (1, 2, 3):
        rows += [f"{i}. {q(i)}", f"Town {i}"]
    qs, ex = run(deck("Made-up quiz", *rows))
    assert ex.deck_check["answer_slides_without_question"] == [] and not any(held(x) for x in qs)


def test_deck_that_mostly_failed_is_held_whole():
    analysis = types.SimpleNamespace(roles={}, units=[])
    qs = [{"question_text": q(i), "answer": f"Town {i}" if i < 3 else "", "source_slide_range": f"Slide {i * 10}",
           "format_payload": {}} for i in range(1, 8)]
    c = dc.check_deck(analysis, qs, [])
    assert c["whole_deck_held"] is True and all(dc.is_held(x) for x in qs)
    few = [{"question_text": q(1), "answer": "", "source_slide_range": "Slide 1", "format_payload": {}}]
    assert dc.check_deck(analysis, few, [])["whole_deck_held"] is False


# ------------------------------------------------------------------------------------ copies inside one deck

def row(text, answer, rng, **kw):
    return {"question_text": text, "answer": answer, "source_slide_range": rng, "question_images": [], "format_payload": {}, **kw}


def test_question_read_twice_from_the_same_slides_is_kept_once():
    a = row(q(1) + " Look closely.", "Avon Town", "Slide 2-9")
    b = row(q(1), "Avon Town.", "Slide 7-9", question_images=["/m/p"])
    assert dc.drop_copies([a, b]) == ([b], ["Slide 2-9"])


def test_question_shown_twice_is_kept_once_and_the_free_one_stays():
    a = row(q(1), "Avon", "Slide 2-4", format_needs_review=True)
    b = row(q(1), "Avon", "Slide 40-42")
    assert dc.drop_copies([a, b]) == ([b], ["Slide 2-4"])


@pytest.mark.parametrize("a,b", [
    (row(q(1), "Avon", "Slide 2-4"), row(q(1), "Brook", "Slide 40-42")),                                        # another answer
    (row("What connects these?", "Lamps", "Slide 2-4"), row("What connects these?", "Lamps", "Slide 40-42")),    # says too little
    (row(q(1), "", "Slide 2-4"), row(q(1), "", "Slide 40-42")),                                                  # nothing to compare
    (row("Clue one", "Lamps", "Slide 2-3"), row("A theme round of twelve clues", "Lamps", "Slide 2-30", question_format="LVC")),
])
def test_different_questions_are_both_kept(a, b):
    assert dc.drop_copies([a, b]) == ([a, b], [])


def test_15_lists_with_other_items_are_not_copies():
    same = Deduplicator.is_plausible_semantic_duplicate
    title = "Name six made-up harbour towns on the coast"
    assert not same(title, "Avon, Brook, Cedar, Dover, Elm, Fjord", title, "Avon, Grove, Heath, Isle, Jetty, Key", 0.99, 0.9)
    assert same(title, "Avon, Brook, Cedar, Dover, Elm, Fjord", title, "Fjord, Avon, Brook, Cedar, Dover, Elm", 0.99, 0.9)
    assert not same(title, "Avon → Brook → Cedar → Dover", title, "Isle → Jetty → Key → Lagoon", 0.99, 0.9)
    assert same("Who kept the made-up lighthouse?", "Asha Example", "Who kept the made-up lighthouse?", "Asha Example, the keeper", 0.99, 0.9)


# ------------------------------------------------------------------------------------ media that did not reach storage

def test_question_with_a_lost_picture_is_held():
    a, b = row(q(1), "Avon", "Slide 2-4", question_images=["https://x/slides/d/media/p1.jpg"]), row(q(2), "Brook", "Slide 5-7",
                                                                                                     question_images=["https://x/slides/d/media/p2.jpg"])
    out = dc.hold_missing_media([a, b], ["p1.jpg"])
    assert dc.is_held(a) and not dc.is_held(b)
    assert out == [{"question_text": q(1), "files": ["p1.jpg"]}]
    assert dc.hold_missing_media([a, b], []) == []


# ------------------------------------------------------------------------------------ 14: PDFs that are no quiz

def pages(*texts):
    return [{"extracted_text": t} for t in texts]


def test_14_lesson_plan_is_not_a_quiz():
    assert is_non_quiz_pdf(pages("Week 1: List It game. What will students learn?", "Week 2: ask the class questions."), "Plan.pdf")
    assert is_non_quiz_pdf(pages("A worksheet about lamps", "Which lamp do you like? Which town?", "Why?"), "Lamps.pdf")


def test_14_textbook_with_a_few_exercises_is_not_a_quiz():
    chapter = "A chapter about made-up harbours and how they work."
    exercise = "Which town?\nA. Avon\nB. Brook"
    assert is_non_quiz_pdf(pages(*[chapter] * 20, exercise, exercise, exercise), "Harbours X.pdf")


def test_14_quiz_pdfs_still_pass():
    assert is_non_quiz_pdf(pages("1. Which made-up town?\nAnswer: Avon", "2. Which made-up lamp?\nAnswer: Beacon"), "Set 4.pdf") is None
    assert is_non_quiz_pdf(pages("1. Which made-up town?\nAnswer: Avon"), "One page.pdf") is None
    assert is_non_quiz_pdf(pages("1. Which town?\nA. Avon\nB. Brook", "2. Which lamp?\na) Beacon\nb) Gull"), "Set 5.pdf") is None


# ------------------------------------------------------------------------------------ report and search

def test_report_carries_the_checks():
    r = build_duplicate_report("Deck", 0, 0, [], [], deck_check={"questions": 3}, missing_media=[{"question_text": "q", "files": ["a"]}])
    assert r["deck_check"] == {"questions": 3} and r["missing_media"][0]["files"] == ["a"] and r["weak_topics"] == []


class Db:
    commits = rollbacks = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class Provider:
    model_name = "made-up"

    def __init__(self, fail=False):
        self.fail, self.texts = fail, []

    async def get_embeddings(self, texts):
        if self.fail:
            raise RuntimeError("no network")
        self.texts += texts
        return [[0.5, 0.5]]


def question(**kw):
    return types.SimpleNamespace(**{"id": "q1", "question_text": q(1), "answer": "Avon", "explanation": "", "visual_clues": None, "topic": "T",
                                    "topics": [], "embedding": [1.0], "embedding_model": "old", **kw})


def test_an_edit_refreshes_the_search_vector():
    item, db, provider = question(), Db(), Provider()
    before = embedding_fields(item)
    assert refresh_after_edit(db, item, before, provider) is False and provider.texts == []      # nothing changed: no call
    item.answer = "Brook"
    assert refresh_after_edit(db, item, before, provider) is True
    assert item.embedding == [0.5, 0.5] and "Brook" in provider.texts[0] and db.commits == 1


def test_picture_edit_makes_no_embedding_call():
    item, provider = question(question_images=["a"]), Provider()
    before = embedding_fields(item)
    item.question_images, item.tags, item.topic = ["b", "c"], ["lamp"], "Another topic"
    assert refresh_after_edit(Db(), item, before, provider) is False and provider.texts == []


def test_a_failed_refresh_never_breaks_the_save():
    item, db = question(), Db()
    before = embedding_fields(item)
    item.answer = "Brook"
    assert refresh_after_edit(db, item, before, Provider(fail=True)) is False
    assert item.embedding == [1.0] and db.rollbacks == 1


# ------------------------------------------------------------------------------------ 41: weak topics, through the whole import

class ShakyTagger:
    """Unsure about every question at first. With more thinking it is sure, except about the last question."""

    def __init__(self, never):
        self.levels, self.never = [], never

    async def generate_json_schema(self, prompt, schema, system_instruction=None, model=None, thinking_level=None, temperature=0.0):
        import re
        self.levels.append(thinking_level)
        out = []
        for m in re.finditer(r"\[n=(\d+)\](.*?)(?=\[n=\d+\]|\Z)", prompt, re.S):
            sure = thinking_level == "medium" and self.never not in m.group(2)
            out.append({"n": int(m.group(1)), "topics": [{"theme": "History", "subtopic_l2": "Modern History", "keywords": ["Lighthouse"]}],
                        "geo_location": "", "india_international": "INTL", "relevant_year": None, "fit": "good" if sure else "weak",
                        "search_summary": "About a made-up lighthouse."})
        return {"results": out}, {"in": 7, "out": 7, "think": 0, "cached": 0}


def test_41_weak_topics_are_tried_again_and_then_named():
    import asyncio
    import uuid

    from backend.app.database import SessionLocal
    from backend.app.models.document import Document
    from backend.app.models.usage import IngestionUsage
    from backend.app.services.ingestion.cancellation import purge_document
    from backend.app.services.ingestion.pipeline import IngestionPipeline
    from test_v6_pipeline import _build_deck

    from backend.app.config import settings
    tag, doc_id = uuid.uuid4().hex[:8], str(uuid.uuid4())
    path = settings.UPLOAD_DIR / f"{doc_id}.pptx"
    settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    _build_deck(path, tag)
    db = SessionLocal()
    try:
        db.add(Document(id=doc_id, filename=f"{tag}.pptx", title=tag, year=2026, file_type="pptx", storage_path=str(path),
                        file_size_bytes=path.stat().st_size, processing_status="PROCESSING"))
        db.commit()
        pipe = IngestionPipeline()
        pipe.qshala_tagger.provider = tagger = ShakyTagger(never="explorer number 4")
        pipe.qshala_tagger.rpm = 0
        asyncio.run(pipe.run(doc_id))
        db.expire_all()
        doc = db.query(Document).filter(Document.id == doc_id).one()
        assert doc.processing_status == "COMPLETED" and doc.question_count == 4
        assert tagger.levels.count("medium") == 1 and tagger.levels[-1] == "medium"
        weak = doc.duplicate_report["weak_topics"]
        assert len(weak) == 1 and "explorer number 4" in weak[0]["question_text"]
        rows = db.query(IngestionUsage).filter(IngestionUsage.document_id == doc_id, IngestionUsage.stage == "tagging").all()
        assert sum(r.tokens_in for r in rows) == 7 * len(tagger.levels)         # the second try is counted once
    finally:
        db.close()
        with SessionLocal() as clean:
            purge_document(clean, doc_id)
            clean.commit()
