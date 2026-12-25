"""Read-only scan of the question bank with ``anomaly_rules``. Used by the report script and the summary endpoint.

Never loads the embedding vector (only ``embedding IS NULL``) and never writes.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.app.models.document import Document
from backend.app.models.question import Question
from backend.app.services.ingestion.anomaly_rules import HIGH, SEVERITY_ORDER, detect_anomalies

_COLUMNS = (
    "id", "document_id", "question_text", "answer", "question_format", "options", "format_payload",
    "question_images", "answer_images", "image_refs", "question_audio", "question_videos", "topic", "subtopic",
    "source_slide_range", "explanation", "visual_clues", "video_refs", "audio_refs",
)


def scan_questions(db: Session, document_id: Optional[str] = None, examples: int = 3, top_docs: int = 10) -> Dict[str, Any]:
    cols = [getattr(Question, c) for c in _COLUMNS] + [Question.embedding.is_(None).label("no_embedding")]
    query = db.query(*cols)
    if document_id:
        query = query.filter(Question.document_id == document_id)

    total = 0
    by_code: Counter = Counter()
    severity_of: Dict[str, str] = {}
    sample: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    per_doc: Counter = Counter()
    per_doc_high: Counter = Counter()
    rows_with_any = rows_with_high = 0

    for r in query.yield_per(500):
        total += 1
        row = {c: getattr(r, c) for c in _COLUMNS}
        found = detect_anomalies(row, has_embedding=not r.no_embedding)
        if not found:
            continue
        rows_with_any += 1
        high = any(a.severity == HIGH for a in found)
        rows_with_high += high
        per_doc[r.document_id] += 1
        per_doc_high[r.document_id] += high
        for a in found:
            by_code[a.code] += 1
            severity_of[a.code] = a.severity
            if len(sample[a.code]) < examples:
                sample[a.code].append({"id": r.id, "text": (r.question_text or "")[:80], "detail": a.detail})

    names = {}
    ids = [d for d, _ in per_doc.most_common(top_docs)]
    if ids:
        names = {d.id: d.title for d in db.query(Document.id, Document.title).filter(Document.id.in_(ids))}

    codes = sorted(by_code, key=lambda c: (SEVERITY_ORDER[severity_of[c]], -by_code[c]))
    return {
        "total": total,
        "rows_with_anomalies": rows_with_any,
        "rows_with_high": rows_with_high,
        "codes": [
            {"code": c, "severity": severity_of[c], "count": by_code[c], "examples": sample[c]} for c in codes
        ],
        "top_documents": [
            {"document_id": d, "title": names.get(d, d), "anomalies": n, "high": per_doc_high[d]}
            for d, n in per_doc.most_common(top_docs)
        ],
    }
