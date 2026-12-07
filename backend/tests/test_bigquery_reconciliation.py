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
