"""Unit tests for Neon Postgres live usage collector."""
from datetime import date
from unittest.mock import MagicMock, patch

from backend.app.services.costs import neon_usage


def test_fetch_neon_project_usage_mocked():
    """Auto-discovers org/project and parses compute_time_seconds + branch logical_size."""
    mock_client = MagicMock()

    def mock_get(url, params=None, headers=None):
        resp = MagicMock()
        resp.status_code = 200
        if url.endswith("/users/me/organizations"):
            resp.json.return_value = {"organizations": [{"id": "org-123"}]}
        elif url.endswith("/projects"):
            resp.json.return_value = {"projects": [{"id": "proj-456"}]}
        elif url.endswith("/projects/proj-456"):
            resp.json.return_value = {
                "project": {
                    "id": "proj-456",
                    "name": "QShala intelligence project",
                    "compute_time_seconds": 18000,
                    "active_time_seconds": 36000,
                    "synthetic_storage_size": 0,
                    "consumption_period_start": "2026-12-01T00:00:00Z",
                    "consumption_period_end": "2027-01-01T00:00:00Z",
                }
            }
        elif url.endswith("/branches"):
            resp.json.return_value = {
                "branches": [{"id": "br-1", "logical_size": 1073741824}]  # 1 GiB
            }
        return resp

    mock_client.get.side_effect = mock_get

    usage = neon_usage.fetch_neon_project_usage(api_key="test-key", client=mock_client)
    assert usage is not None
    assert usage["project_id"] == "proj-456"
    assert abs(usage["cu_hours"] - 5.0) < 1e-6
    assert abs(usage["storage_gb"] - 1.0) < 1e-6


def test_sync_neon_usage_no_free_tier_and_idempotent():
    """Launch plan has no 0.5 GB free-storage deduction; re-runs are idempotent."""
    mock_usage = {
        "project_id": "proj-456",
        "project_name": "QShala",
        "compute_time_seconds": 18000.0,
        "active_time_seconds": 36000.0,
        "cu_hours": 5.0,
        "storage_bytes": 1073741824.0,
        "storage_gb": 1.0,
        "period_start": "2026-12-01T00:00:00Z",
        "period_end": "2027-01-01T00:00:00Z",
    }

    with patch.object(neon_usage, "fetch_neon_project_usage", return_value=mock_usage):
        events1 = neon_usage.sync_neon_usage_events(target_date=date(2026, 12, 7), fx_rate=93.0)
        assert len(events1) == 1
        ev = events1[0]
        assert ev.category == "neon"
        assert ev.source == "measured"
        assert ev.dedupe_key == "neon:daily:proj-456:2026-12-01:2026-12-07"
        assert abs(ev.units["cu_hours"] - 5.0) < 1e-4
        assert abs(ev.units["billable_gb"] - 1.0) < 1e-4

        events2 = neon_usage.sync_neon_usage_events(target_date=date(2026, 12, 7), fx_rate=93.0)
        assert len(events2) == 0


def test_neon_period_reset_mid_month():
    """When consumption_period_start resets mid-month, baseline resets to 0."""
    usage_p1 = {
        "project_id": "proj-reset",
        "project_name": "QShala",
        "compute_time_seconds": 36000.0,
        "active_time_seconds": 36000.0,
        "cu_hours": 10.0,
        "storage_bytes": 536870912.0,
        "storage_gb": 0.5,
        "period_start": "2026-11-15T00:00:00Z",
        "period_end": "2026-12-15T00:00:00Z",
    }
    usage_p2 = {
        "project_id": "proj-reset",
        "project_name": "QShala",
        "compute_time_seconds": 7200.0,  # Counter reset to 2.0 CU-h in new period
        "active_time_seconds": 7200.0,
        "cu_hours": 2.0,
        "storage_bytes": 536870912.0,
        "storage_gb": 0.5,
        "period_start": "2026-12-15T00:00:00Z",
        "period_end": "2027-01-15T00:00:00Z",
    }

    with patch.object(neon_usage, "fetch_neon_project_usage", return_value=usage_p1):
        ev1 = neon_usage.sync_neon_usage_events(target_date=date(2026, 12, 14), fx_rate=93.0)
        assert len(ev1) == 1
        assert abs(ev1[0].units["cu_hours"] - 10.0) < 1e-4

    with patch.object(neon_usage, "fetch_neon_project_usage", return_value=usage_p2):
        ev2 = neon_usage.sync_neon_usage_events(target_date=date(2026, 12, 15), fx_rate=93.0)
        assert len(ev2) == 1
        assert abs(ev2[0].units["cu_hours"] - 2.0) < 1e-4


def test_neon_missed_day_catchup_and_month_boundary_split():
    """Missed day catches up cumulative delta; straddling a month boundary splits across both months."""
    usage_nov = {
        "project_id": "proj-split",
        "project_name": "QShala",
        "compute_time_seconds": 14400.0,
        "active_time_seconds": 14400.0,
        "cu_hours": 4.0,
        "storage_bytes": 536870912.0,
        "storage_gb": 0.5,
        "period_start": "2026-11-15T00:00:00Z",
        "period_end": "2026-12-15T00:00:00Z",
    }
    usage_dec = {
        "project_id": "proj-split",
        "project_name": "QShala",
        "compute_time_seconds": 28800.0,  # +4.0 CU-h over 2 days (Nov 30 + Dec 1)
        "active_time_seconds": 28800.0,
        "cu_hours": 8.0,
        "storage_bytes": 536870912.0,
        "storage_gb": 0.5,
        "period_start": "2026-11-15T00:00:00Z",
        "period_end": "2026-12-15T00:00:00Z",
    }

    with patch.object(neon_usage, "fetch_neon_project_usage", return_value=usage_nov):
        ev1 = neon_usage.sync_neon_usage_events(target_date=date(2026, 11, 29), fx_rate=93.0)
        assert len(ev1) == 1

    # Missed Nov 30, next sync on Dec 1 -> splits +4.0 CU-h across 2026-11 and 2026-12
    with patch.object(neon_usage, "fetch_neon_project_usage", return_value=usage_dec):
        ev2 = neon_usage.sync_neon_usage_events(target_date=date(2026, 12, 1), fx_rate=93.0)
        assert len(ev2) == 2
        nov_ev = next(e for e in ev2 if e.period == "2026-11")
        dec_ev = next(e for e in ev2 if e.period == "2026-12")
        assert abs(nov_ev.units["cu_hours"] - 2.0) < 1e-4
        assert abs(dec_ev.units["cu_hours"] - 2.0) < 1e-4


def test_neon_launch_five_dollar_minimum_and_invoice_override():
    """Monthly Neon figure applies max(metered, $5 min) marked estimated until an invoice supersedes it."""
    from datetime import datetime, timezone
    from backend.app.database import SessionLocal
    from backend.app.services.costs.aggregation import get_simple_costs, get_summary_costs, invalidate_costs_cache
    from backend.app.services.costs.ledger import record_event

    invalidate_costs_cache()
    curr_period = datetime.now(timezone.utc).strftime("%Y-%m")
    # Record small Neon metered usage (~$0.53 = ~₹50.35 at 95 FX)
    record_event(
        category="neon",
        operation="daily_consumption",
        units={"cu_hours": 5.0, "billable_gb": 0.0, "gb_months": 0.0},
        source="measured",
        period=curr_period,
        dedupe_key=f"test-neon-min:{curr_period}",
        fx_rate=95.0,
    )

    db = SessionLocal()
    try:
        simple = get_simple_costs(db, period=curr_period)
        db_line = next(l for l in simple["lines"] if l["key"] == "database")
        # $5.00 * 95 = ₹475.00
        assert abs(simple["database"] - 475.0) < 1.0
        assert db_line["approx"] is True
        assert db_line["note"] == "plan minimum"
        assert db_line["plan_minimum_inr"] > 0.0

        summary = get_summary_costs(db)
        assert summary["current_month"]["neon_plan_minimum_inr"] > 0.0
        assert abs(summary["current_month"]["categories"]["neon"] - 475.0) < 1.0

        # Now an invoice for ₹520 supersedes it
        record_event(
            category="neon",
            operation="invoice",
            units={"cost_usd": 520.0 / 95.0},
            source="billed",
            period=curr_period,
            cost_usd=520.0 / 95.0,
            cost_inr=520.0,
            fx_rate=95.0,
            dedupe_key=f"test-neon-inv:{curr_period}",
        )
        invalidate_costs_cache()
        simple_after = get_simple_costs(db, period=curr_period)
        db_line_after = next(l for l in simple_after["lines"] if l["key"] == "database")
        assert abs(simple_after["database"] - 520.0) < 1.0
        assert db_line_after["approx"] is False
        assert "plan_minimum_inr" not in db_line_after
    finally:
        db.close()
