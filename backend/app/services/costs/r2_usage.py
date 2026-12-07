"""Cloudflare R2 usage collector querying Cloudflare GraphQL Analytics API.

Queries r2StorageAdaptiveGroups (payloadSize, metadataSize, objectCount) and
r2OperationsAdaptiveGroups (Class A vs Class B actionType counts) for the
configured R2_ACCOUNT_ID, applies free-tier allowances (10 GB storage, 1M Class A,
10M Class B per month), and records daily measured CostEvents.
"""
from __future__ import annotations

import calendar
import logging
import os
from datetime import date, datetime, time, timezone
from typing import Any, Dict, List, Optional

import httpx

from backend.app.models.cost import CostEvent
from backend.app.services.costs.ledger import record_event
from backend.app.services.costs.rate_card import get_active_rate_card

logger = logging.getLogger(__name__)

CF_GRAPHQL_URL = "https://api.cloudflare.com/client/v4/graphql"
DEFAULT_R2_ACCOUNT_ID = "5d48c047dfa125ea6d278787c4ee7e0e"

CLASS_A_ACTIONS = {
    "ListBuckets", "PutBucket", "ListObjects", "PutObject", "CopyObject",
    "CompleteMultipartUpload", "CreateMultipartUpload", "ListMultipartUploads",
    "UploadPart", "UploadPartCopy", "ListParts", "PutBucketEncryption",
    "PutBucketCors", "PutBucketLifecycleConfiguration",
}
CLASS_B_ACTIONS = {
    "HeadBucket", "HeadObject", "GetObject", "UsageSummary",
    "GetBucketEncryption", "GetBucketLocation", "GetBucketCors",
    "GetBucketLifecycleConfiguration",
}


def fetch_r2_daily_usage(
    target_date: date,
    api_token: Optional[str] = None,
    account_id: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> Optional[Dict[str, Any]]:
    """Query Cloudflare GraphQL Analytics API for R2 storage and operations on target_date."""
    tok = (api_token or os.getenv("CLOUDFLARE_API_TOKEN") or "").strip()
    if not tok:
        return None
    acct = (account_id or os.getenv("R2_ACCOUNT_ID") or DEFAULT_R2_ACCOUNT_ID).strip()
    d_str = target_date.strftime("%Y-%m-%d")

    query = f"""
    query {{
      viewer {{
        accounts(filter: {{accountTag: "{acct}"}}) {{
          r2StorageAdaptiveGroups(limit: 5, filter: {{date_geq: "{d_str}", date_leq: "{d_str}"}}) {{
            dimensions {{ date }}
            max {{ payloadSize metadataSize objectCount }}
          }}
          r2OperationsAdaptiveGroups(limit: 50, filter: {{date_geq: "{d_str}", date_leq: "{d_str}"}}) {{
            dimensions {{ actionType }}
            sum {{ requests }}
          }}
        }}
      }}
    }}
    """

    http_client = client or httpx.Client(timeout=15.0)
    close_client = client is None
    try:
        resp = http_client.post(
            CF_GRAPHQL_URL,
            json={"query": query},
            headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
        )
        if resp.status_code != 200:
            logger.warning("Cloudflare GraphQL returned %d: %s", resp.status_code, resp.text[:200])
            return None
        payload = resp.json()
        accounts = payload.get("data", {}).get("viewer", {}).get("accounts", [])
        if not accounts:
            return None
        acc = accounts[0]

        storage_groups = acc.get("r2StorageAdaptiveGroups", [])
        total_bytes = 0
        object_count = 0
        if storage_groups:
            mx = storage_groups[0].get("max", {})
            total_bytes = int(mx.get("payloadSize") or 0) + int(mx.get("metadataSize") or 0)
            object_count = int(mx.get("objectCount") or 0)

        class_a = 0
        class_b = 0
        for op in acc.get("r2OperationsAdaptiveGroups", []):
            action = op.get("dimensions", {}).get("actionType", "")
            reqs = int(op.get("sum", {}).get("requests") or 0)
            if action in CLASS_A_ACTIONS:
                class_a += reqs
            elif action in CLASS_B_ACTIONS:
                class_b += reqs
            else:
                class_a += reqs

        return {
            "date": d_str,
            "total_bytes": total_bytes,
            "total_gb": total_bytes / (1024 ** 3),
            "object_count": object_count,
            "class_a_requests": class_a,
            "class_b_requests": class_b,
        }
    except Exception as e:
        logger.warning("Failed to fetch Cloudflare R2 usage: %s", e)
        return None
    finally:
        if close_client:
            http_client.close()


def sync_r2_usage_events(
    target_date: date,
    fx_rate: Optional[float] = None,
    api_token: Optional[str] = None,
    account_id: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> List[CostEvent]:
    """Record measured R2 storage & operations CostEvent for target_date."""
    usage = fetch_r2_daily_usage(
        target_date=target_date,
        api_token=api_token,
        account_id=account_id,
        client=client,
    )
    if not usage:
        return []

    card = get_active_rate_card()
    active_fx = float(fx_rate or card.get("usd_to_inr", 95.0))
    r2_cfg = card.get("r2", {})
    free_gb = float(r2_cfg.get("storage_free_gb", 10.0))
    days_in_month = calendar.monthrange(target_date.year, target_date.month)[1]

    billable_gb = max(0.0, usage["total_gb"] - free_gb)
    d_str = target_date.strftime("%Y-%m-%d")

    ev = record_event(
        category="r2",
        operation="r2_storage",
        units={
            "total_bytes": usage["total_bytes"],
            "total_gb": round(usage["total_gb"], 4),
            "billable_gb": round(billable_gb, 4),
            "gb_months": round(billable_gb / days_in_month, 6),
            "object_count": usage["object_count"],
            "class_a_requests": usage["class_a_requests"],
            "class_b_requests": usage["class_b_requests"],
        },
        source="measured",
        dedupe_key=f"r2:daily:{d_str}",
        note=f"Cloudflare R2 GraphQL {d_str} ({usage['total_gb']:.2f} GB, {billable_gb:.2f} GB billable, A={usage['class_a_requests']}, B={usage['class_b_requests']})",
        fx_rate=active_fx,
        occurred_at=datetime.combine(target_date, time(23, 59, 59), tzinfo=timezone.utc),
    )
    return [ev] if ev else []
