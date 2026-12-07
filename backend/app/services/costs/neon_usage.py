"""Neon Postgres usage collector querying Neon API v2.

On the Neon Launch plan:
- GET /api/v2/users/me/organizations -> discovers org_id
- GET /api/v2/projects?org_id=... -> discovers project_id
- GET /api/v2/projects/{project_id} -> returns cumulative compute_time_seconds
  for the current billing period (consumption_period_start..end)
- GET /api/v2/projects/{project_id}/branches -> returns logical_size in bytes
(Note: /consumption_history/projects requires Scale plan+ and returns 403 on Launch.)
"""
from __future__ import annotations

import calendar
import logging
import os
from datetime import date, datetime, time, timezone
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy import func

from backend.app.database import SessionLocal
from backend.app.models.cost import CostEvent
from backend.app.services.costs.ledger import record_event
from backend.app.services.costs.rate_card import get_active_rate_card

logger = logging.getLogger(__name__)

NEON_API_BASE = "https://console.neon.tech/api/v2"


def fetch_neon_project_usage(
    api_key: Optional[str] = None,
    project_id: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch current billing-period compute_time_seconds and storage bytes from Neon API v2."""
    key = (api_key or os.getenv("NEON_API_KEY") or "").strip()
    if not key:
        return None

    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    http_client = client or httpx.Client(timeout=15.0)
    close_client = client is None

    try:
        pid = (project_id or os.getenv("NEON_PROJECT_ID") or "").strip()
        if not pid:
            org_resp = http_client.get(f"{NEON_API_BASE}/users/me/organizations", headers=headers)
            if org_resp.status_code != 200:
                logger.warning("Neon /users/me/organizations returned %d", org_resp.status_code)
                return None
            orgs = org_resp.json().get("organizations", [])
            if not orgs:
                return None
            org_id = orgs[0]["id"]

            projs_resp = http_client.get(f"{NEON_API_BASE}/projects", params={"org_id": org_id}, headers=headers)
            if projs_resp.status_code != 200:
                logger.warning("Neon /projects returned %d", projs_resp.status_code)
                return None
            projs = projs_resp.json().get("projects", [])
            if not projs:
                return None
            pid = projs[0]["id"]

        proj_resp = http_client.get(f"{NEON_API_BASE}/projects/{pid}", headers=headers)
        if proj_resp.status_code != 200:
            logger.warning("Neon /projects/%s returned %d", pid, proj_resp.status_code)
            return None
        proj = proj_resp.json().get("project", {})

        compute_s = float(proj.get("compute_time_seconds") or 0.0)
        active_s = float(proj.get("active_time_seconds") or 0.0)
        storage_bytes = float(proj.get("synthetic_storage_size") or 0.0)

        if storage_bytes <= 0:
            br_resp = http_client.get(f"{NEON_API_BASE}/projects/{pid}/branches", headers=headers)
            if br_resp.status_code == 200:
                branches = br_resp.json().get("branches", [])
                storage_bytes = sum(float(b.get("logical_size") or 0.0) for b in branches)

        return {
            "project_id": pid,
            "project_name": proj.get("name", pid),
            "compute_time_seconds": compute_s,
            "active_time_seconds": active_s,
            "cu_hours": compute_s / 3600.0,
            "storage_bytes": storage_bytes,
            "storage_gb": storage_bytes / (1024 ** 3),
            "period_start": proj.get("consumption_period_start"),
            "period_end": proj.get("consumption_period_end"),
        }
    except Exception as e:
        logger.warning("Failed to fetch Neon usage: %s", e)
        return None
    finally:
        if close_client:
            http_client.close()


def _get_recorded_neon_cu_hours_for_month(period_str: str) -> float:
    """Sum already-recorded measured Neon CU-hours for the given YYYY-MM period."""
    try:
        db = SessionLocal()
        try:
            rows = (
                db.query(CostEvent)
                .filter(
                    CostEvent.category == "neon",
                    CostEvent.source == "measured",
                    CostEvent.period == period_str,
                )
                .all()
            )
            return sum(float((r.units or {}).get("cu_hours", 0.0) or 0.0) for r in rows)
        finally:
            db.close()
    except Exception:
        return 0.0


def sync_neon_usage_events(
    target_date: date,
    fx_rate: Optional[float] = None,
    api_key: Optional[str] = None,
    project_id: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> List[CostEvent]:
    """Record measured Neon Postgres compute & storage delta for target_date."""
    usage = fetch_neon_project_usage(api_key=api_key, project_id=project_id, client=client)
    if not usage:
        return []

    card = get_active_rate_card()
    active_fx = float(fx_rate or card.get("usd_to_inr", 95.0))
    free_gb = float(card.get("neon", {}).get("storage_free_gb", 0.5))

    period_str = target_date.strftime("%Y-%m")
    date_str = target_date.strftime("%Y-%m-%d")
    days_in_month = calendar.monthrange(target_date.year, target_date.month)[1]

    prev_cu = _get_recorded_neon_cu_hours_for_month(period_str)
    delta_cu = max(0.0, usage["cu_hours"] - prev_cu)
    billable_gb = max(0.0, usage["storage_gb"] - free_gb)

    ev = record_event(
        category="neon",
        operation="daily_consumption",
        units={
            "cu_hours": round(delta_cu, 6),
            "cumulative_cu_hours": round(usage["cu_hours"], 6),
            "storage_gb": round(usage["storage_gb"], 6),
            "billable_gb": round(billable_gb, 6),
            "gb_months": round(billable_gb / days_in_month, 6),
            "project_id": usage["project_id"],
        },
        source="measured",
        period=period_str,
        dedupe_key=f"neon:daily:{usage['project_id']}:{date_str}",
        note=f"Neon API measured {date_str} (delta={delta_cu:.4f} CU-h, total={usage['cu_hours']:.4f} CU-h, storage={usage['storage_gb']:.3f} GB)",
        fx_rate=active_fx,
        occurred_at=datetime.combine(target_date, time(23, 59, 59), tzinfo=timezone.utc),
    )
    return [ev] if ev else []
