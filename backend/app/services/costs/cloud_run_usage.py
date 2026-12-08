"""Cloud Run usage collector querying Cloud Monitoring API.

Fetches run.googleapis.com/container/billable_instance_time,
run.googleapis.com/container/cpu/allocation_time, and
run.googleapis.com/request_count directly from Cloud Monitoring API
(monitoring.googleapis.com/v3, timeSeries.list), grouped by
service/job, location, and day.

Reads live configured vCPU and GiB from Cloud Run v2 API per location.
If live limits cannot be retrieved (e.g. deleted service), marks the
event source as "estimated" rather than "measured".
"""
from __future__ import annotations

import logging
import os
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

# Cloud Run pricing tiers by region
# Tier 1: asia-south1 (Mumbai), us-central1, etc.
# Tier 2: asia-southeast1 (Singapore), etc.
TIER_1_REGIONS = {"asia-south1", "us-central1", "us-east1", "us-west1", "europe-west1"}
TIER_1_RATES = {
    "vcpu_active_per_s": 0.00002400,
    "gib_active_per_s": 0.00000250,
    "idle_rate_per_unit_s": 0.00000250,
}
TIER_2_RATES = {
    "vcpu_active_per_s": 0.00003360,
    "gib_active_per_s": 0.00000350,
    "idle_rate_per_unit_s": 0.00000350,
}


def get_region_rates(location: str, card: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    """Return Cloud Run vCPU, GiB, and idle rates for a given GCP location."""
    if location in TIER_1_REGIONS:
        return dict(TIER_1_RATES)
    cr_cfg = (card or {}).get("cloud_run", {})
    return {
        "vcpu_active_per_s": float(cr_cfg.get("vcpu_active_per_s", TIER_2_RATES["vcpu_active_per_s"])),
        "gib_active_per_s": float(cr_cfg.get("gib_active_per_s", TIER_2_RATES["gib_active_per_s"])),
        "idle_rate_per_unit_s": float(cr_cfg.get("idle_min_instance_per_unit_s", TIER_2_RATES["idle_rate_per_unit_s"])),
    }


def get_gcp_access_token() -> Optional[str]:
    """Retrieve an access token using Google ADC or the local gcloud CLI."""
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
) -> Dict[str, Any]:
    """Read live configured vCPU and GiB limits from Cloud Run v2 REST API.

    Returns {"vcpu": float, "gib": float, "is_live": bool}.
    If the API cannot be reached or the resource was deleted (404),
    returns defaults with is_live=False so callers label it "estimated".
    """
    default_vcpu = 2.0
    default_gib = 8.0 if is_job else 4.0

    tok = token or get_gcp_access_token()
    if not tok:
        return {"vcpu": default_vcpu, "gib": default_gib, "is_live": False}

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
                    return {"vcpu": vcpu, "gib": gib, "is_live": True}
            else:
                logger.info("Cloud Run v2 API returned %d for %s/%s; using fallback", resp.status_code, region, resource_name)
        finally:
            if close_client:
                http_client.close()
    except Exception as e:
        logger.warning("Failed to fetch live Cloud Run limits for %s/%s: %s", region, resource_name, e)

    return {"vcpu": default_vcpu, "gib": default_gib, "is_live": False}


def _query_monitoring_series(
    http_client: httpx.Client,
    project_id: str,
    tok: str,
    filter_expr: str,
    group_by_fields: List[str],
    st_str: str,
    et_str: str,
) -> List[Dict[str, Any]]:
    """Execute timeSeries.list against Cloud Monitoring API."""
    params: List[Tuple[str, str]] = [
        ("filter", filter_expr),
        ("interval.startTime", st_str),
        ("interval.endTime", et_str),
        ("aggregation.alignmentPeriod", "86400s"),
        ("aggregation.perSeriesAligner", "ALIGN_SUM"),
        ("aggregation.crossSeriesReducer", "REDUCE_SUM"),
    ]
    for g in group_by_fields:
        params.append(("aggregation.groupByFields", g))

    url = f"https://monitoring.googleapis.com/v3/projects/{project_id}/timeSeries"
    headers = {"Authorization": f"Bearer {tok}"}
    resp = http_client.get(url, params=params, headers=headers)
    if resp.status_code == 200:
        return resp.json().get("timeSeries", [])
    logger.warning("Cloud Monitoring API returned %d: %s", resp.status_code, resp.text[:200])
    return []


def fetch_billable_instance_time(
    start_time: datetime,
    end_time: datetime,
    project_id: str = DEFAULT_PROJECT_ID,
    service_name: Optional[str] = None,
    job_name: Optional[str] = None,
    token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """Query Cloud Monitoring API for daily billable time, active CPU time, and requests.

    Groups by (resource_name, location, day).
    Returns:
        {
            "service": { (svc_name, location, "YYYY-MM-DD"): {"billable_s": float, "active_s": float, "requests": float} },
            "job": { (job_name, location, "YYYY-MM-DD"): {"billable_s": float} },
        }
    """
    results: Dict[str, Any] = {"service": {}, "job": {}}
    tok = token or get_gcp_access_token()
    if not tok:
        logger.warning("No GCP access token; cannot query Cloud Monitoring API")
        return results

    st_str = start_time.strftime("%Y-%m-%dT%H:%M:%SZ")
    et_str = end_time.strftime("%Y-%m-%dT%H:%M:%SZ")

    svc_filter_extra = f' AND resource.labels.service_name="{service_name}"' if service_name else ""
    job_filter_extra = f' AND resource.labels.job_name="{job_name}"' if job_name else ""

    http_client = client or httpx.Client(timeout=15.0)
    close_client = client is None

    try:
        # 1. Service billable_instance_time
        svc_series = _query_monitoring_series(
            http_client, project_id, tok,
            f'metric.type="run.googleapis.com/container/billable_instance_time" AND resource.type="cloud_run_revision"{svc_filter_extra}',
            ["resource.labels.service_name", "resource.labels.location"],
            st_str, et_str,
        )
        for s in svc_series:
            labels = s.get("resource", {}).get("labels", {})
            s_name = labels.get("service_name", DEFAULT_SERVICE_NAME)
            loc = labels.get("location", DEFAULT_REGION)
            for pt in s.get("points", []):
                d_str = pt.get("interval", {}).get("startTime", "")[:10]
                val = float(pt.get("value", {}).get("doubleValue", 0.0))
                if d_str:
                    entry = results["service"].setdefault((s_name, loc, d_str), {"billable_s": 0.0, "active_s": 0.0, "requests": 0.0})
                    entry["billable_s"] = round(entry["billable_s"] + val, 2)

        # 2. Service cpu/allocation_time (active time)
        cpu_series = _query_monitoring_series(
            http_client, project_id, tok,
            f'metric.type="run.googleapis.com/container/cpu/allocation_time" AND resource.type="cloud_run_revision"{svc_filter_extra}',
            ["resource.labels.service_name", "resource.labels.location"],
            st_str, et_str,
        )
        for s in cpu_series:
            labels = s.get("resource", {}).get("labels", {})
            s_name = labels.get("service_name", DEFAULT_SERVICE_NAME)
            loc = labels.get("location", DEFAULT_REGION)
            for pt in s.get("points", []):
                d_str = pt.get("interval", {}).get("startTime", "")[:10]
                val = float(pt.get("value", {}).get("doubleValue", 0.0))
                if d_str and (s_name, loc, d_str) in results["service"]:
                    results["service"][(s_name, loc, d_str)]["active_s"] = round(val, 2)

        # 3. Service request_count
        req_series = _query_monitoring_series(
            http_client, project_id, tok,
            f'metric.type="run.googleapis.com/request_count" AND resource.type="cloud_run_revision"{svc_filter_extra}',
            ["resource.labels.service_name", "resource.labels.location"],
            st_str, et_str,
        )
        for s in req_series:
            labels = s.get("resource", {}).get("labels", {})
            s_name = labels.get("service_name", DEFAULT_SERVICE_NAME)
            loc = labels.get("location", DEFAULT_REGION)
            for pt in s.get("points", []):
                d_str = pt.get("interval", {}).get("startTime", "")[:10]
                v_obj = pt.get("value", {})
                val = float(v_obj.get("int64Value") or v_obj.get("doubleValue") or 0.0)
                if d_str and (s_name, loc, d_str) in results["service"]:
                    results["service"][(s_name, loc, d_str)]["requests"] += val

        # 4. Job billable_instance_time
        job_series = _query_monitoring_series(
            http_client, project_id, tok,
            f'metric.type="run.googleapis.com/container/billable_instance_time" AND resource.type="cloud_run_job"{job_filter_extra}',
            ["resource.labels.job_name", "resource.labels.location"],
            st_str, et_str,
        )
        for s in job_series:
            labels = s.get("resource", {}).get("labels", {})
            j_name = labels.get("job_name", DEFAULT_JOB_NAME)
            loc = labels.get("location", DEFAULT_REGION)
            for pt in s.get("points", []):
                d_str = pt.get("interval", {}).get("startTime", "")[:10]
                val = float(pt.get("value", {}).get("doubleValue", 0.0))
                if d_str:
                    entry = results["job"].setdefault((j_name, loc, d_str), {"billable_s": 0.0})
                    entry["billable_s"] = round(entry["billable_s"] + val, 2)
    finally:
        if close_client:
            http_client.close()

    return results


def sync_cloud_run_usage_events(
    start_date: date,
    end_date: date,
    project_id: str = DEFAULT_PROJECT_ID,
    region: str = DEFAULT_REGION,
    service_name: Optional[str] = None,
    job_name: Optional[str] = None,
    fx_rate: Optional[float] = None,
    dry_run: bool = False,
    token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
    include_jobs: bool = True,
) -> List[Any]:
    """Sync Cloud Run service and job usage from Cloud Monitoring into cost ledger."""
    tok = token or get_gcp_access_token()
    if not tok:
        logger.warning("No GCP access token available; skipping Cloud Run usage sync")
        return []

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

    events = []
    card = get_active_rate_card()
    active_fx = float(fx_rate or card.get("usd_to_inr", 95.0))
    limits_cache: Dict[Tuple[str, str, bool], Dict[str, Any]] = {}

    def _get_limits(name: str, loc: str, is_job: bool) -> Dict[str, Any]:
        key = (name, loc, is_job)
        if key not in limits_cache:
            limits_cache[key] = get_live_resource_limits(
                project_id=project_id,
                region=loc,
                resource_name=name,
                is_job=is_job,
                token=tok,
                client=client,
            )
        return limits_cache[key]

    # Service events
    for (s_name, loc, d_str), metrics in sorted(usage.get("service", {}).items()):
        billable_s = metrics["billable_s"]
        if billable_s <= 0 or dry_run:
            continue
        limits = _get_limits(s_name, loc, False)
        rates = get_region_rates(loc, card)
        active_s = min(billable_s, metrics.get("active_s", 0.0))
        idle_s = max(0.0, billable_s - active_s)
        reqs = metrics.get("requests", 0.0)
        source_label = "measured" if limits.get("is_live") else "estimated"
        curr_d = date.fromisoformat(d_str)

        ev = record_event(
            category="cloud_run_service",
            operation="daily_instance_time",
            units={
                "duration_s": billable_s,
                "idle_seconds": idle_s,
                "active_seconds": active_s,
                "requests": reqs,
                "vcpu": limits["vcpu"],
                "gib": limits["gib"],
                "location": loc,
                "service_name": s_name,
                "idle_rate_per_unit_s": rates["idle_rate_per_unit_s"],
                "vcpu_active_per_s": rates["vcpu_active_per_s"],
                "gib_active_per_s": rates["gib_active_per_s"],
            },
            source=source_label,
            dedupe_key=f"cloudrun:service:{loc}:{s_name}:{d_str}",
            note=f"Cloud Monitoring {loc}/{s_name} {d_str} (idle={idle_s:.1f}s, active={active_s:.1f}s, reqs={int(reqs)})",
            fx_rate=active_fx,
            occurred_at=datetime.combine(curr_d, time(23, 59, 59), tzinfo=timezone.utc),
        )
        if ev:
            events.append(ev)

    # Job events
    jobs = usage.get("job", {}) if include_jobs else {}
    for (j_name, loc, d_str), metrics in sorted(jobs.items()):
        billable_s = metrics["billable_s"]
        if billable_s <= 0 or dry_run:
            continue
        limits = _get_limits(j_name, loc, True)
        source_label = "measured" if limits.get("is_live") else "estimated"
        curr_d = date.fromisoformat(d_str)

        ev = record_event(
            category="cloud_run_job",
            operation="daily_instance_time",
            units={
                "duration_s": billable_s,
                "vcpu": limits["vcpu"],
                "gib": limits["gib"],
                "location": loc,
                "job_name": j_name,
            },
            source=source_label,
            dedupe_key=f"cloudrun:job:{loc}:{j_name}:{d_str}",
            note=f"Cloud Monitoring {loc}/{j_name} {d_str} ({billable_s:.1f}s)",
            fx_rate=active_fx,
            occurred_at=datetime.combine(curr_d, time(23, 59, 59), tzinfo=timezone.utc),
        )
        if ev:
            events.append(ev)

    logger.info("Synced %d Cloud Run usage events for %s to %s", len(events), start_date, end_date)
    return events
