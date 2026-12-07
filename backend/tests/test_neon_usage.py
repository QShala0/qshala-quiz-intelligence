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


def test_sync_neon_usage_events_records_delta_and_idempotency():
    """Records measured Neon event with delta CU-hours and storage above 0.5 GB free tier."""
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
        assert ev.dedupe_key == "neon:daily:proj-456:2026-12-07"
        assert abs(ev.units["cu_hours"] - 5.0) < 1e-4
        assert abs(ev.units["billable_gb"] - 0.5) < 1e-4

        # Re-running same date is idempotent
        events2 = neon_usage.sync_neon_usage_events(target_date=date(2026, 12, 7), fx_rate=93.0)
        assert len(events2) == 0
