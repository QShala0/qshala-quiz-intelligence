"""Test helper: give questions a person-confirmed topic tag.

Generated quizzes only use trusted questions (see services/review_queue.py), so a test that builds a quiz from questions
it created itself must tag them. The caller commits.
"""
from backend.app.models.qshala_tag import QshalaTag


def trust(db, *question_ids, topic="General", subtopic="Trivia"):
    for qid in question_ids:
        db.add(QshalaTag(question_id=qid, taxonomy_version="v6", source="HUMAN", status="confirmed", topic_l1=topic,
                         subtopic_l2=subtopic, fit="good", confidence=0.95, verified_by="quizmaster"))
