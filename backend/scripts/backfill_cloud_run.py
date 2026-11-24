"""Backfill historical Cloud Run billable instance time from Cloud Monitoring API.

Queries run.googleapis.com/container/billable_instance_time across available
history (~6 weeks), prices at live vCPU/GiB rates, and writes idempotent
CostEvent rows with source="measured".

Usage:
  python backend/scripts/backfill_cloud_run.py --dry-run
  python backend/scripts/backfill_cloud_run.py --apply
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone

# Ensure project root is in path
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.app.services.costs.cloud_run_usage import (
    DEFAULT_JOB_NAME,
    DEFAULT_PROJECT_ID,
    DEFAULT_REGION,
    DEFAULT_SERVICE_NAME,
    fetch_billable_instance_time,
    get_gcp_access_token,
    get_live_resource_limits,
    sync_cloud_run_usage_events,
)
from backend.app.services.costs.rate_card import get_active_rate_card

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("backfill_cloud_run")


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill Cloud Run billable usage from Monitoring API")
    parser.add_argument("--dry-run", action="store_true", default=False, help="Preview events without writing to database")
    parser.add_argument("--apply", action="store_true", default=False, help="Write backfilled events to database")
    parser.add_argument("--start-date", type=str, default=None, help="Start date (YYYY-MM-DD), default: 42 days ago")
    parser.add_argument("--end-date", type=str, default=None, help="End date (YYYY-MM-DD), default: today")
    parser.add_argument("--project", type=str, default=DEFAULT_PROJECT_ID)
    parser.add_argument("--region", type=str, default=DEFAULT_REGION)
    parser.add_argument("--service", type=str, default=DEFAULT_SERVICE_NAME)
    parser.add_argument("--job", type=str, default=DEFAULT_JOB_NAME)

    args = parser.parse_args()

    if not args.apply and not args.dry_run:
        print("Must specify either --dry-run or --apply. Defaulting to --dry-run.")
        dry_run = True
    else:
        dry_run = not args.apply

    today = datetime.now(timezone.utc).date()
    start_d = date.fromisoformat(args.start_date) if args.start_date else (today - timedelta(days=42))
    end_d = date.fromisoformat(args.end_date) if args.end_date else today

    tok = get_gcp_access_token()
    if not tok:
        print("ERROR: No GCP access token available. Run 'gcloud auth login' or set GCP_ACCESS_TOKEN.")
        sys.exit(1)

    print(f"=== Cloud Run Monitoring Backfill {'[DRY RUN]' if dry_run else '[APPLY]'} ===")
    print(f"Target Range: {start_d} to {end_d}")
    print(f"Project:      {args.project}")
    print(f"Region:       {args.region}")
    print(f"Service:      {args.service}")
    print(f"Job:          {args.job}")

    # 1. Fetch live limits
    svc_limits = get_live_resource_limits(
        project_id=args.project,
        region=args.region,
        resource_name=args.service,
        is_job=False,
        token=tok,
    )
    job_limits = get_live_resource_limits(
        project_id=args.project,
        region=args.region,
        resource_name=args.job,
        is_job=True,
        token=tok,
    )
    print(f"Live Service Config: {svc_limits['vcpu']} vCPU, {svc_limits['gib']} GiB")
    print(f"Live Job Config:     {job_limits['vcpu']} vCPU, {job_limits['gib']} GiB")

    card = get_active_rate_card()
    fx = float(card.get("usd_to_inr", 95.0))
    print(f"Active FX Rate:      ₹{fx:.2f} per USD")

    # 2. Fetch billable instance time
    st = datetime.combine(start_d, datetime.min.time(), tzinfo=timezone.utc)
    et = datetime.combine(end_d + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
    usage = fetch_billable_instance_time(
        start_time=st,
        end_time=et,
        project_id=args.project,
        service_name=args.service,
        job_name=args.job,
        token=tok,
    )

    svc_days = usage.get("service", {})
    job_days = usage.get("job", {})

    print(f"\nMonitoring API Returned:")
    print(f"  Service '{args.service}': {len(svc_days)} daily data points")
    print(f"  Job '{args.job}':     {len(job_days)} daily data points")

    # Rates
    cr_cfg = card.get("cloud_run", {})
    idle_rate = float(cr_cfg.get("idle_min_instance_per_unit_s", 0.00000350))
    vcpu_active = float(cr_cfg.get("vcpu_active_per_s", 0.00003360))
    gib_active = float(cr_cfg.get("gib_active_per_s", 0.00000350))

    svc_sec_total = sum(svc_days.values())
    job_sec_total = sum(job_days.values())

    svc_usd_total = svc_sec_total * (svc_limits["vcpu"] + svc_limits["gib"]) * idle_rate
    job_usd_total = job_sec_total * (job_limits["vcpu"] * vcpu_active + job_limits["gib"] * gib_active)

    print(f"\nAggregated Backfill Totals:")
    print(f"  Service: {svc_sec_total:.1f} s ({svc_sec_total/3600:.2f} hrs) -> ${svc_usd_total:.4f} USD (₹{svc_usd_total*fx:.2f} INR)")
    print(f"  Job:     {job_sec_total:.1f} s ({job_sec_total/3600:.2f} hrs) -> ${job_usd_total:.4f} USD (₹{job_usd_total*fx:.2f} INR)")
    print(f"  Combined: ${svc_usd_total + job_usd_total:.4f} USD (₹{(svc_usd_total + job_usd_total)*fx:.2f} INR)")

    if not dry_run:
        events = sync_cloud_run_usage_events(
            start_date=start_d,
            end_date=end_d,
            project_id=args.project,
            region=args.region,
            service_name=args.service,
            job_name=args.job,
            fx_rate=fx,
            dry_run=False,
            token=tok,
        )
        print(f"\nSuccessfully wrote {len(events)} CostEvent records to ledger (ON CONFLICT DO NOTHING).")
    else:
        print("\nDry run completed. Zero writes made. Pass --apply to write records.")


if __name__ == "__main__":
    main()
