"""Read-only question bank anomaly report (the standing health number).

    python backend/scripts/anomaly_report.py                  # print a table
    python backend/scripts/anomaly_report.py --json OUT.json  # also save it (keep OUT outside the repo)
    python backend/scripts/anomaly_report.py --document DOC_ID

Needs DATABASE_URL for production. It only runs SELECTs, inside a read-only transaction on Postgres, and never
prints the URL or loads embeddings. Rules live in backend/app/services/ingestion/anomaly_rules.py.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
if (os.environ.get("DATABASE_URL") or "").startswith(("postgres://", "postgresql://")):
    os.environ.setdefault("REQUIRE_POSTGRES", "1")
# Importing backend.app.database runs the whole-vault repair passes unless this is "off" (the default only on Cloud Run).
# A read-only report must never trigger them: they rewrite rows.
os.environ.setdefault("STARTUP_MAINTENANCE_MODE", "off")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", dest="json_out", help="also write the summary to this file")
    ap.add_argument("--document", help="limit to one document id")
    ap.add_argument("--examples", type=int, default=3)
    args = ap.parse_args()

    from sqlalchemy import text

    from backend.app.database import SessionLocal, engine
    from backend.app.services.ingestion.anomaly_scan import scan_questions

    db = SessionLocal()
    try:
        if engine.dialect.name == "postgresql":
            db.execute(text("SET TRANSACTION READ ONLY"))
        print(f"dialect: {engine.dialect.name}")
        s = scan_questions(db, document_id=args.document, examples=args.examples)
    finally:
        db.rollback()
        db.close()

    total = s["total"] or 1
    print(f"questions: {s['total']}   with any anomaly: {s['rows_with_anomalies']}   with a HIGH anomaly: {s['rows_with_high']}")
    print(f"{'severity':8} {'code':28} {'rows':>6} {'%':>6}")
    for c in s["codes"]:
        print(f"{c['severity']:8} {c['code']:28} {c['count']:>6} {100 * c['count'] / total:>5.1f}%")
        for e in c["examples"]:
            print(f"           {e['id']}  {e['text']!r} {e['detail']}")
    print("top documents (anomalies / high):")
    for d in s["top_documents"]:
        print(f"  {d['anomalies']:>5} / {d['high']:<5} {d['title']}")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(s, indent=2), encoding="utf-8")
        print(f"saved {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
