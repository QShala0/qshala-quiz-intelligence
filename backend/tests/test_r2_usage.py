"""Unit tests for Cloudflare R2 GraphQL usage collector."""
from datetime import date
from unittest.mock import MagicMock, patch

from backend.app.services.costs import r2_usage


def test_fetch_r2_daily_usage_mocked():
    """Parses r2StorageAdaptiveGroups and r2OperationsAdaptiveGroups."""
    mock_client = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "data": {
            "viewer": {
                "accounts": [
                    {
                        "r2StorageAdaptiveGroups": [
                            {
                                "dimensions": {"date": "2026-12-07"},
                                "max": {
                                    "payloadSize": 89789968062,
                                    "metadataSize": 1048560,
                                    "objectCount": 27902,
                                },
                            }
                        ],
                        "r2OperationsAdaptiveGroups": [
                            {"dimensions": {"actionType": "PutObject"}, "sum": {"requests": 5557}},
                            {"dimensions": {"actionType": "UploadPart"}, "sum": {"requests": 1039}},
                            {"dimensions": {"actionType": "GetObject"}, "sum": {"requests": 5427}},
                            {"dimensions": {"actionType": "HeadObject"}, "sum": {"requests": 513}},
                        ],
                    }
                ]
            }
        }
    }
    mock_client.post.return_value = mock_resp

    usage = r2_usage.fetch_r2_daily_usage(
        target_date=date(2026, 12, 7),
        api_token="test-token",
        account_id="acct-123",
        client=mock_client,
    )
    assert usage is not None
    assert usage["object_count"] == 27902
    assert usage["class_a_requests"] == 6596
    assert usage["class_b_requests"] == 5940
    assert abs(usage["total_gb"] - 83.6244) < 0.01


def test_sync_r2_usage_events_applies_free_tier_and_idempotency():
    """Applies 10 GB free tier and records measured CostEvent idempotently."""
    mock_usage = {
        "date": "2026-12-07",
        "total_bytes": 89791016622,
        "total_gb": 83.6244,
        "object_count": 27902,
        "class_a_requests": 6822,
        "class_b_requests": 5940,
    }

    with patch.object(r2_usage, "fetch_r2_daily_usage", return_value=mock_usage):
        events1 = r2_usage.sync_r2_usage_events(target_date=date(2026, 12, 7), fx_rate=93.1553)
        assert len(events1) == 1
        ev = events1[0]
        assert ev.category == "r2"
        assert ev.source == "measured"
        assert ev.dedupe_key == "r2:daily:2026-12-07"
        assert abs(ev.units["billable_gb"] - 73.6244) < 0.01

        events2 = r2_usage.sync_r2_usage_events(target_date=date(2026, 12, 7), fx_rate=93.1553)
        assert len(events2) == 0
