"""Unit tests for Cloud Run live monitoring usage collector and catch-up logic."""
from datetime import date, datetime, timezone
from unittest.mock import MagicMock, patch

from backend.app.database import SessionLocal
from backend.app.models.cost import CostRefreshRun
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
    assert cloud_run_usage.parse_memory_limit("4Gi") == 4.0
    assert cloud_run_usage.parse_memory_limit("512Mi") == 0.5


def test_get_live_resource_limits_mocked():
    """Mock Cloud Run v2 API response for service, job, and 404 fallback."""
    mock_client = MagicMock()

    mock_resp_svc = MagicMock()
    mock_resp_svc.status_code = 200
    mock_resp_svc.json.return_value = {
        "template": {"containers": [{"resources": {"limits": {"cpu": "2", "memory": "4Gi"}}}]}
    }
    mock_client.get.return_value = mock_resp_svc

    limits_svc = cloud_run_usage.get_live_resource_limits(
        resource_name="qshala-quiz-intelligence", is_job=False, token="mock_token", client=mock_client
    )
    assert limits_svc == {"vcpu": 2.0, "gib": 4.0, "is_live": True}

    mock_resp_404 = MagicMock()
    mock_resp_404.status_code = 404
    mock_resp_404.text = "Not Found"
    mock_client.get.return_value = mock_resp_404

    limits_deleted = cloud_run_usage.get_live_resource_limits(
        region="asia-south1", resource_name="deleted-svc", is_job=False, token="mock_token", client=mock_client
    )
    assert limits_deleted["is_live"] is False


def test_fetch_billable_instance_time_mocked():
    """Mock Cloud Monitoring API timeSeries.list responses with location grouping."""
    mock_client = MagicMock()

    def mock_get(url, params=None, headers=None):
        resp = MagicMock()
        resp.status_code = 200
        filter_str = dict(params or []).get("filter", "")
        if "billable_instance_time" in filter_str and "cloud_run_revision" in filter_str:
            resp.json.return_value = {
                "timeSeries": [
                    {
                        "resource": {"labels": {"service_name": "qshala-quiz-intelligence", "location": "asia-southeast1"}},
                        "points": [
                            {"interval": {"startTime": "2026-11-23T00:00:00Z"}, "value": {"doubleValue": 87449.0}},
                        ],
                    }
                ]
            }
        elif "cpu/allocation_time" in filter_str:
            resp.json.return_value = {
                "timeSeries": [
                    {
                        "resource": {"labels": {"service_name": "qshala-quiz-intelligence", "location": "asia-southeast1"}},
                        "points": [
                            {"interval": {"startTime": "2026-11-23T00:00:00Z"}, "value": {"doubleValue": 1000.0}},
                        ],
                    }
                ]
            }
        elif "request_count" in filter_str:
            resp.json.return_value = {
                "timeSeries": [
                    {
                        "resource": {"labels": {"service_name": "qshala-quiz-intelligence", "location": "asia-southeast1"}},
                        "points": [
                            {"interval": {"startTime": "2026-11-23T00:00:00Z"}, "value": {"int64Value": "500"}},
                        ],
                    }
                ]
            }
        else:
            resp.json.return_value = {
                "timeSeries": [
                    {
                        "resource": {"labels": {"job_name": "qshala-ingestion-worker", "location": "asia-southeast1"}},
                        "points": [
                            {"interval": {"startTime": "2026-11-23T00:00:00Z"}, "value": {"doubleValue": 450.5}},
                        ],
                    }
                ]
            }
        return resp

    mock_client.get.side_effect = mock_get

    data = cloud_run_usage.fetch_billable_instance_time(
        start_time=datetime(2026, 11, 23, tzinfo=timezone.utc),
        end_time=datetime(2026, 11, 24, tzinfo=timezone.utc),
        token="mock_token",
        client=mock_client,
    )

    svc_key = ("qshala-quiz-intelligence", "asia-southeast1", "2026-11-23")
    job_key = ("qshala-ingestion-worker", "asia-southeast1", "2026-11-23")
    assert data["service"][svc_key]["billable_s"] == 87449.0
    assert data["service"][svc_key]["active_s"] == 1000.0
    assert data["service"][svc_key]["requests"] == 500.0
    assert data["job"][job_key]["billable_s"] == 450.5


def test_sync_cloud_run_usage_records_measured_and_estimated_events():
    """Sync creates measured/estimated CostEvent records with active/idle/request pricing."""
    mock_client = MagicMock()
    mock_usage = {
        "service": {
            ("qshala-quiz-intelligence", "asia-southeast1", "2026-11-22"): {
                "billable_s": 86400.0,
                "active_s": 1000.0,
                "requests": 1000000.0,
            },
            ("deleted-mumbai-svc", "asia-south1", "2026-11-22"): {
                "billable_s": 3600.0,
                "active_s": 100.0,
                "requests": 0.0,
            },
        },
        "job": {
            ("qshala-ingestion-worker", "asia-southeast1", "2026-11-22"): {"billable_s": 500.0},
        },
    }

    def fake_limits(resource_name=None, region=None, is_job=False, **kwargs):
        if resource_name == "deleted-mumbai-svc":
            return {"vcpu": 2.0, "gib": 4.0, "is_live": False}
        if is_job:
            return {"vcpu": 2.0, "gib": 8.0, "is_live": True}
        return {"vcpu": 2.0, "gib": 4.0, "is_live": True}

    with patch.object(cloud_run_usage, "get_live_resource_limits", side_effect=fake_limits):
        with patch.object(cloud_run_usage, "fetch_billable_instance_time", return_value=mock_usage):
            events = cloud_run_usage.sync_cloud_run_usage_events(
                start_date=date(2026, 11, 22),
                end_date=date(2026, 11, 22),
                fx_rate=95.0,
                token="mock_token",
                client=mock_client,
            )

    assert len(events) == 3

    sg_svc = next(e for e in events if e.dedupe_key == "cloudrun:service:asia-southeast1:qshala-quiz-intelligence:2026-11-22")
    assert sg_svc.source == "measured"
    # idle: 85400 * 6 * 0.00000350 = 1.7934; active: 1000 * (2*0.0000336 + 4*0.0000035) = 0.0812; req: 0.40 => 2.2746
    assert abs(sg_svc.cost_usd - 2.2746) < 1e-4

    in_svc = next(e for e in events if e.dedupe_key == "cloudrun:service:asia-south1:deleted-mumbai-svc:2026-11-22")
    assert in_svc.source == "estimated"


def test_catchup_starts_from_first_of_month_when_no_prior_run():
    """Catch-up starts from the 1st of the month if no previous run exists."""
    daily_refresh._LAST_CATCHUP_CHECK = None
    db = SessionLocal()
    try:
        db.query(CostRefreshRun).delete()
        db.commit()
    finally:
        db.close()

    mock_runs = []
    today = datetime.now(timezone.utc).date()

    with patch.object(daily_refresh, "run_daily_refresh", side_effect=lambda for_date=None, **kw: mock_runs.append(for_date) or {"status": "ok"}):
        caught = daily_refresh.catchup_missed_days(max_days=35)

    assert caught == today.day
    assert mock_runs[0] == date(today.year, today.month, 1)
    assert mock_runs[-1] == today
