"""Restore truncated Document.title, DeckMetadata.quiz_name, QuestionRepeat & RetrievalSource titles.

Fixes decks like:
  - 'Kumarans Grade 4&5 Finals 2023-24.pptx' where title was overwritten to '24'
  - 'IHS grades 8-10 Finals 2023-24 Final.pptx' -> '24 Final'
  - 'SJ Demo 2026-27.pptx' -> 'SJ Demo -27'
  - 'Columbia Business School ... FINAL_USED.pptx' -> 'USED'

Dry-run by default. Pass --apply to write changes to the database.
Never prints DATABASE_URL or secrets.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple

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


def main() -> int:
    parser = argparse.ArgumentParser(description="Repair truncated deck source titles (dry-run by default).")
    parser.add_argument("--apply", action="store_true", help="Commit changes to the database.")
    args = parser.parse_args()

    _ensure_database_url()

    from sqlalchemy import text
    from backend.app.database import SessionLocal
    from backend.app.models.document import Document
    from backend.app.models.question_meta import DeckMetadata, QuestionRepeat
    from backend.app.models.quiz import GeneratedQuestion, RetrievalSource
    from backend.app.services.ingestion.deck_metadata import (
        clean_deck_display_title,
        is_truncated_deck_title,
        parse_deck_filename,
    )

    db = SessionLocal()
    try:
        if not args.apply:
            try:
                db.execute(text("SET TRANSACTION READ ONLY"))
            except Exception:
                pass

        docs: List[Document] = db.query(Document).all()
        doc_updates: List[Tuple[Document, str, str]] = []
        best_title_by_doc: Dict[str, str] = {}

        for d in docs:
            clean_title = clean_deck_display_title(d.filename, d.title)
            if is_truncated_deck_title(d.title, d.filename) and clean_title and clean_title != (d.title or ""):
                doc_updates.append((d, d.title or "", clean_title))
                best_title_by_doc[d.id] = clean_title
            else:
                best_title_by_doc[d.id] = (d.title or clean_title).strip()

        deck_metas = {m.document_id: m for m in db.query(DeckMetadata).all()}
        meta_updates: List[Tuple[DeckMetadata, str, str]] = []
        for did, m in deck_metas.items():
            d = next((x for x in docs if x.id == did), None)
            if not d:
                continue
            if is_truncated_deck_title(m.quiz_name, d.filename):
                parsed = parse_deck_filename(d.filename, best_title_by_doc[did])
                new_qname = parsed.quiz_name or best_title_by_doc[did]
                if new_qname != (m.quiz_name or ""):
                    meta_updates.append((m, m.quiz_name or "", new_qname))

        doc_by_id = {d.id: d for d in docs}
        repeat_rows = db.query(QuestionRepeat).all()
        repeat_updates: List[Tuple[QuestionRepeat, str, bool, bool]] = []
        for r in repeat_rows:
            if r.document_id and r.document_id in best_title_by_doc:
                best = best_title_by_doc[r.document_id]
                d_obj = doc_by_id.get(r.document_id)
                fname = d_obj.filename if d_obj else None
                need_deck = is_truncated_deck_title(r.deck_title, fname) and best[:255] != (r.deck_title or "")
                need_qname = is_truncated_deck_title(r.quiz_name, fname) and best[:255] != (r.quiz_name or "")
                if need_deck or need_qname:
                    repeat_updates.append((r, best, need_deck, need_qname))

        src_rows = db.query(RetrievalSource).all()
        src_updates: List[Tuple[RetrievalSource, str]] = []
        for s in src_rows:
            if s.document_id and s.document_id in best_title_by_doc:
                best = best_title_by_doc[s.document_id]
                if is_truncated_deck_title(s.document_title) and best != (s.document_title or ""):
                    src_updates.append((s, best))

        # Also check GeneratedQuestion.validation_details.provenance.doc_title
        gq_rows = db.query(GeneratedQuestion).all()
        gq_updates: List[Tuple[GeneratedQuestion, dict, str]] = []
        doc_by_gq: Dict[str, str] = {}
        for s in src_rows:
            if s.generated_question_id and s.document_id in best_title_by_doc:
                doc_by_gq[s.generated_question_id] = best_title_by_doc[s.document_id]
        for gq in gq_rows:
            vd = dict(gq.validation_details or {})
            prov = vd.get("provenance")
            if isinstance(prov, dict) and gq.id in doc_by_gq:
                cur_t = prov.get("doc_title")
                best = doc_by_gq[gq.id]
                if is_truncated_deck_title(cur_t) and best != (cur_t or ""):
                    prov = dict(prov)
                    prov["doc_title"] = best
                    vd["provenance"] = prov
                    gq_updates.append((gq, vd, best))

        mode = "APPLY" if args.apply else "DRY-RUN"
        print(f"=== Repair Truncated Deck Source Titles ({mode}) ===")
        print(f"Documents with truncated title to restore: {len(doc_updates)}")
        for d, old_t, new_t in doc_updates:
            print(f"  - {d.id[:8]} | '{old_t}' -> '{new_t}' (file: {d.filename})")
        print(f"DeckMetadata.quiz_name rows to update: {len(meta_updates)}")
        print(f"QuestionRepeat rows to update: {len(repeat_updates)}")
        print(f"Compiled Quiz RetrievalSource rows to update: {len(src_updates)}")
        print(f"Compiled Quiz provenance JSON rows to update: {len(gq_updates)}")

        if not args.apply:
            return 0

        for d, _, new_t in doc_updates:
            d.title = new_t[:255]
        for m, _, new_qname in meta_updates:
            m.quiz_name = new_qname[:255]
        for r, best, need_deck, need_qname in repeat_updates:
            if need_deck:
                r.deck_title = best[:255]
            if need_qname:
                r.quiz_name = best[:255]
        for s, best in src_updates:
            s.document_title = best[:255]
        for gq, vd, _ in gq_updates:
            gq.validation_details = vd

        db.commit()
        print("Truncated source titles repaired successfully.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
