"""Read-only scan of the bank for broken questions, with rules that did not exist before Wave 12.

Runs every existing detect_anomalies() rule plus the new detectors below over every question, splits each hit into
live (trusted: what the quiz builder can pick), Needs Review (not held, not trusted) and held, and writes an Excel
workbook. Nothing is written to the database (SET TRANSACTION READ ONLY). R2 is only HEAD-checked to say whether a
row's source deck is still stored (pass --check-r2 with the PROD R2_* settings in the environment).

    PYTHONPATH=. python backend/scripts/scan_live_corruption.py --prod-trust --out <outside-the-repo>/live_bank_corruption.xlsx \
        [--check-r2] [--json-out summary.json] [--fail-over N]

Scheduled use: run it with --json-out and --fail-over N; the exit code is 2 when the live bank has more broken questions
than N. The workbook holds question text, so keep it out of any public log or artifact (this repo is public).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# ----------------------------------------------------------------------------------------------- new detectors
# Each returns (detail, proposed_clean_value or None, confidence) or None when the row is clean.

_CORRECT = re.compile(r"\(\s*correct(?:\s+answer)?\s*\)", re.I)
_PIPES = re.compile(r"^\s*(?:\|\s*){2,}")
_PIPE_RUN = re.compile(r"(?:\|\s*){2,}")
_MCQ_PREFIX = re.compile(r"^\(?([A-Da-d])[.)]\s+(?![A-Z]\.\s)")
_POINTS = re.compile(r"\bpoints?\s*[:\-]\s*\d+|\[\s*[+\-]?\d+\s*/\s*[+\-]?\d+\s*\]|\(\s*[+\-]\d+\s*/\s*[+\-]\d+\s*\)", re.I)
_ROUND = re.compile(r"(?:^|\n|\s)round\s*\d+\s*[:\-]", re.I)
_SLIDE_N = re.compile(r"^\s*slide\s*\d+\s*$", re.I)
_SEE = re.compile(r"^\s*(?:see|refer(?:\s+to)?)\s+(?:the\s+)?(?:image|picture|pic|video|audio|slide|photo)s?\.?\s*$", re.I)
_FORMAT_WORDS = {"connect", "connects", "list it", "list-it", "image reveal", "stepped clue", "three clue", "mcq",
                 "buzzer", "potpourri", "arrange the order", "visual clue", "video clue", "audio", "answer", "answers",
                 "standard qa", "rapid fire", "kahoot", "hotspot"}


def norm(s: Any) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", str(s or "").lower())).strip()


def d_correct_marker(qt: str, ans: str, **_):
    if not _CORRECT.search(qt):
        return None
    stem = qt.split("?")[0].strip() + "?" if "?" in qt else None
    return ("'(Correct)' marker in the question text: MCQ options and their answer key are merged into the stem",
            stem, "high (stem); options need the source deck")


def d_inline_options(qt: str, ans: str, fmt: str, options, **_):
    """The Hotspot pattern: a question mark, then a run of short option chunks that includes the answer."""
    if fmt == "MCQ" or "?" not in qt or not ans or len(norm(ans)) < 2:
        return None
    tail = qt.rsplit("?", 1)[1]
    t, a = norm(tail), norm(ans)
    if len(t) < 6 or a not in t or t == a or len(t.split()) > 25:
        return None
    if _CORRECT.search(tail) or len(t.split()) >= len(a.split()) + 2:
        return ("Options run on after the question mark and include the answer (an MCQ stored as plain text)",
                qt.rsplit("?", 1)[0].strip() + "?", "high (stem); options need the source deck")
    return None


def d_table_pipes(qt: str, **_):
    if _PIPES.match(qt) or _PIPE_RUN.search(qt[:40]):
        return ("Question text starts with empty-table pipes (the empty-table leak live since 23 Dec)",
                re.sub(r"\s+", " ", _PIPE_RUN.sub(" ", qt)).strip(), "high")
    return None


def d_answer_in_qt(qt: str, ans: str, **_):
    a = norm(ans)
    if len(a) < 4 or not any(c.isalpha() for c in a):
        return None
    if re.search(r"(?<!\w)" + re.escape(a) + r"(?!\w)", norm(qt)):
        return ("The answer appears verbatim in the question text", None, "medium")
    return None


def d_mcq_prefix(ans: str, qt: str = "", **_):
    if _MCQ_PREFIX.match(ans or "") and not re.match(r"^[A-D]\.\s+[A-Z][a-z]+\s+[A-Z][a-z]+\s+(?:Jewellers|& Sons|Ltd|Group|Co)\b", ans or ""):
        rest = _MCQ_PREFIX.sub("", ans, count=1).strip()
        # "C. Rajagopalachari", "B. Pattabhi Sitaramayya": the letter is the person's initial, not an option letter.
        # Without the options in the question text there is nothing to tie the letter to, so a name is left alone.
        if re.match(r"^[A-Z][a-z]", rest) and norm(rest) not in norm(qt or ""):
            return None
        return ("Answer starts with an MCQ letter prefix", rest, "high")
    return None


def d_points_round(qt: str, **_):
    hits = _POINTS.findall(qt) + _ROUND.findall(qt)
    if not hits:
        return None
    clean = _ROUND.sub(" ", _POINTS.sub(" ", qt))
    return (f"Scoring / round artefact in the question text: {', '.join(h.strip() for h in hits)[:60]}",
            re.sub(r"\s+", " ", clean).strip(), "high")


_STUB_QT = re.compile(r"^\W*(?:x\.\s*)?(?:let[\u2019']?s\s+(?:spin|begin|start|play)|who\s+(?:are|r)\s+we|connect(?:\s+to)?|"
                      r"set\s*[-\u2013]?\s*\d+.*|question\s*\d*|q\s*\d+|\d+\.?)\W*$", re.I)


def d_short_or_empty(qt: str, ans: str, **_):
    if not (ans or "").strip():
        return ("Answer is empty", None, "n/a")
    if not norm(qt) or (len(norm(qt)) < 15 and _STUB_QT.match(qt.strip())):
        return (f"Question text is a stub, not a question: {qt.strip()[:30]!r}", None, "n/a")
    return None


def d_options_empty_non_mcq(options, fmt: str, **_):
    if fmt != "MCQ" and isinstance(options, list) and len(options) == 0:
        return ("options = [] on a non-MCQ row (storage default; harmless unless the row is really an MCQ)", None, "n/a")
    return None


def d_placeholder_answer(ans: str, **_):
    a = (ans or "").strip()
    if _SLIDE_N.match(a) or _SEE.match(a) or norm(a) in {"answer", "answers", "connect", "list it", "image reveal",
                                                           "stepped clue", "mcq", "buzzer", "potpourri", "visual clue"}:
        return (f"Answer is a placeholder: {a[:30]!r}", None, "n/a")
    return None


def d_duplicate_options(options, **_):
    if not isinstance(options, list) or len(options) < 2:
        return None
    texts = [norm(o.get("text") if isinstance(o, dict) else o) for o in options]
    texts = [t for t in texts if t]
    if len(set(texts)) < len(texts):
        dedup = list(dict.fromkeys(texts))
        return ("Options repeat within the question", json.dumps(dedup, ensure_ascii=False), "high")
    return None


def d_stub_connect_prompt(qt: str, fmt: str, payload, **_):
    if fmt == "CONNECT" and norm(qt) in {"connect", "connects", "what connects", ""}:
        return ("Picture CONNECT prompt is only 'Connect'", "What connects these?", "high (template; owner approves wording)")
    return None


_LETTERED = re.compile(r"(?:^|\s)A[.)]\s+\S.*?\sB[.)]\s+\S.*?\sC[.)]\s+\S", re.S)


_LETTER_SPLIT = re.compile(r"(?:^|\s)[A-F][.)]\s+")
_POINTS_MARK = re.compile(r"\(\s*\d{1,2}\s*(?:pts?|points?)?\s*\)", re.I)


def _lettered_parts_are_questions(qt: str) -> bool:
    """True when the lettered parts are not MCQ options.

    Multi-part questions letter their sub-questions ("A. Which set of people...? (5) B. What were they refused? (10)"),
    and a quoted MCQ can sit inside a longer stem ("...GPS in it? A. Typewriter B. Television C. Satellite What was
    option D?"). In both cases some lettered part contains a question mark or a points marker. Real options
    ("A. a dry region B. the sweet course...") never do."""
    parts = _LETTER_SPLIT.split(qt)[1:]
    return any("?" in p or _POINTS_MARK.search(p) for p in parts)


def d_lettered_inline_options(qt: str, fmt: str, **_):
    if fmt != "MCQ" and _LETTERED.search(qt) and not _lettered_parts_are_questions(qt):
        return ("Lettered options (A. / B. / C.) are inside the question text: an MCQ stored as plain text",
                re.split(r"(?:^|\s)A[.)]\s", qt, maxsplit=1)[0].strip() or None, "high (stem); options need the source deck")
    return None


_NAV = re.compile(r"^\W*(?:jump\s+to\b|prelim\s+av\b|potpourri\s+av\b|back\s+to\s+(?:menu|home)\b|next\s+round\b)", re.I)


def d_nav_text_leak(qt: str, **_):
    if _NAV.match(qt):
        return ("Navigation / menu text merged into the start of the question", None, "medium")
    return None


_COLLATERAL_QT = re.compile(r"\bsource:\s*https?://|superior\s+online\s+experience|^\W*(?:activity|list\s+of\s+words)\b|"
                            r"example\s+question\s+for\s+all", re.I)


def d_collateral_text(qt: str, **_):
    if _COLLATERAL_QT.search(qt):
        return ("Collateral / activity / source text, not a quiz question", None, "medium")
    return None


NEW = [
    ("CORRECT_MARKER_IN_QT", d_correct_marker, True, False),
    ("INLINE_MCQ_OPTIONS", d_inline_options, True, False),
    ("TABLE_PIPE_PREFIX", d_table_pipes, True, False),
    ("ANSWER_VERBATIM_IN_QT", d_answer_in_qt, False, True),
    ("MCQ_LETTER_PREFIX_ON_ANSWER", d_mcq_prefix, True, False),
    ("POINTS_OR_ROUND_ARTEFACT", d_points_round, True, False),
    ("SHORT_OR_EMPTY_TEXT", d_short_or_empty, False, True),
    ("OPTIONS_EMPTY_NON_MCQ_ROW", d_options_empty_non_mcq, False, False),
    ("PLACEHOLDER_ANSWER", d_placeholder_answer, False, True),
    ("DUPLICATE_OPTIONS", d_duplicate_options, True, False),
    ("STUB_CONNECT_PROMPT", d_stub_connect_prompt, True, False),
    ("LETTERED_INLINE_OPTIONS", d_lettered_inline_options, True, False),
    ("NAV_TEXT_LEAK", d_nav_text_leak, True, True),
    ("COLLATERAL_TEXT", d_collateral_text, False, True),
]   # (code, fn, mechanically fixable, needs a person)
EXTRA = {   # detectors computed outside the per-row loop
    "SHARED_ANSWER_IN_DECK": (False, True),
    "DUPLICATE_SAME_ANSWER_SLIDE": (False, True),
    "FORMAT_OR_ROUND_IN_TOPIC": (True, False),
}
# Sampled precision (owner review, 29 Dec): classes judged mostly noise on LIVE rows are kept in Summary/Rules for
# coverage but left out of the Rows sheet.
NOISE = {"VISUAL_ANSWER_IN_IMAGE": "not a fault: a picture may show the answer or the company (owner rule, 31 Dec 2026)",
         "DEICTIC_SLIDE_REF": "noise: sampled rows are fine questions", "VISUAL_ANSWER_PARTIAL_OCR":
         "noise: same description-as-OCR bug as C1", "TOPIC_GENERIC": "not a broken question (generic topic only)",
         "TEXT_TOO_SHORT": "noise: short but valid prompts", "SHARED_ANSWER_IN_DECK": "mostly genuine repeats",
         "ANSWER_IN_QUESTION": "overlaps the MCQ classes; the rest is mixed", "ANSWER_VERBATIM_IN_QT":
         "overlaps the MCQ and collateral classes; the rest is mixed"}
# Existing detect_anomalies codes: rough fixability for the Summary sheet.
EXISTING_FIX = {"ANSWER_PREFIX_LEAK": True, "INLINE_META_LEAK": True, "TOPIC_IS_FORMAT_LABEL": True,
                "OPTIONS_EMPTY_NON_MCQ": False, "PICTURE_OVERLAP": True}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--lvc-ids", default=None,
                    help="JSON list of question ids to mark as LVC; default: the LVC round detector on stored slides")
    ap.add_argument("--hotspot6", default="7a154a01,b3bbca57,9298436a,671005e8,618b507c,a24a83bf")
    ap.add_argument("--check-r2", action="store_true")
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--fail-over", type=int, default=None,
                    help="exit 2 when more than this many live questions have a fault (for a scheduled check)")
    ap.add_argument("--prod-trust", action="store_true",
                    help="compute Trusted with the deployed rules: ignore unshipped local hotspot entries")
    args = ap.parse_args()
    os.environ.setdefault("REQUIRE_POSTGRES", "1")
    os.environ.setdefault("STARTUP_MAINTENANCE_MODE", "off")
    out = Path(args.out)
    if REPO_ROOT in out.resolve().parents:
        raise SystemExit("--out must be outside the repo")

    import backend.app.services.ingestion.anomaly_rules as ar  # noqa  (import order)
    from sqlalchemy import text
    from backend.app.database import SessionLocal
    from backend.app.models.document import Document
    from backend.app.models.question import Question
    from backend.app.services.review_queue import _UNTRUSTED_SUBTOPICS, trusted_question_clause
    from backend.app.services.tagging.qshala_rules import is_format_or_round_label

    if args.prod_trust:
        import backend.app.services.review_queue as rq
        rq._UNTRUSTED_SUBTOPICS = tuple(x for x in rq._UNTRUSTED_SUBTOPICS if "hot" not in x)
        from backend.app.services.review_queue import trusted_question_clause  # noqa: F811
    db = SessionLocal()
    if db.get_bind().dialect.name != "postgresql":
        raise SystemExit("refusing to run: not connected to Postgres")
    db.execute(text("SET TRANSACTION READ ONLY"))
    trusted = {r[0] for r in db.query(Question.id).filter(trusted_question_clause())}
    emb = {r[0] for r in db.execute(text("SELECT id FROM questions WHERE embedding IS NOT NULL"))}
    docs = {d.id: d for d in db.query(Document).all()}
    if args.lvc_ids:
        lvc = set(json.loads(Path(args.lvc_ids).read_text()))
    else:
        from backend.app.services.ingestion.lvc import lvc_question_ids
        lvc = set(lvc_question_ids(db))             # rows inside an LVC round (round level, not whole decks)
    live_tag = {}
    for qid, l1, l2, st, ca in db.execute(text("SELECT question_id, topic_l1, subtopic_l2, status, created_at FROM qshala_tags "
                                               "WHERE status IN ('confirmed','draft')")):
        k = (st == "confirmed", ca)
        if qid not in live_tag or k > live_tag[qid][0]:
            live_tag[qid] = (k, l1, l2)
    bad_sub = set(_UNTRUSTED_SUBTOPICS)
    clean_lbl = lambda v: (v or "").strip().lower().replace("\u2018", "'").replace("\u2019", "'")

    questions = db.query(Question).all()
    hits: Dict[str, List[Dict[str, Any]]] = defaultdict(list)     # code -> hit rows
    bucket_of: Dict[str, str] = {}
    rows_by_id: Dict[str, Any] = {}
    for q in questions:
        b = "held" if q.format_needs_review else ("live" if q.id in trusted else "needs_review")
        bucket_of[q.id] = b
        rows_by_id[q.id] = q
        qt, ans, fmt = q.question_text or "", q.answer or "", q.question_format or ""
        p = q.format_payload if isinstance(q.format_payload, dict) else {}
        for a in ar.detect_anomalies(q, has_embedding=q.id in emb):
            hits["EXISTING:" + a.code].append({"id": q.id, "detail": f"[{a.severity}] {ar.REASONS.get(a.code, a.code)} {a.detail or ''}".strip(),
                                               "proposed": None, "confidence": "", "severity": a.severity})
        for code, fn, _fx, _p in NEW:
            r = fn(qt=qt, ans=ans, fmt=fmt, options=q.options, payload=p)
            if r:
                hits[code].append({"id": q.id, "detail": r[0], "proposed": r[1], "confidence": r[2]})
        lt = live_tag.get(q.id)
        vals = {"topic": q.topic, "subtopic": q.subtopic, "tag topic": lt[1] if lt else None, "tag subtopic": lt[2] if lt else None}
        bad = [f"{k}={v!r}" for k, v in vals.items() if v and (clean_lbl(v) in bad_sub or is_format_or_round_label(v)
                                                                  or re.match(r"^hot\s?spots?(?:\s+round)?$", clean_lbl(v)))]
        if bad:
            hits["FORMAT_OR_ROUND_IN_TOPIC"].append({"id": q.id, "detail": "Round/format name used as a topic: " + "; ".join(bad)[:120],
                                                     "proposed": "re-tag from the answer (rule-based classify_taxonomy, then a person checks)",
                                                     "confidence": "medium"})
    # shared answers in one deck
    by_deck_ans = defaultdict(list)
    for q in questions:
        a = norm(q.answer)
        if len(a) >= 2 and q.document_id:
            by_deck_ans[(q.document_id, a)].append(q)
    for (_d, a), qs in by_deck_ans.items():
        if len(qs) < 2:
            continue
        ends = Counter(re.findall(r"\d+", x.source_slide_range or "")[-1:][0] if re.findall(r"\d+", x.source_slide_range or "") else None for x in qs)
        same_end = max(ends.values()) >= 2 and None not in ends
        for q in qs:
            hits["DUPLICATE_SAME_ANSWER_SLIDE" if same_end else "SHARED_ANSWER_IN_DECK"].append({
                "id": q.id, "detail": f"{len(qs)} questions in this deck share the answer {a[:30]!r}"
                + (" and end on the same slide (written-round symptom)" if same_end else " (could be a genuine repeat)"),
                "proposed": None, "confidence": "high" if same_end else "low"})

    # R2 availability (HEAD only)
    src_ok: Dict[str, Optional[bool]] = {}
    flagged_docs = {rows_by_id[h["id"]].document_id for code, hs in hits.items() for h in hs if bucket_of[h["id"]] == "live"}
    if args.check_r2:
        from backend.app.services.storage.r2_storage import get_media_storage
        import boto3
        from botocore.config import Config
        from concurrent.futures import ThreadPoolExecutor
        r2 = get_media_storage()
        cli = boto3.client("s3", endpoint_url=f"https://{r2.account_id}.r2.cloudflarestorage.com",
                           aws_access_key_id=r2.access_key_id, aws_secret_access_key=r2.secret_access_key,
                           config=Config(connect_timeout=5, read_timeout=10, retries={"max_attempts": 2}))

        def _head(did):
            d = docs.get(did)
            if not d:
                return did, None
            ext = os.path.splitext(d.storage_path or d.filename or "")[1] or ".pptx"
            try:
                cli.head_object(Bucket=r2.bucket_name, Key=f"raw-uploads/{did}{ext}")
                return did, True
            except Exception as e:
                return did, (False if "404" in str(e) or "Not Found" in str(e) else None)
        with ThreadPoolExecutor(16) as ex:
            src_ok.update(dict(ex.map(_head, list(flagged_docs))))
    db.rollback()

    # ------------------------------------------------------------------ workbook
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment
    from openpyxl.utils import get_column_letter
    wb = Workbook()

    new_codes = {c for c, *_ in NEW} | set(EXTRA)
    fix = {c: (fx, pp) for c, _f, fx, pp in NEW}
    fix.update(EXTRA)
    summary = []
    for code, hs in hits.items():
        b = Counter(bucket_of[h["id"]] for h in hs)
        short = code.replace("EXISTING:", "")
        fx, pp = fix.get(code, (EXISTING_FIX.get(short, False), not EXISTING_FIX.get(short, False)))
        summary.append((short, b["live"], "N" if code in new_codes else "Y", "Y" if fx else "N", "Y" if pp else "N",
                        b["needs_review"], b["held"], NOISE.get(short, "real (sampled)")))
    summary.sort(key=lambda r: -r[1])

    ws = wb.active
    ws.title = "Summary"
    ws.append(["fault class", "live rows", "rule existed before tonight (Y/N)", "mechanically fixable (Y/N)",
               "needs a person (Y/N)", "context: Needs Review rows (not held)", "context: held rows",
               "sampled precision on live rows"])
    for r in summary:
        ws.append(list(r))

    live_rows = []
    for code, hs in hits.items():
        for h in hs:
            if bucket_of[h["id"]] != "live" or code.replace("EXISTING:", "") in NOISE:
                continue
            q = rows_by_id[h["id"]]
            d = docs.get(q.document_id)
            live_rows.append({"id": q.id, "deck": d.title if d else None, "range": q.source_slide_range, "fmt": q.question_format,
                              "qt": q.question_text, "ans": q.answer, "code": code.replace("EXISTING:", ""), "detail": h["detail"],
                              "proposed": h["proposed"], "confidence": h["confidence"],
                              "src": {True: "Y", False: "N"}.get(src_ok.get(q.document_id), "?"),
                              "lvc": "Y" if q.id in lvc else "N"})
    # one row per question: classes joined
    per_q: Dict[str, Dict[str, Any]] = {}
    for r in live_rows:
        e = per_q.setdefault(r["id"], dict(r, codes=[], details=[], proposals=[], confs=[]))
        e["codes"].append(r["code"]); e["details"].append(r["detail"])
        if r["proposed"]:
            e["proposals"].append(f"{r['code']}: {r['proposed']}")
        if r["confidence"]:
            e["confs"].append(f"{r['code']}: {r['confidence']}")
    ws2 = wb.create_sheet("Rows")
    ws2.append(["question_id", "deck", "slide range", "question_format", "current question_text", "current answer",
                "fault class(es)", "what is wrong (one line each)", "proposed clean value", "confidence",
                "source .pptx available (Y/N)", "in an LVC round (Y/N)"])
    for e in sorted(per_q.values(), key=lambda e: (sorted(e["codes"])[0], e["deck"] or "")):
        ws2.append([e["id"], e["deck"], e["range"], e["fmt"], e["qt"], e["ans"], "; ".join(sorted(set(e["codes"]))),
                    " | ".join(dict.fromkeys(e["details"])), " | ".join(e["proposals"]), " | ".join(e["confs"]), e["src"], e["lvc"]])

    ws3 = wb.create_sheet("Rules")
    ws3.append(["rule", "new tonight (Y/N)", "live rows caught", "Needs Review rows caught", "held rows caught", "total caught"])
    all_codes = {"EXISTING:" + c for c in ar.REASONS} | set(hits) | new_codes
    for code in sorted(all_codes, key=lambda c: (c.startswith("EXISTING:"), c)):
        b = Counter(bucket_of[h["id"]] for h in hits.get(code, []))
        ws3.append([code.replace("EXISTING:", ""), "N" if code.startswith("EXISTING:") else "Y", b["live"], b["needs_review"],
                    b["held"], sum(b.values())])

    ws4 = wb.create_sheet("Hotspot6")
    ws4.append(["question_id", "status", "duplicate_status", "question_format", "slide range", "topic / subtopic",
                "question_text", "answer", "options", "rules tripped (all, any severity)", "proposed clean stem"])
    six = [p.strip() for p in args.hotspot6.split(",") if p.strip()]
    for q in questions:
        if q.id[:8] not in six:
            continue
        tripped = [c.replace("EXISTING:", "") for c, hs in hits.items() if any(h["id"] == q.id for h in hs)]
        stem = next((h["proposed"] for c in ("CORRECT_MARKER_IN_QT", "INLINE_MCQ_OPTIONS") for h in hits.get(c, []) if h["id"] == q.id), None)
        ws4.append([q.id, bucket_of[q.id], q.duplicate_status, q.question_format, q.source_slide_range,
                    f"{q.topic} / {q.subtopic}", q.question_text, q.answer, json.dumps(q.options), ", ".join(sorted(tripped)), stem])

    for w in wb.worksheets:
        w.freeze_panes = "A2"
        for c in w[1]:
            c.font = Font(bold=True)
        for i, col in enumerate(w.columns, start=1):
            width = min(60, max(10, max(len(str(c.value or "")) for c in list(col)[:200]) + 2))
            w.column_dimensions[get_column_letter(i)].width = width
        for row in w.iter_rows(min_row=2):
            for c in row:
                c.alignment = Alignment(wrap_text=False, vertical="top")
    wb.save(out)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps({"summary": summary, "live_questions": len(per_q),
                                                   "live_total": sum(1 for b in bucket_of.values() if b == "live")}, default=str))
    print(f"live questions with a fault: {len(per_q)} of {sum(1 for b in bucket_of.values() if b == 'live')} live")
    for r in summary[:40]:
        print(f"  {r[0]:<34} live={r[1]:<5} existed={r[2]} fixable={r[3]} person={r[4]} | needs_review={r[5]} held={r[6]}")
    print("saved", out)
    if args.fail_over is not None and len(per_q) > args.fail_over:
        print(f"FAIL: {len(per_q)} live questions with a fault > {args.fail_over}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
