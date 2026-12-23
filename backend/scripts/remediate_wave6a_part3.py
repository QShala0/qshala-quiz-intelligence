"""Wave 6A Part 3 Neon Remediation (Dry-Run by default via SET TRANSACTION READ ONLY; --apply to persist):
1. Strip speaker-note answer leaks from CONNECT question_text / item_labels (moving stripped notes to explanation when helpful)
2. Normalize answers & text via canonical_gate (double MCQ prefixes, stray trailing commas, standard formats)
3. Reconcile question_format <-> format_payload.type (~1,859 format drifts, preserving all primary-key UUIDs)
4. Sync LIST_IT q.options with structured format_payload.options where drifted
5. Quarantine newly caught non-visual HIGH anomalies (collateral, PDF non-questions, verbatim-slice answers,
   answer-is-question, orderless ARRANGE_ORDER, incomplete STEPPED/IMAGE_REVEAL/MCQ, truncated text, extraction.needs_review)
6. Sync QshalaQuestionMetadata.media_type + question_format
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _ensure_database_url() -> None:
    if os.environ.get("DATABASE_URL"):
        return
    gcloud = "gcloud.cmd" if os.name == "nt" else "gcloud"
    url = subprocess.check_output(
        [gcloud, "secrets", "versions", "access", "latest", "--secret=DATABASE_URL"],
        text=True,
        stderr=subprocess.DEVNULL,
    ).strip()
    if not url:
        raise RuntimeError("Could not load DATABASE_URL from env or gcloud secrets.")
    os.environ["DATABASE_URL"] = url
    os.environ.setdefault("REQUIRE_POSTGRES", "1")
    os.environ.setdefault("STARTUP_MAINTENANCE_MODE", "off")


_ANS_LINE_RE = re.compile(r"^(?:answer|ans|solution)\s*[:\-\u2013\u2014]", re.IGNORECASE)


def _strip_connect_answer_leaks(q: Any) -> bool:
    """Remove answer-leaking speaker notes from CONNECT item_labels / text_hint / question_text."""
    if (q.question_format or "") not in ("CONNECT", "CONNECT_4"):
        return False
    ans = (q.answer or "").strip()
    if len(ans) < 4:
        return False
    fp = copy.deepcopy(q.format_payload) if isinstance(q.format_payload, dict) else None
    if not fp:
        return False

    ans_rx = re.compile(r"(?<!\w)" + re.escape(ans) + r"(?!\w)", re.IGNORECASE)
    changed = False
    leaked_notes: List[str] = []

    raw_labels = fp.get("item_labels")
    clean_labels: List[str] = []
    had_speaker_labels = isinstance(raw_labels, list) and len(raw_labels) > 0
    if had_speaker_labels:
        for item in raw_labels:
            if not isinstance(item, str):
                continue
            s = item.strip()
            if _ANS_LINE_RE.match(s) or ans_rx.search(s):
                leaked_notes.append(s)
                changed = True
            elif s:
                clean_labels.append(s)
        if changed:
            fp["item_labels"] = clean_labels

    hint = fp.get("text_hint")
    clean_hint = hint.strip() if isinstance(hint, str) else ""
    if clean_hint and (_ANS_LINE_RE.match(clean_hint) or ans_rx.search(clean_hint)):
        # Only strip multiline/comma speaker-note leaks from text_hint when item_labels or multiline existed;
        # leave single-sentence prompts intact so broken ones are caught cleanly by anomaly rules.
        if "\n" in clean_hint or "," in clean_hint:
            kept_parts = [
                p.strip()
                for p in re.split(r"[\n,]+", clean_hint)
                if p.strip() and not _ANS_LINE_RE.match(p.strip()) and not ans_rx.search(p.strip())
            ]
            new_hint = ", ".join(kept_parts)
            if new_hint != clean_hint and len(new_hint) >= 12:
                fp["text_hint"] = new_hint
                clean_hint = new_hint
                changed = True

    qt = (q.question_text or "").strip()
    if ans_rx.search(qt) and (had_speaker_labels or "\n" in qt):
        if clean_hint or clean_labels:
            rebuilt = " ".join(x for x in [clean_hint, ", ".join(clean_labels)] if x).strip()
            if ans_rx.search(rebuilt):
                if had_speaker_labels:
                    rebuilt = "What connects these?"
                else:
                    rebuilt = qt
        else:
            kept_qt = [
                p.strip()
                for p in re.split(r"[\n,]+", qt)
                if p.strip() and not _ANS_LINE_RE.match(p.strip()) and not ans_rx.search(p.strip())
            ]
            rebuilt = ", ".join(kept_qt).strip() or ("What connects these?" if had_speaker_labels else qt)
        if rebuilt != qt:
            q.question_text = rebuilt
            changed = True

    if changed:
        q.format_payload = fp
        if leaked_notes:
            expl = (q.explanation or "").strip()
            note_add = " | ".join(leaked_notes)
            if note_add and note_add not in expl:
                q.explanation = f"{expl}\n{note_add}".strip() if expl else note_add
    return changed


def run_remediation(db: Any, apply: bool = False) -> Dict[str, Any]:
    from sqlalchemy import text
    from sqlalchemy.orm import defer
    from backend.app.models.qshala_tag import QshalaQuestionMetadata
    from backend.app.models.question import Question
    from backend.app.services.ingestion.canonical_gate import canonicalize_question_orm
    from backend.app.services.question_meta_service import infer_media_type

    if not apply:
        try:
            db.execute(text("SET TRANSACTION READ ONLY"))
        except Exception:
            pass

    has_emb_ids = {r[0] for r in db.query(Question.id).filter(Question.embedding.isnot(None)).all()}
    meta_by_qid = {m.question_id: m for m in db.query(QshalaQuestionMetadata).all()}
    questions = db.query(Question).options(defer(Question.embedding)).all()

    stats: Counter = Counter()
    newly_flagged_codes: Counter = Counter()
    newly_flagged_samples: List[Dict[str, Any]] = []
    drift_fixed_pairs: Counter = Counter()
    connect_echo_samples: List[str] = []

    for q in questions:
        orig_fmt = q.question_format
        orig_fp_type = q.format_payload.get("type") if isinstance(q.format_payload, dict) else None
        orig_rev = bool(q.format_needs_review)
        orig_qt = q.question_text
        orig_ans = q.answer
        orig_hash = q.content_hash
        orig_anom = list(q.anomalies_json or [])

        # Step 1: Clean placeholder CONNECT payloads mistakenly sitting on STANDARD_QA rows
        if (
            q.question_format == "STANDARD_QA"
            and isinstance(q.format_payload, dict)
            and q.format_payload.get("type") == "CONNECT"
            and not isinstance(q.format_payload.get("items"), list)
        ):
            q.format_payload = {"type": "STANDARD_QA"}
            stats["bogus_std_connect_payload_reset"] += 1

        # Step 2: Strip leaked speaker notes / answers from CONNECT rows
        if _strip_connect_answer_leaks(q):
            stats["connect_leaks_stripped"] += 1
            if len(connect_echo_samples) < 10:
                connect_echo_samples.append(f"{q.id}: {q.question_text[:60]!r}")

        # Step 3: Sync LIST_IT q.options with structured payload options where drifted
        if q.question_format == "LIST_IT" and isinstance(q.format_payload, dict):
            fp_opts = q.format_payload.get("options")
            if (
                isinstance(fp_opts, list)
                and len(fp_opts) > 0
                and all(isinstance(o, dict) and o.get("text") for o in fp_opts)
            ):
                canon_opts = [str(o["text"]).strip() for o in fp_opts]
                if (q.options or []) != canon_opts and not any(
                    isinstance(o, str) and " | " in o for o in (q.options or [])
                ):
                    q.options = canon_opts
                    stats["list_it_options_synced"] += 1

        # Step 4: Normalize "Example Question" STILL in LIVE slot
        if (q.slot or "LIVE") == "LIVE" and re.search(r"\bexample\s+question\b", q.question_text or "", re.IGNORECASE):
            q.slot = "EXAMPLE"
            stats["example_slots_fixed"] += 1

        # Step 5: Preserve explicit human-reviewed release unless row was newly broken
        is_reviewed = (
            isinstance(q.format_payload, dict)
            and isinstance(q.format_payload.get("extraction"), dict)
            and q.format_payload["extraction"].get("reviewed") is True
        )
        codes = canonicalize_question_orm(
            q,
            has_embedding=(q.id in has_emb_ids),
            preserve_human_release=is_reviewed,
        )

        # Sync QshalaQuestionMetadata
        m = meta_by_qid.get(q.id)
        if m is not None:
            new_mt = infer_media_type(q)
            if "media_type" not in (m.manual_fields or []) and (m.media_type or "NONE").upper() != new_mt:
                m.media_type = new_mt
                stats["meta_media_type_synced"] += 1
            if "question_format" not in (m.manual_fields or []) and m.question_format != q.question_format:
                m.question_format = q.question_format
                stats["meta_format_synced"] += 1

        new_fp_type = q.format_payload.get("type") if isinstance(q.format_payload, dict) else None
        if orig_fp_type and orig_fmt != orig_fp_type and q.question_format == new_fp_type:
            stats["format_payload_drift_fixed"] += 1
            drift_fixed_pairs[f"{orig_fmt}/{orig_fp_type} -> {q.question_format}"] += 1
        if q.question_text != orig_qt or q.answer != orig_ans:
            stats["text_or_answer_normalized"] += 1
        if q.content_hash != orig_hash:
            stats["content_hash_updated"] += 1
        if list(q.anomalies_json or []) != orig_anom:
            stats["anomalies_json_updated"] += 1
        if not orig_rev and bool(q.format_needs_review):
            stats["newly_quarantined_to_review"] += 1
            for c in codes:
                newly_flagged_codes[c] += 1
            if len(newly_flagged_samples) < 25:
                newly_flagged_samples.append({
                    "id": q.id,
                    "fmt": q.question_format,
                    "qt": (q.question_text or "")[:60],
                    "ans": (q.answer or "")[:40],
                    "codes": codes,
                })

    if apply:
        db.commit()
    else:
        db.rollback()

    return {
        "mode": "apply" if apply else "dry_run",
        "total_scanned": len(questions),
        "stats": dict(stats),
        "newly_flagged_codes": dict(newly_flagged_codes.most_common()),
        "drift_fixed_pairs": dict(drift_fixed_pairs.most_common()),
        "connect_echo_samples": connect_echo_samples,
        "newly_flagged_samples": newly_flagged_samples,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 6A Part 3 remediation")
    parser.add_argument("--apply", action="store_true", help="Persist changes to database (default: dry-run)")
    parser.add_argument("--dry-run", action="store_true", help="Run read-only audit and preview changes")
    args = parser.parse_args()
    apply = bool(args.apply and not args.dry_run)

    _ensure_database_url()
    from backend.app.database import SessionLocal

    db = SessionLocal()
    try:
        report = run_remediation(db, apply=apply)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
