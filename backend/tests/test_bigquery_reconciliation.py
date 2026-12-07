"""Unit tests for BigQuery billing_export reconciliation and platform-only scope."""
from datetime import date, datetime, timezone

from fastapi.testclient import TestClient

from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.services.costs.bigquery_reconciliation import (
    aggregate_billing_export_rows,
    build_platform_billing_sql,
    reconcile_platform_costs,
)
from backend.app.services.costs.ledger import record_event


def test_build_platform_billing_sql_has_explicit_service_filters():
    """SQL must filter explicitly by allowed platform services and never select all services."""
    sql = build_platform_billing_sql(start_date=date(2026, 11, 24), end_date=date(2026, 12, 6))
    assert "service.description IN ('Cloud Run', 'Artifact Registry', 'Cloud Build', 'Cloud Storage', 'Secret Manager', 'Cloud Monitoring', 'Cloud Logging')" in sql
    assert "project.id = 'gen-lang-client-0400538372' AND service.description = 'Gemini API'" in sql
    assert "Compute Engine" not in sql


def test_reconciliation_excludes_compute_engine_networking_vm_manager():
    """Given billing-export rows with Compute Engine, Networking, and VM Manager, reconciliation excludes them."""
    mixed_rows = [
        {"project_id": "gen-lang-client-0400538372", "service": "Gemini API", "currency": "INR", "gross_cost": 451.73, "net_cost": 451.73, "min_day": "2026-11-24", "max_day": "2026-12-06"},
        {"project_id": "qshala-quiz", "service": "Cloud Run", "currency": "INR", "gross_cost": 2719.80, "net_cost": 2302.54, "min_day": "2026-11-24", "max_day": "2026-12-06"},
        {"project_id": "qshala-quiz", "service": "Artifact Registry", "currency": "INR", "gross_cost": 145.60, "net_cost": 145.60, "min_day": "2026-11-24", "max_day": "2026-12-06"},
        # Non-platform services that MUST be excluded:
        {"project_id": "qshala-quiz", "service": "Compute Engine", "currency": "INR", "gross_cost": 5755.48, "net_cost": 5755.48, "min_day": "2026-11-24", "max_day": "2026-12-06"},
        {"project_id": "qshala-quiz", "service": "Networking", "currency": "INR", "gross_cost": 120.00, "net_cost": 120.00, "min_day": "2026-11-24", "max_day": "2026-12-06"},
        {"project_id": "qshala-quiz", "service": "VM Manager", "currency": "INR", "gross_cost": 50.00, "net_cost": 50.00, "min_day": "2026-11-24", "max_day": "2026-12-06"},
        {"project_id": "qshala-quiz", "service": "Invoice", "currency": "INR", "gross_cost": 4537.23, "net_cost": 4537.23, "min_day": "2026-11-24", "max_day": "2026-12-06"},
    ]

    agg = aggregate_billing_export_rows(mixed_rows)
    assert agg["gemini_billed_net_inr"] == 451.73
    assert agg["cloud_run_billed_net_inr"] == 2302.54
    assert agg["platform_other_billed_inr"] == 145.60
    assert agg["total_platform_billed_net_inr"] == round(451.73 + 2302.54 + 145.60, 2)
    assert "Compute Engine" not in agg["by_service"]
    assert "Networking" not in agg["by_service"]
    assert "VM Manager" not in agg["by_service"]
    assert "Invoice" not in agg["by_service"]

    # Also test reconcile_platform_costs end-to-end with metered DB rows
    record_event(
        category="gemini",
        operation="ingest_vision",
        cost_usd=4.0,
        cost_inr=400.0,
        occurred_at=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        dedupe_key="test-bq-gem-1",
    )
    record_event(
        category="cloud_run_service",
        operation="daily_instance_time",
        cost_usd=24.0,
        cost_inr=2332.54,
        occurred_at=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        dedupe_key="test-bq-cr-1",
    )

    db = SessionLocal()
    try:
        rec = reconcile_platform_costs(db, start_date=date(2026, 11, 24), end_date=date(2026, 12, 6), billing_rows=mixed_rows)
        assert rec["scope"] == "platform_only"
        assert rec["gemini"]["billed_net_inr"] == 451.73
        assert rec["gemini"]["metered_inr"] >= 400.0
        assert rec["cloud_run"]["billed_net_inr"] == 2302.54
        assert rec["total_platform_billed_net_inr"] == 2899.87
    finally:
        db.close()


def test_invoice_rejects_compute_engine_or_project_wide_note():
    """POST /costs/invoices rejects notes referencing Compute Engine or project-wide totals."""
    from backend.app.models.auth import AuthUser
    from backend.app.services.auth.dependencies import require_admin

    app.dependency_overrides[require_admin] = lambda: AuthUser(id="admin-1", email="admin@qshala.com", role="admin", status="active")
    client = TestClient(app)
    try:
        res = client.post(
            "/costs/invoices",
            json={
                "category": "cloud_run_service",
                "period": "2026-11",
                "amount": 10000.0,
                "currency": "INR",
                "gst": 0.0,
                "note": "Project-wide total including Compute Engine VMs",
            },
        )
        assert res.status_code == 400
        assert "platform-only" in res.json()["detail"].lower()
    finally:
        app.dependency_overrides.pop(require_admin, None)


def test_gemini_daily_and_model_reconciliation_and_headline_preference():
    """Reconciliation returns daily and per-model Gemini gaps; simple/summary prefer billed for exported days."""
    from backend.app.services.costs.aggregation import get_simple_costs, invalidate_costs_cache
    from backend.app.services.costs.bigquery_reconciliation import sync_gemini_billed_events

    sku_rows = [
        {"day": "2026-12-01", "sku": "Generate content output token count gemini 3.5 flash lite text", "net_cost": 47.85},
        {"day": "2026-12-01", "sku": "Generate content input token count gemini 3.5 flash lite text", "net_cost": 12.15},
    ]
    mixed_rows = [
        {"project_id": "gen-lang-client-0400538372", "service": "Gemini API", "currency": "INR", "gross_cost": 60.0, "net_cost": 60.0, "min_day": "2026-12-01", "max_day": "2026-12-02"},
    ]

    # Day 1 (exported): measured=50.0, billed=60.0. Day 2 (not yet exported): measured=10.0
    record_event(
        category="gemini", operation="ingest_tagging", model="gemini-3.5-flash-lite",
        cost_usd=0.5, cost_inr=50.0, period="2026-12",
        occurred_at=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc), dedupe_key="test-gem-d1",
    )
    record_event(
        category="gemini", operation="quiz_curator", model="gemini-3.5-flash-lite",
        cost_usd=0.1, cost_inr=10.0, period="2026-12",
        occurred_at=datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc), dedupe_key="test-gem-d2",
    )
    sync_gemini_billed_events(gemini_sku_rows=sku_rows)

    db = SessionLocal()
    try:
        rec = reconcile_platform_costs(db, start_date=date(2026, 12, 1), end_date=date(2026, 12, 2), billing_rows=mixed_rows, gemini_sku_rows=sku_rows)
        assert len(rec["gemini_daily"]) == 2
        d1 = next(x for x in rec["gemini_daily"] if x["day"] == "2026-12-01")
        assert d1["billed_net_inr"] == 60.0
        assert d1["metered_inr"] >= 50.0
        assert any(m["model"] == "gemini-3.5-flash-lite" for m in rec["gemini_by_model"])

        invalidate_costs_cache()
        simple = get_simple_costs(db, period="2026-12")
        # Exported Dec 1 uses 60.0 (not 50.0) + unexported Dec 2 uses 10.0 = 70.0
        assert abs(simple["gemini"] - 70.0) < 0.01
    finally:
        db.close()


def test_worker_nested_cost_scope_records_all_ingestion_stages():
    """Nested worker + pipeline cost_scope flushes vision, tagging, and embedding to cost_events."""
    from backend.app.models.cost import CostEvent
    from backend.app.services.ai.gemini_provider import record_usage
    from backend.app.services.costs.ledger import cost_scope

    doc_id = "doc-nested-worker-test"
    job_id = "job-nested-worker-test"
    with cost_scope(document_id=doc_id, job_id=job_id):
        with cost_scope(document_id=doc_id):
            record_usage("vision", {"in": 1000, "out": 100}, model="gemini-3.5-flash-lite")
            record_usage("tagging", {"in": 2000, "out": 300}, model="gemini-3.5-flash-lite")
            record_usage("embedding", {"in": 500, "calls": 1}, model="gemini-embedding-001")

    db = SessionLocal()
    try:
        ops = {
            r.operation
            for r in db.query(CostEvent).filter(CostEvent.document_id == doc_id, CostEvent.category == "gemini").all()
        }
        assert ops == {"ingest_vision", "ingest_tagging", "ingest_embedding"}
    finally:
        db.close()


def test_backfill_skips_documents_with_existing_scope_rows():
    """backfill_cost_events must skip ingestion_usage rows for documents that already have scope: ingest_* rows."""
    from backend.app.models.usage import IngestionUsage
    from backend.scripts.backfill_cost_events import generate_backfill_events

    doc_with_scope = "doc-already-scoped"
    doc_missing_scope = "doc-missing-scope"
    record_event(
        category="gemini",
        operation="ingest_vision",
        model="gemini-3.5-flash-lite",
        document_id=doc_with_scope,
        units={"tokens_in": 1000, "tokens_out": 100, "calls": 1},
        dedupe_key=f"scope:{doc_with_scope}:run1:job1:ingest_vision:gemini-3.5-flash-lite:False",
    )

    db = SessionLocal()
    try:
        db.add(IngestionUsage(document_id=doc_with_scope, stage="vision", model="gemini-3.5-flash-lite", calls=1, tokens_in=1000, tokens_out=100))
        db.add(IngestionUsage(document_id=doc_missing_scope, stage="vision", model="gemini-3.5-flash-lite", calls=1, tokens_in=2000, tokens_out=200))
        db.commit()

        events, stats = generate_backfill_events(db)
        doc_ids_in_backfill = {e.get("document_id") for e in events if e.get("operation") == "ingest_vision"}
        assert doc_with_scope not in doc_ids_in_backfill
        assert doc_missing_scope in doc_ids_in_backfill
        assert stats["already_exists_skipped"] >= 1
    finally:
        db.close()
