"""Cloud Run usage collector querying Cloud Monitoring API.

Fetches run.googleapis.com/container/billable_instance_time directly from
the Cloud Monitoring API (monitoring.googleapis.com/v3, timeSeries.list),
reads live configured vCPU and GiB from Cloud Run v2 API, and records
daily measured cost events with idempotent dedupe keys.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

from backend.app.services.costs.ledger import record_event
from backend.app.services.costs.rate_card import get_active_rate_card

logger = logging.getLogger(__name__)

DEFAULT_PROJECT_ID = "qshala-quiz"
DEFAULT_REGION = "asia-southeast1"
DEFAULT_SERVICE_NAME = "qshala-quiz-intelligence"
DEFAULT_JOB_NAME = "qshala-ingestion-worker"


def get_gcp_access_token() -> Optional[str]:
    """Retrieve an access token using Google ADC or the local gcloud CLI.

    In production Cloud Run, uses google.auth.default() via instance metadata.
    In local development, falls back to `gcloud auth print-access-token`.
    """
    env_token = os.getenv("GCP_ACCESS_TOKEN")
    if env_token:
        return env_token.strip()

    try:
        import google.auth
        from google.auth.transport.requests import Request

        creds, _ = google.auth.default(
            scopes=[
                "https://www.googleapis.com/auth/monitoring.read",
                "https://www.googleapis.com/auth/cloud-platform",
            ]
        )
        if creds:
            creds.refresh(Request())
            if creds.token:
                return creds.token
    except Exception as e:
        logger.debug("google.auth.default() token fetch not available: %s", e)

    # Local CLI fallback
    try:
        cmd = "gcloud.cmd auth print-access-token" if os.name == "nt" else "gcloud auth print-access-token"
        tok = subprocess.check_output(cmd, shell=True, stderr=subprocess.DEVNULL).decode().strip()
        if tok:
            return tok
    except Exception as e:
        logger.debug("gcloud CLI token fetch failed: %s", e)

    return None


def parse_cpu_limit(cpu_val: Any) -> float:
    """Parse Cloud Run CPU limit (e.g. '2', '2000m', 2.0) into float vCPU."""
    if cpu_val is None:
        return 2.0
    s = str(cpu_val).strip()
    if s.endswith("m"):
        try:
            return float(s[:-1]) / 1000.0
        except ValueError:
            return 2.0
    try:
        return float(s)
    except ValueError:
        return 2.0


def parse_memory_limit(mem_val: Any) -> float:
    """Parse Cloud Run memory limit (e.g. '4Gi', '8Gi', '4096Mi') into float GiB."""
    if mem_val is None:
        return 4.0
    s = str(mem_val).strip()
    if s.endswith("Gi"):
        try:
            return float(s[:-2])
        except ValueError:
            pass
    elif s.endswith("G"):
        try:
            return float(s[:-1]) * 1e9 / (1024 ** 3)
        except ValueError:
            pass
    elif s.endswith("Mi"):
        try:
            return float(s[:-2]) / 1024.0
        except ValueError:
            pass
    elif s.endswith("M"):
        try:
            return float(s[:-1]) * 1e6 / (1024 ** 3)
        except ValueError:
            pass
    try:
        return float(s)
    except ValueError:
        return 4.0


def get_live_resource_limits(
    project_id: str = DEFAULT_PROJECT_ID,
    region: str = DEFAULT_REGION,
    resource_name: str = DEFAULT_SERVICE_NAME,
    is_job: bool = False,
    token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> Dict[str, float]:
    """Read live configured vCPU and GiB limits from Cloud Run v2 REST API.

    Falls back to sensible defaults (2 vCPU / 4 GiB for service, 2 vCPU / 8 GiB for job)
    if the API cannot be reached or credentials lack run.services.get permission.
    """
    default_vcpu = 2.0
    default_gib = 8.0 if is_job else 4.0

    tok = token or get_gcp_access_token()
    if not tok:
        logger.info("No GCP access token available; using default Cloud Run limits (%g vCPU, %g GiB)", default_vcpu, default_gib)
        return {"vcpu": default_vcpu, "gib": default_gib}

    kind = "jobs" if is_job else "services"
    url = f"https://run.googleapis.com/v2/projects/{project_id}/locations/{region}/{kind}/{resource_name}"
    headers = {"Authorization": f"Bearer {tok}"}

    try:
        http_client = client or httpx.Client(timeout=10.0)
        close_client = client is None
        try:
            resp = http_client.get(url, headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                if is_job:
                    containers = data.get("template", {}).get("template", {}).get("containers", [])
                else:
                    containers = data.get("template", {}).get("containers", [])
                if containers:
                    limits = containers[0].get("resources", {}).get("limits", {})
                    vcpu = parse_cpu_limit(limits.get("cpu", default_vcpu))
                    gib = parse_memory_limit(limits.get("memory", default_gib))
                    return {"vcpu": vcpu, "gib": gib}
            else:
                logger.warning("Cloud Run v2 API returned status %d for %s: %s", resp.status_code, resource_name, resp.text[:200])
        finally:
            if close_client:
                http_client.close()
    except Exception as e:
        logger.warning("Failed to fetch live Cloud Run limits for %s: %s", resource_name, e)

    return {"vcpu": default_vcpu, "gib": default_gib}


def fetch_billable_instance_time(
    start_time: datetime,
    end_time: datetime,
    project_id: str = DEFAULT_PROJECT_ID,
    service_name: str = DEFAULT_SERVICE_NAME,
    job_name: str = DEFAULT_JOB_NAME,
    token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Dict[str, float]]:
    """Query Cloud Monitoring API for daily billable instance seconds.

    Returns:
        {
            "service": { "YYYY-MM-DD": billable_seconds, ... },
            "job": { "YYYY-MM-DD": billable_seconds, ... },
        }
    """
    results: Dict[str, Dict[str, float]] = {"service": {}, "job": {}}
    tok = token or get_gcp_access_token()
    if not tok:
        logger.warning("No GCP access token; cannot query Cloud Monitoring API")
        return results

    st_str = start_time.strftime("%Y-%m-%dT%H:%M:%SZ")
    et_str = end_time.strftime("%Y-%m-%dT%H:%M:%SZ")

    queries = [
        (
            "service",
            f'metric.type="run.googleapis.com/container/billable_instance_time" AND resource.type="cloud_run_revision" AND resource.labels.service_name="{service_name}"',
            "resource.labels.service_name",
        ),
        (
            "job",
            f'metric.type="run.googleapis.com/container/billable_instance_time" AND resource.type="cloud_run_job" AND resource.labels.job_name="{job_name}"',
            "resource.labels.job_name",
        ),
    ]

    http_client = client or httpx.Client(timeout=15.0)
    close_client = client is None

    try:
        for target_key, filter_expr, group_by in queries:
            params = [
                ("filter", filter_expr),
                ("interval.startTime", st_str),
                ("interval.endTime", et_str),
                ("aggregation.alignmentPeriod", "86400s"),
                ("aggregation.perSeriesAligner", "ALIGN_SUM"),
                ("aggregation.crossSeriesReducer", "REDUCE_SUM"),
                ("aggregation.groupByFields", group_by),
            ]
            url = f"https://monitoring.googleapis.com/v3/projects/{project_id}/timeSeries"
            headers = {"Authorization": f"Bearer {tok}"}

            try:
                resp = http_client.get(url, params=params, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    series = data.get("timeSeries", [])
                    if series:
                        points = series[0].get("points", [])
                        for pt in points:
                            intvl = pt.get("interval", {})
                            pt_st = intvl.get("startTime", "")[:10]
                            val = float(pt.get("value", {}).get("doubleValue", 0.0))
                            if pt_st:
                                results[target_key][pt_st] = round(val, 2)
                else:
                    logger.warning("Cloud Monitoring API returned %d for %s: %s", resp.status_code, target_key, resp.text[:200])
            except Exception as e:
                logger.warning("Error querying Cloud Monitoring API for %s: %s", target_key, e)
    finally:
        if close_client:
            http_client.close()

    return results


def sync_cloud_run_usage_events(
    start_date: date,
    end_date: date,
    project_id: str = DEFAULT_PROJECT_ID,
    region: str = DEFAULT_REGION,
    service_name: str = DEFAULT_SERVICE_NAME,
    job_name: str = DEFAULT_JOB_NAME,
    fx_rate: Optional[float] = None,
    dry_run: bool = False,
    token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> List[Any]:
    """Sync Cloud Run service and job usage from Cloud Monitoring into cost ledger.

    Records daily events with source="measured" and idempotent dedupe keys:
      - Service: cloudrun:service:{service_name}:{YYYY-MM-DD}
      - Job:     cloudrun:job:{job_name}:{YYYY-MM-DD}
    """
    tok = token or get_gcp_access_token()
    if not tok:
        logger.warning("No GCP access token available; skipping Cloud Run usage sync")
        return []

    # 1. Fetch live resource limits
    svc_limits = get_live_resource_limits(
        project_id=project_id,
        region=region,
        resource_name=service_name,
        is_job=False,
        token=tok,
        client=client,
    )
    job_limits = get_live_resource_limits(
        project_id=project_id,
        region=region,
        resource_name=job_name,
        is_job=True,
        token=tok,
        client=client,
    )

    # 2. Query Monitoring API for interval [start_date 00:00:00Z, end_date + 1 day 00:00:00Z]
    st = datetime.combine(start_date, time.min, tzinfo=timezone.utc)
    et = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=timezone.utc)

    usage = fetch_billable_instance_time(
        start_time=st,
        end_time=et,
        project_id=project_id,
        service_name=service_name,
        job_name=job_name,
        token=tok,
        client=client,
    )

    svc_days = usage.get("service", {})
    job_days = usage.get("job", {})

    events = []
    card = get_active_rate_card()
    active_fx = float(fx_rate or card.get("usd_to_inr", 95.0))

    # Iterate day by day in range
    curr = start_date
    while curr <= end_date:
        d_str = curr.strftime("%Y-%m-%d")

        # Service event
        if d_str in svc_days:
            sec = svc_days[d_str]
            if not dry_run:
                ev = record_event(
                    category="cloud_run_service",
                    operation="daily_instance_time",
                    units={
                        "duration_s": sec,
                        "vcpu": svc_limits["vcpu"],
                        "gib": svc_limits["gib"],
                        "min_instances": 1,
                    },
                    source="measured",
                    dedupe_key=f"cloudrun:service:{service_name}:{d_str}",
                    note=f"Cloud Monitoring billable instance time for {d_str} ({sec:.1f}s)",
                    fx_rate=active_fx,
                    occurred_at=datetime.combine(curr, time(23, 59, 59), tzinfo=timezone.utc),
                )
                if ev:
                    events.append(ev)

        # Job event (record if activity occurred or positive duration)
        if d_str in job_days:
            sec = job_days[d_str]
            if sec > 0 and not dry_run:
                ev = record_event(
                    category="cloud_run_job",
                    operation="daily_instance_time",
                    units={
                        "duration_s": sec,
                        "vcpu": job_limits["vcpu"],
                        "gib": job_limits["gib"],
                    },
                    source="measured",
                    dedupe_key=f"cloudrun:job:{job_name}:{d_str}",
                    note=f"Cloud Monitoring billable job time for {d_str} ({sec:.1f}s)",
                    fx_rate=active_fx,
                    occurred_at=datetime.combine(curr, time(23, 59, 59), tzinfo=timezone.utc),
                )
                if ev:
                    events.append(ev)

        curr += timedelta(days=1)

    logger.info("Synced %d Cloud Run usage events for %s to %s", len(events), start_date, end_date)
    return events
