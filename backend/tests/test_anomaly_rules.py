import uuid

from backend.app.services.ingestion.anomaly_rules import (
    HIGH, LOW, MEDIUM, REASONS, anomaly_codes, apply_deck_guard, detect_anomalies, repeated_in_deck,
    should_flag_for_review)

GOOD_EXTRACTION = {"extraction": {"confidence": 0.95}}


def row(**kw):
    base = {
        "question_format": "STANDARD_QA", "question_text": "Which river flows through Cairo?", "answer": "Nile",
        "options": None, "format_payload": None, "question_images": [], "answer_images": [],
        "topic": "Geography", "subtopic": "Rivers",
    }
    base.update(kw)
    return base


def test_clean_row_has_no_anomalies():
    assert detect_anomalies(row(), has_embedding=True) == []


def test_answer_classes():
    assert anomaly_codes(row(answer="")) == {"ANSWER_EMPTY": HIGH}
    assert anomaly_codes(row(question_format="ARRANGE_ORDER", answer="1", format_payload=GOOD_EXTRACTION))["ANSWER_PLACEHOLDER"] == HIGH
    assert "ANSWER_PLACEHOLDER" in anomaly_codes(row(answer="Slide 52"))
    assert "ANSWER_PLACEHOLDER" not in anomaly_codes(row(answer="1"))  # a bare digit is a valid answer elsewhere
    assert "ANSWER_TOO_SHORT" in anomaly_codes(row(answer="x"))
    assert "ANSWER_EQUALS_QUESTION" in anomaly_codes(row(question_text="Mahurat trading", answer="Mahurat trading"))
    assert anomaly_codes(row(answer="A. Net Asset Value", question_format="MCQ", options=["a"]))["ANSWER_MCQ_PREFIX"] == LOW
    assert "ANSWER_MCQ_PREFIX" not in anomaly_codes(row(answer="C. Krishniah Chetty Jewellers"))  # a name, not an option


def test_answer_in_question_and_label():
    codes = anomaly_codes(row(question_text="Which river, the Nile, flows through Cairo?", answer="Nile river"))
    assert "ANSWER_IN_QUESTION" not in codes
    codes = anomaly_codes(row(question_text="The Amazon rainforest is in which country, Brazil country?", answer="Brazil country"))
    assert codes["ANSWER_IN_QUESTION"] == MEDIUM
    assert anomaly_codes(row(question_text="Who wrote Hamlet?\nAnswer: Shakespeare"))["ANSWER_LABEL_IN_QUESTION"] == HIGH
    assert "ANSWER_LABEL_IN_QUESTION" not in anomaly_codes(row(question_text="Answer questions & win prizes today"))
    # LIST_IT must NOT leak its answers into question_text; ARRANGE_ORDER lists unsorted items
    assert "ANSWER_IN_QUESTION" in anomaly_codes(row(question_format="LIST_IT", format_payload=GOOD_EXTRACTION,
                                                     question_text="Name the Brazil country list", answer="Brazil country"))
    assert "ANSWER_IN_QUESTION" not in anomaly_codes(row(question_format="LIST_IT", format_payload=GOOD_EXTRACTION,
                                                         question_text="Name the South American countries", answer="Brazil, Argentina"))
    assert "ANSWER_IN_QUESTION" not in anomaly_codes(row(question_format="ARRANGE_ORDER", format_payload=GOOD_EXTRACTION,
                                                         question_text="Order: Brazil country, Chile", answer="Brazil country"))


def test_text_classes():
    assert anomaly_codes(row(question_text=""))["TEXT_EMPTY"] == HIGH
    assert anomaly_codes(row(question_text="8."))["TEXT_TOO_SHORT"] == MEDIUM
    assert "TEXT_TOO_SHORT" not in anomaly_codes(row(question_text="Which movie?", question_images=["https://r2/x.png"]))
    assert anomaly_codes(row(question_text="Round 2:\nWho wrote Hamlet in 1600?"))["TEXT_SCORING_LINE"] == LOW


def test_format_and_payload_classes():
    assert anomaly_codes(row(question_format="CONNECT_4", format_payload=GOOD_EXTRACTION, question_images=["u"]))["LEGACY_CONNECT_4"] == HIGH
    assert anomaly_codes(row(question_format="QA"))["NONCANONICAL_FORMAT"] == HIGH
    for display in ("VISUAL_CLUE", "THREE_CLUE", "VIDEO_CLUE", "AUDIO"):
        assert "NONCANONICAL_FORMAT" not in anomaly_codes(row(question_format=display))
    assert anomaly_codes(row(question_format="LIST_IT"))["PAYLOAD_NO_EXTRACTION"] == HIGH
    assert "PAYLOAD_NO_EXTRACTION" not in anomaly_codes(row(question_format="LIST_IT", format_payload=GOOD_EXTRACTION))
    stepped = {**GOOD_EXTRACTION, "clues": [{"step": 1, "text": "Additional context clue"}]}
    assert anomaly_codes(row(question_format="THREE_CLUE", format_payload=stepped))["THREE_CLUE_PLACEHOLDER"] == HIGH
    assert anomaly_codes(row(options=[]))["OPTIONS_EMPTY_NON_MCQ"] == LOW
    assert anomaly_codes(row(question_format="MCQ", options=[]))["MCQ_NO_OPTIONS"] == HIGH


def test_media_classes():
    assert anomaly_codes(row(question_format="IMAGE_REVEAL", format_payload=GOOD_EXTRACTION))["IMAGE_FORMAT_NO_IMAGES"] == HIGH
    connect = {**GOOD_EXTRACTION, "items": [{"order": 1, "image": "https://r2/a.png"}]}
    assert "IMAGE_FORMAT_NO_IMAGES" not in anomaly_codes(row(question_format="CONNECT", format_payload=connect))
    assert anomaly_codes(row(question_images=["a", {"url": "b"}], answer_images=["b"]))["PICTURE_OVERLAP"] == MEDIUM
    assert "PICTURE_OVERLAP" not in anomaly_codes(row(question_images=["a"], answer_images=["b"]))


def test_topic_and_embedding_classes():
    assert anomaly_codes(row(topic="THREE CLUES"))["TOPIC_IS_FORMAT_LABEL"] == HIGH
    assert anomaly_codes(row(subtopic="Round 3"))["TOPIC_IS_FORMAT_LABEL"] == HIGH
    assert anomaly_codes(row(topic="General Knowledge", subtopic="General Trivia"))["TOPIC_GENERIC"] == MEDIUM
    assert anomaly_codes(row(topic=""))["TOPIC_MISSING"] == MEDIUM
    assert anomaly_codes(row(), has_embedding=False)["NO_EMBEDDING"] == MEDIUM
    assert "NO_EMBEDDING" not in anomaly_codes(row())  # unknown -> not reported


def test_review_guard_only_flags_high_and_accepts_objects():
    assert should_flag_for_review(detect_anomalies(row(answer="")))
    assert not should_flag_for_review(detect_anomalies(row(options=[], topic="General Knowledge")))

    class Obj:
        question_text, answer, question_format = "", "", "STANDARD_QA"

    assert anomaly_codes(Obj())["ANSWER_EMPTY"] == HIGH
    assert detect_anomalies(row(answer=""))[0].severity == HIGH  # most severe first


def test_scan_questions_counts_and_is_read_only():
    from backend.app.database import SessionLocal
    from backend.app.models.document import Document
    from backend.app.models.question import Question
    from backend.app.services.ingestion.anomaly_scan import scan_questions

    db = SessionLocal()
    doc_id, ids = str(uuid.uuid4()), []
    try:
        db.add(Document(id=doc_id, filename="anomaly_scan.pptx", title="Anomaly Scan Deck", file_type="pptx",
                        storage_path="x"))
        db.flush()
        for text, ans in (("Which river flows through Cairo?", "Nile"), ("Who wrote Hamlet?", "")):
            qid = str(uuid.uuid4())
            ids.append(qid)
            db.add(Question(id=qid, content_hash=qid, document_id=doc_id, question_text=text, answer=ans,
                            topic="Literature", question_format="STANDARD_QA"))
        db.commit()
        s = scan_questions(db, document_id=doc_id)
        assert s["total"] == 2 and s["rows_with_high"] == 1
        codes = {c["code"]: c for c in s["codes"]}
        assert codes["ANSWER_EMPTY"]["count"] == 1 and codes["ANSWER_EMPTY"]["examples"][0]["id"] in ids
        assert s["top_documents"][0]["title"] == "Anomaly Scan Deck"
    finally:
        db.rollback()
        db.query(Question).filter(Question.id.in_(ids)).delete(synchronize_session=False)
        db.query(Document).filter(Document.id == doc_id).delete(synchronize_session=False)
        db.commit()
        db.close()


def test_instruction_slides_flagged_but_real_questions_not():
    for txt in ("Instructions 6 questions. 1 question per team", "Scoring Correct main answer: +10 points",
                "Example: Answer: Penguin Possible associated words", "ROUND 1: POTPOURRI 6 questions clockwise.",
                "Introduction Most of the time when we answer questions"):
        assert anomaly_codes(row(question_text=txt))["INSTRUCTION_SLIDE"] == HIGH, txt
    for txt in ("Which instruction set does an ARM chip use?", "Who introduced the Mughal land revenue system?"):
        assert "INSTRUCTION_SLIDE" not in anomaly_codes(row(question_text=txt)), txt


def test_ingest_guard_flags_high_records_codes_and_never_raises():
    from backend.app.services.ingestion.anomaly_rules import apply_ingest_guard

    q = {"question_format": "THREE_CLUE", "question_text": "Which company is this clue about, long enough?",
         "answer": "Slide 12", "format_payload": {"extraction": {"confidence": 0.9}}}
    found = apply_ingest_guard(q, topic="Business", subtopic="Startups", has_embedding=False)
    assert found and q["_ingest"]["needs_review"] is True
    assert "ANSWER_PLACEHOLDER" in q["_ingest"]["review_reasons"]
    assert "NO_EMBEDDING" in q["format_payload"]["extraction"]["anomalies"]

    medium_only = {"question_format": "STANDARD_QA", "question_text": "Which river flows through Cairo?",
                   "answer": "Nile"}
    apply_ingest_guard(medium_only, topic="General Knowledge", subtopic="General Trivia", has_embedding=True)
    assert medium_only["_ingest"]["anomalies"] == ["TOPIC_GENERIC"]
    assert "needs_review" not in medium_only["_ingest"]

    assert apply_ingest_guard(None) == []  # a bad input never raises


def test_answers_that_cannot_be_read_out_are_held():
    for answer in ("See image", "see the video.", "Follows….", "Theme Answer!", "Clues:", "Set – 2", "Thank you!", "Get Ready!"):
        assert should_flag_for_review(detect_anomalies(row(answer=answer))), answer
    for answer in ("Settlers of Catan", "Answer to the Ultimate Question", "Source code", "Thank You for the Music"):
        assert not should_flag_for_review(detect_anomalies(row(answer=answer))), answer


def test_promo_and_contact_text_is_held_but_an_address_inside_an_answer_is_not():
    assert "PROMO_SLIDE" in anomaly_codes(row(question_text="We are a Bangalore-based startup. Which river is this?"))
    assert "PROMO_SLIDE" in anomaly_codes(row(question_text="Write to hello@example.com to join"))
    assert "PROMO_SLIDE" not in anomaly_codes(row(question_text="Who wrote to the magazine?", answer="Ajay (ajay@example.com)"))


def test_many_slides_means_merged_except_for_formats_that_run_long():
    assert "SLIDES_MERGED" in anomaly_codes(row(source_slide_range="Slide 25-50"))
    assert "SLIDES_MERGED" not in anomaly_codes(row(source_slide_range="Slide 10-14"))
    assert "SLIDES_MERGED" not in anomaly_codes(row(source_slide_range="Slide 6-20", question_format="THREE_CLUE"))
    assert "SLIDES_MERGED" not in anomaly_codes(row(source_slide_range="Slide 6-20", question_format="CONNECT"))
    assert "SLIDES_MERGED" in anomaly_codes(row(source_slide_range="Slide 6-20", question_format="CONNECT", question_text="x " * 400))


def test_every_holding_code_has_a_reason_in_words():
    assert should_flag_for_review(detect_anomalies(row(answer="See image")))
    assert all(a.code in REASONS for a in detect_anomalies(row(answer="See image", question_text="")) if a.severity == HIGH)


LONG = "This district in Jharkhand became known for one particular kind of crime"


def test_repeats_in_one_deck():
    def pair(a, b, text=LONG):
        return repeated_in_deck([row(question_text=text, answer=a), row(question_text=text, answer=b)])

    assert pair("Jamtara", "See image") == [1]          # only one real answer: keep that one
    assert pair("Jamtara", "jamtara!") == [1]           # same answer: keep the first
    assert pair("Jamtara", "Fastag") == [0, 1]          # an answer is mis-paired: hold both
    assert pair("India", "Japan", text="Any guess on the overall theme of this round today?") == []
    assert pair("India", "Japan", text="Name this country") == []


def test_deck_guard_marks_the_repeats():
    questions = [row(question_text=LONG, answer="Jamtara"), row(question_text=LONG, answer="Fastag"), row()]
    assert apply_deck_guard(questions) == 2
    assert questions[0]["_ingest"] == {"needs_review": True, "review_reasons": ["REPEATED_IN_DECK"]}
    assert "_ingest" not in questions[2]


def test_merged_span_holds_from_seven_slides():
    assert "SLIDES_MERGED" not in anomaly_codes(row(source_slide_range="Slide 10-15"))  # 6 slides
    assert anomaly_codes(row(source_slide_range="Slide 10-16"))["SLIDES_MERGED"] == HIGH  # 7 slides
    assert anomaly_codes(row(source_slide_range="Slide 10-17"))["SLIDES_MERGED"] == HIGH  # 8 slides


def test_merged_span_still_exempts_long_formats():
    for fmt in ("THREE_CLUE", "IMAGE_REVEAL", "LIST_IT", "ARRANGE_ORDER", "LVC"):
        codes = anomaly_codes(row(question_format=fmt, source_slide_range="Slide 10-16", format_payload=GOOD_EXTRACTION))
        assert "SLIDES_MERGED" not in codes, fmt
