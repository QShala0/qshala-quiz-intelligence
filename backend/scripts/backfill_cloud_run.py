"""Dry-run preview of Cloud Run billable instance time from Cloud Monitoring API.

Queries run.googleapis.com/container/billable_instance_time,
cpu/allocation_time, and request_count across available history (~6 weeks),
grouped by service/job, location, and day, and prints a dry-run cost summary.

Strictly dry-run only — never writes to the database.

Usage:
  python backend/scripts/backfill_cloud_run.py
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.app.services.costs.cloud_run_usage import (
    DEFAULT_PROJECT_ID,
    fetch_billable_instance_time,
    get_gcp_access_token,
    get_live_resource_limits,
    get_region_rates,
)
from backend.app.services.costs.daily_refresh import fetch_fx_rate
from backend.app.services.costs.rate_card import get_active_rate_card

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


def main() -> None:
    parser = argparse.ArgumentParser(description="Dry-run preview of Cloud Run usage from Monitoring API")
    parser.add_argument("--start-date", type=str, default=None, help="Start date (YYYY-MM-DD), default: 42 days ago")
    parser.add_argument("--end-date", type=str, default=None, help="End date (YYYY-MM-DD), default: today")
    parser.add_argument("--project", type=str, default=DEFAULT_PROJECT_ID)
    args = parser.parse_args()

    today = datetime.now(timezone.utc).date()
    start_d = date.fromisoformat(args.start_date) if args.start_date else (today - timedelta(days=42))
    end_d = date.fromisoformat(args.end_date) if args.end_date else today

    tok = get_gcp_access_token()
    if not tok:
        print("ERROR: No GCP access token available.")
        sys.exit(1)

    card = get_active_rate_card()
    fx, fx_source, _ = fetch_fx_rate(today)
    fx = float(fx or card.get("usd_to_inr", 95.0))
    req_rate = float(card.get("cloud_run", {}).get("requests_per_m", 0.40))

    st = datetime.combine(start_d, datetime.min.time(), tzinfo=timezone.utc)
    et = datetime.combine(end_d + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
    usage = fetch_billable_instance_time(start_time=st, end_time=et, project_id=args.project, token=tok)

    print(f"=== Cloud Run Monitoring Preview [DRY RUN ONLY] ===")
    print(f"Range: {start_d} to {end_d} | FX: {fx:.4f} INR/USD ({fx_source})")

    limits_cache = {}
    total_usd = 0.0

    for (s_name, loc, d_str), m in sorted(usage.get("service", {}).items()):
        key = (s_name, loc, False)
        if key not in limits_cache:
            limits_cache[key] = get_live_resource_limits(project_id=args.project, region=loc, resource_name=s_name, is_job=False, token=tok)
        lim = limits_cache[key]
        rates = get_region_rates(loc, card)
        active_s = min(m["billable_s"], m.get("active_s", 0.0))
        idle_s = max(0.0, m["billable_s"] - active_s)
        reqs = m.get("requests", 0.0)
        usd = (
            idle_s * (lim["vcpu"] + lim["gib"]) * rates["idle_rate_per_unit_s"]
            + active_s * (lim["vcpu"] * rates["vcpu_active_per_s"] + lim["gib"] * rates["gib_active_per_s"])
            + (reqs / 1e6) * req_rate
        )
        total_usd += usd

    for (j_name, loc, d_str), m in sorted(usage.get("job", {}).items()):
        key = (j_name, loc, True)
        if key not in limits_cache:
            limits_cache[key] = get_live_resource_limits(project_id=args.project, region=loc, resource_name=j_name, is_job=True, token=tok)
        lim = limits_cache[key]
        rates = get_region_rates(loc, card)
        usd = m["billable_s"] * (lim["vcpu"] * rates["vcpu_active_per_s"] + lim["gib"] * rates["gib_active_per_s"])
        total_usd += usd

    print(f"Total Estimated/Measured: ${total_usd:.4f} USD (INR {total_usd * fx:.2f})")
    print("Dry run completed. Zero database writes made.")


if __name__ == "__main__":
    main()
