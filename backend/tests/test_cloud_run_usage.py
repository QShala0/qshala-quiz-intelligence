"""Unit tests for Cloud Run live monitoring usage collector and catch-up logic."""
import json
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from backend.app.database import SessionLocal
from backend.app.models.cost import CostEvent, CostRefreshRun
from backend.app.services.costs import cloud_run_usage, daily_refresh
from backend.app.services.costs.rate_card import get_active_rate_card


def test_rate_card_fixed_monthly_zeroed():
    """Vercel and GCP Other are zeroed out in active rate card."""
    card = get_active_rate_card()
    fixed = card.get("fixed_monthly_usd", {})
    assert fixed.get("vercel") == 0.0
    assert fixed.get("other_gcp") == 0.0
    assert fixed.get("sentry") == 0.0


def test_parse_cpu_and_memory_limits():
    """Parse various Cloud Run resource limit string formats."""
    assert cloud_run_usage.parse_cpu_limit("2") == 2.0
    assert cloud_run_usage.parse_cpu_limit("2000m") == 2.0
    assert cloud_run_usage.parse_cpu_limit("1000m") == 1.0
    assert cloud_run_usage.parse_cpu_limit("4") == 4.0

    assert cloud_run_usage.parse_memory_limit("4Gi") == 4.0
    assert cloud_run_usage.parse_memory_limit("8Gi") == 8.0
    assert cloud_run_usage.parse_memory_limit("512Mi") == 0.5
    assert cloud_run_usage.parse_memory_limit("2048Mi") == 2.0


def test_get_live_resource_limits_mocked():
    """Mock Cloud Run v2 API response for service and job limits."""
    mock_client = MagicMock()

    # Service response (2 vCPU, 4Gi)
    mock_resp_svc = MagicMock()
    mock_resp_svc.status_code = 200
    mock_resp_svc.json.return_value = {
        "template": {
            "containers": [
                {"resources": {"limits": {"cpu": "2", "memory": "4Gi"}}}
            ]
        }
    }
    mock_client.get.return_value = mock_resp_svc

    limits_svc = cloud_run_usage.get_live_resource_limits(
        resource_name="qshala-quiz-intelligence",
        is_job=False,
        token="mock_token",
        client=mock_client,
    )
    assert limits_svc == {"vcpu": 2.0, "gib": 4.0}

    # Job response (2000m vCPU, 8Gi)
    mock_resp_job = MagicMock()
    mock_resp_job.status_code = 200
    mock_resp_job.json.return_value = {
        "template": {
            "template": {
                "containers": [
                    {"resources": {"limits": {"cpu": "2000m", "memory": "8Gi"}}}
                ]
            }
        }
    }
    mock_client.get.return_value = mock_resp_job

    limits_job = cloud_run_usage.get_live_resource_limits(
        resource_name="qshala-ingestion-worker",
        is_job=True,
        token="mock_token",
        client=mock_client,
    )
    assert limits_job == {"vcpu": 2.0, "gib": 8.0}


def test_fetch_billable_instance_time_mocked():
    """Mock Cloud Monitoring API timeSeries.list responses."""
    mock_client = MagicMock()

    def mock_get(url, params=None, headers=None):
        resp = MagicMock()
        resp.status_code = 200
        # Determine if service or job query based on filter
        filter_str = dict(params or []).get("filter", "")
        if "cloud_run_revision" in filter_str:
            resp.json.return_value = {
                "timeSeries": [
                    {
                        "points": [
                            {
                                "interval": {"startTime": "2026-11-23T00:00:00Z"},
                                "value": {"doubleValue": 87449.0},
                            },
                            {
                                "interval": {"startTime": "2026-11-22T00:00:00Z"},
                                "value": {"doubleValue": 86502.1},
                            },
                        ]
                    }
                ]
            }
        else:
            resp.json.return_value = {
                "timeSeries": [
                    {
                        "points": [
                            {
                                "interval": {"startTime": "2026-11-22T00:00:00Z"},
                                "value": {"doubleValue": 450.5},
                            }
                        ]
                    }
                ]
            }
        return resp

    mock_client.get.side_effect = mock_get

    data = cloud_run_usage.fetch_billable_instance_time(
        start_time=datetime(2026, 11, 22, tzinfo=timezone.utc),
        end_time=datetime(2026, 11, 24, tzinfo=timezone.utc),
        token="mock_token",
        client=mock_client,
    )

    assert "service" in data
    assert data["service"]["2026-11-23"] == 87449.0
    assert data["service"]["2026-11-22"] == 86502.1
    assert data["job"]["2026-11-22"] == 450.5


def test_sync_cloud_run_usage_records_measured_events():
    """Sync creates measured CostEvent records with idempotent dedupe keys."""
    mock_client = MagicMock()

    # Mock limits
    mock_limits = {
        "service": {"vcpu": 2.0, "gib": 4.0},
        "job": {"vcpu": 2.0, "gib": 8.0},
    }

    mock_usage = {
        "service": {"2026-11-22": 86400.0},
        "job": {"2026-11-22": 500.0},
    }

    with patch.object(cloud_run_usage, "get_live_resource_limits", side_effect=lambda **kwargs: mock_limits["job"] if kwargs.get("is_job") else mock_limits["service"]):
        with patch.object(cloud_run_usage, "fetch_billable_instance_time", return_value=mock_usage):
            events = cloud_run_usage.sync_cloud_run_usage_events(
                start_date=date(2026, 11, 22),
                end_date=date(2026, 11, 22),
                fx_rate=95.0,
                token="mock_token",
                client=mock_client,
            )

    assert len(events) == 2

    # Verify Service event
    svc_ev = next(e for e in events if e.category == "cloud_run_service")
    assert svc_ev.source == "measured"
    assert svc_ev.operation == "daily_instance_time"
    assert svc_ev.dedupe_key == "cloudrun:service:qshala-quiz-intelligence:2026-11-22"
    # Cost: 86400 * (2 + 4) * 0.00000350 = $1.8144 * 95 = ₹172.368
    assert abs(svc_ev.cost_usd - 1.8144) < 1e-4
    assert abs(svc_ev.cost_inr - 172.368) < 0.1

    # Verify Job event
    job_ev = next(e for e in events if e.category == "cloud_run_job")
    assert job_ev.source == "measured"
    assert job_ev.operation == "daily_instance_time"
    assert job_ev.dedupe_key == "cloudrun:job:qshala-ingestion-worker:2026-11-22"
    # Cost: 500 * (2 * 0.00003360 + 8 * 0.00000350) = 500 * 0.00009520 = $0.0476
    assert abs(job_ev.cost_usd - 0.0476) < 1e-4

    # Idempotent re-run should not create duplicate rows
    with patch.object(cloud_run_usage, "get_live_resource_limits", side_effect=lambda **kwargs: mock_limits["job"] if kwargs.get("is_job") else mock_limits["service"]):
        with patch.object(cloud_run_usage, "fetch_billable_instance_time", return_value=mock_usage):
            events_2 = cloud_run_usage.sync_cloud_run_usage_events(
                start_date=date(2026, 11, 22),
                end_date=date(2026, 11, 22),
                fx_rate=95.0,
                token="mock_token",
                client=mock_client,
            )
    assert len(events_2) == 0


def test_catchup_starts_from_first_of_month_when_no_prior_run():
    """Catch-up starts from the 1st of the month if no previous run exists."""
    daily_refresh._LAST_CATCHUP_CHECK = None

    db = SessionLocal()
    try:
        # Clear any existing runs in SQLite test DB
        db.query(CostRefreshRun).delete()
        db.commit()
    finally:
        db.close()

    mock_runs = []

    def mock_run_daily(for_date=None, **kwargs):
        mock_runs.append(for_date)
        return {"status": "ok"}

    today = datetime.now(timezone.utc).date()
    days_in_month_so_far = today.day

    with patch.object(daily_refresh, "run_daily_refresh", side_effect=mock_run_daily):
        caught = daily_refresh.catchup_missed_days(max_days=35)

    assert caught == days_in_month_so_far
    assert mock_runs[0] == date(today.year, today.month, 1)
    assert mock_runs[-1] == today
