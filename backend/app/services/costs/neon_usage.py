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
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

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


def _get_recorded_neon_state_for_period(
    project_id: str,
    period_start: Optional[str],
) -> Tuple[float, Optional[date]]:
    """Return (recorded_cu_hours, last_recorded_date) for the given Neon billing period_start."""
    try:
        db = SessionLocal()
        try:
            rows = (
                db.query(CostEvent)
                .filter(
                    CostEvent.category == "neon",
                    CostEvent.source == "measured",
                )
                .all()
            )
            total_cu = 0.0
            last_date: Optional[date] = None
            for r in rows:
                u = r.units or {}
                if u.get("project_id") == project_id and u.get("period_start") == period_start:
                    total_cu += float(u.get("cu_hours", 0.0) or 0.0)
                    if r.occurred_at:
                        d = r.occurred_at.date()
                        if last_date is None or d > last_date:
                            last_date = d
            return total_cu, last_date
        finally:
            db.close()
    except Exception:
        return 0.0, None


def sync_neon_usage_events(
    target_date: date,
    fx_rate: Optional[float] = None,
    api_key: Optional[str] = None,
    project_id: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> List[CostEvent]:
    """Record measured Neon Postgres compute & storage delta for target_date.

    - Keyed to Neon's billing period (period_start) so mid-month resets start fresh.
    - Launch plan has no free storage tier (all storage_gb is billable).
    - Splits deltas that straddle a calendar-month boundary across both months.
    """
    usage = fetch_neon_project_usage(api_key=api_key, project_id=project_id, client=client)
    if not usage:
        return []

    card = get_active_rate_card()
    active_fx = float(fx_rate or card.get("usd_to_inr", 95.0))

    period_start = usage.get("period_start") or f"{target_date.strftime('%Y-%m')}-01T00:00:00Z"
    # Neon only reports the current billing period; it cannot describe a day before it.
    if target_date.isoformat() < period_start[:10]:
        return []
    prev_cu, last_date = _get_recorded_neon_state_for_period(usage["project_id"], period_start)
    delta_cu = max(0.0, usage["cu_hours"] - prev_cu)
    billable_gb = max(0.0, usage["storage_gb"])  # Launch plan: no free storage deduction

    events: List[CostEvent] = []

    # Check if delta straddles a calendar-month boundary since last_date
    if last_date and last_date.strftime("%Y-%m") != target_date.strftime("%Y-%m") and target_date > last_date and delta_cu > 0:
        prev_month_end = date(target_date.year, target_date.month, 1) - timedelta(days=1)
        total_days = (target_date - last_date).days
        prev_days = max(0, (prev_month_end - last_date).days)
        curr_days = max(1, total_days - prev_days)
        if prev_days > 0:
            prev_cu_share = delta_cu * (prev_days / total_days)
            curr_cu_share = delta_cu - prev_cu_share
            prev_days_in_m = calendar.monthrange(prev_month_end.year, prev_month_end.month)[1]
            ev_prev = record_event(
                category="neon",
                operation="daily_consumption",
                units={
                    "cu_hours": round(prev_cu_share, 6),
                    "cumulative_cu_hours": round(usage["cu_hours"], 6),
                    "storage_gb": round(usage["storage_gb"], 6),
                    "billable_gb": round(billable_gb, 6),
                    "gb_months": round(billable_gb / prev_days_in_m, 6),
                    "project_id": usage["project_id"],
                    "period_start": period_start,
                },
                source="measured",
                period=prev_month_end.strftime("%Y-%m"),
                dedupe_key=f"neon:daily:{usage['project_id']}:{period_start[:10]}:{prev_month_end.strftime('%Y-%m-%d')}",
                note=f"Neon API measured {prev_month_end} (month-boundary split={prev_cu_share:.4f} CU-h)",
                fx_rate=active_fx,
                occurred_at=datetime.combine(prev_month_end, time(23, 59, 59), tzinfo=timezone.utc),
            )
            if ev_prev:
                events.append(ev_prev)
            delta_cu = curr_cu_share

    period_str = target_date.strftime("%Y-%m")
    date_str = target_date.strftime("%Y-%m-%d")
    days_in_month = calendar.monthrange(target_date.year, target_date.month)[1]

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
            "period_start": period_start,
        },
        source="measured",
        period=period_str,
        dedupe_key=f"neon:daily:{usage['project_id']}:{period_start[:10]}:{date_str}",
        note=f"Neon API measured {date_str} (delta={delta_cu:.4f} CU-h, total={usage['cu_hours']:.4f} CU-h, storage={usage['storage_gb']:.3f} GB)",
        fx_rate=active_fx,
        occurred_at=datetime.combine(target_date, time(23, 59, 59), tzinfo=timezone.utc),
    )
    if ev:
        events.append(ev)
    return events
