"""BigQuery billing_export reconciliation for QShala Quiz Intelligence platform.

Scope rule (strictly enforced):
- Only QShala Quiz Intelligence platform services are included:
  - Project `qshala-quiz`: service.description IN (
      'Cloud Run', 'Artifact Registry', 'Cloud Build', 'Cloud Storage',
      'Secret Manager', 'Cloud Monitoring', 'Cloud Logging'
    )
  - Project `gen-lang-client-0400538372`: service.description = 'Gemini API'
- Compute Engine, Networking, VM Manager, and other non-platform services
  are NEVER included in any ledger, reconciliation, or Costing tab total.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.models.cost import CostEvent
from backend.app.services.costs.ledger import record_event

logger = logging.getLogger(__name__)

DEFAULT_BQ_PROJECT = "qshala-quiz"
DEFAULT_BQ_TABLE = "qshala-quiz.billing_export.gcp_billing_export_v1_015F75_BBBB58_56592E"

PLATFORM_PROJECT_ID = "qshala-quiz"
ALLOWED_PLATFORM_SERVICES = (
    "Cloud Run",
    "Artifact Registry",
    "Cloud Build",
    "Cloud Storage",
    "Secret Manager",
    "Cloud Monitoring",
    "Cloud Logging",
)
GEMINI_PROJECT_ID = "gen-lang-client-0400538372"
GEMINI_SERVICE_NAME = "Gemini API"


def _get_gcp_access_token() -> Optional[str]:
    """Retrieve a GCP access token via ADC or gcloud CLI."""
    env_token = os.getenv("GCP_ACCESS_TOKEN")
    if env_token:
        return env_token.strip()
    try:
        import google.auth
        from google.auth.transport.requests import Request
        creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/bigquery.readonly"])
        if creds:
            creds.refresh(Request())
            if creds.token:
                return creds.token
    except Exception:
        pass
    try:
        import subprocess
        cmd = "gcloud.cmd auth print-access-token" if os.name == "nt" else "gcloud auth print-access-token"
        tok = subprocess.check_output(cmd, shell=True, stderr=subprocess.DEVNULL).decode().strip()
        if tok:
            return tok
    except Exception:
        pass
    return None


def extract_model_from_sku(sku: str) -> str:
    """Map a BigQuery Gemini API SKU description to our normalized model name."""
    s = (sku or "").lower()
    if "gemini-embedding-001" in s or "embedding" in s:
        return "gemini-embedding-001"
    m = re.search(r"gemini[\s-]+(\d+(?:\.\d+)?)[\s-]+flash[\s-]+lite", s)
    if m:
        return f"gemini-{m.group(1)}-flash-lite"
    m = re.search(r"gemini[\s-]+(\d+(?:\.\d+)?)[\s-]+flash", s)
    if m:
        return f"gemini-{m.group(1)}-flash"
    m = re.search(r"gemini[\s-]+(\d+(?:\.\d+)?)[\s-]+pro", s)
    if m:
        return f"gemini-{m.group(1)}-pro"
    return "gemini-other"


def build_platform_billing_sql(table_fqn: str = DEFAULT_BQ_TABLE, start_date: Optional[date] = None, end_date: Optional[date] = None) -> str:
    """Build BigQuery Standard SQL with explicit platform-only service filters."""
    services_sql = ", ".join(f"'{s}'" for s in ALLOWED_PLATFORM_SERVICES)
    date_clauses = []
    if start_date:
        date_clauses.append(f"DATE(usage_start_time) >= '{start_date.isoformat()}'")
    if end_date:
        date_clauses.append(f"DATE(usage_start_time) <= '{end_date.isoformat()}'")
    date_filter = (" AND " + " AND ".join(date_clauses)) if date_clauses else ""

    return f"""
    SELECT
      project.id AS project_id,
      service.description AS service,
      currency,
      ROUND(SUM(cost), 4) AS gross_cost,
      ROUND(SUM(IFNULL((SELECT SUM(c.amount) FROM UNNEST(credits) c), 0)), 4) AS credits,
      ROUND(SUM(cost) + SUM(IFNULL((SELECT SUM(c.amount) FROM UNNEST(credits) c), 0)), 4) AS net_cost,
      MIN(DATE(usage_start_time)) AS min_day,
      MAX(DATE(usage_start_time)) AS max_day
    FROM `{table_fqn}`
    WHERE (
      (project.id = '{PLATFORM_PROJECT_ID}' AND service.description IN ({services_sql}))
      OR (project.id = '{GEMINI_PROJECT_ID}' AND service.description = '{GEMINI_SERVICE_NAME}')
    ){date_filter}
    GROUP BY 1, 2, 3
    ORDER BY 1, 4 DESC
    """.strip()


def build_gemini_daily_sku_sql(table_fqn: str = DEFAULT_BQ_TABLE, start_date: Optional[date] = None, end_date: Optional[date] = None) -> str:
    """Build BigQuery SQL for daily & per-SKU Gemini API billing."""
    date_clauses = []
    if start_date:
        date_clauses.append(f"DATE(usage_start_time) >= '{start_date.isoformat()}'")
    if end_date:
        date_clauses.append(f"DATE(usage_start_time) <= '{end_date.isoformat()}'")
    date_filter = (" AND " + " AND ".join(date_clauses)) if date_clauses else ""

    return f"""
    SELECT
      CAST(DATE(usage_start_time) AS STRING) AS day,
      sku.description AS sku,
      currency,
      ROUND(SUM(usage.amount), 2) AS usage_amount,
      ROUND(SUM(cost) + SUM(IFNULL((SELECT SUM(c.amount) FROM UNNEST(credits) c), 0)), 4) AS net_cost
    FROM `{table_fqn}`
    WHERE project.id = '{GEMINI_PROJECT_ID}'
      AND service.description = '{GEMINI_SERVICE_NAME}'
      {date_filter}
    GROUP BY 1, 2, 3
    ORDER BY 1 DESC, 5 DESC
    """.strip()


def aggregate_billing_export_rows(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregate BigQuery billing export rows, strictly filtering to platform-only services."""
    gemini_gross = 0.0
    gemini_net = 0.0
    cloud_run_gross = 0.0
    cloud_run_net = 0.0
    platform_other_gross = 0.0
    platform_other_net = 0.0
    by_service: Dict[str, Dict[str, float]] = {}
    min_day: Optional[str] = None
    max_day: Optional[str] = None

    allowed_set = set(ALLOWED_PLATFORM_SERVICES)

    for row in rows:
        proj = (row.get("project_id") or "").strip()
        svc = (row.get("service") or "").strip()
        gross = float(row.get("gross_cost") or 0.0)
        net = float(row.get("net_cost") if row.get("net_cost") is not None else gross)

        if proj == GEMINI_PROJECT_ID and svc == GEMINI_SERVICE_NAME:
            gemini_gross += gross
            gemini_net += net
        elif proj == PLATFORM_PROJECT_ID and svc in allowed_set:
            if svc == "Cloud Run":
                cloud_run_gross += gross
                cloud_run_net += net
            else:
                platform_other_gross += gross
                platform_other_net += net
        else:
            continue

        entry = by_service.setdefault(svc, {"gross_inr": 0.0, "net_inr": 0.0})
        entry["gross_inr"] = round(entry["gross_inr"] + gross, 4)
        entry["net_inr"] = round(entry["net_inr"] + net, 4)

        r_min = row.get("min_day")
        r_max = row.get("max_day")
        if r_min and (min_day is None or r_min < min_day):
            min_day = r_min
        if r_max and (max_day is None or r_max > max_day):
            max_day = r_max

    return {
        "gemini_billed_gross_inr": round(gemini_gross, 2),
        "gemini_billed_net_inr": round(gemini_net, 2),
        "cloud_run_billed_gross_inr": round(cloud_run_gross, 2),
        "cloud_run_billed_net_inr": round(cloud_run_net, 2),
        "platform_other_billed_inr": round(platform_other_net, 2),
        "total_platform_billed_gross_inr": round(gemini_gross + cloud_run_gross + platform_other_gross, 2),
        "total_platform_billed_net_inr": round(gemini_net + cloud_run_net + platform_other_net, 2),
        "by_service": by_service,
        "min_day": min_day,
        "max_day": max_day,
    }


def _run_bq_sql(
    sql: str,
    project_id: str = DEFAULT_BQ_PROJECT,
    token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> List[Dict[str, Any]]:
    tok = token or _get_gcp_access_token()
    if not tok:
        return []
    url = f"https://bigquery.googleapis.com/bigquery/v2/projects/{project_id}/queries"
    http_client = client or httpx.Client(timeout=20.0)
    close_client = client is None
    try:
        resp = http_client.post(
            url,
            json={"query": sql, "useLegacySql": False},
            headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
        )
        if resp.status_code != 200:
            logger.warning("BigQuery REST API returned %d: %s", resp.status_code, resp.text[:250])
            return []
        data = resp.json()
        fields = [f["name"] for f in data.get("schema", {}).get("fields", [])]
        parsed: List[Dict[str, Any]] = []
        for r in data.get("rows", []):
            vals = [cell.get("v") for cell in r.get("f", [])]
            parsed.append(dict(zip(fields, vals)))
        return parsed
    except Exception as e:
        logger.warning("BigQuery query failed: %s", e)
        return []
    finally:
        if close_client:
            http_client.close()


def query_bigquery_billing_export(
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    project_id: str = DEFAULT_BQ_PROJECT,
    table_fqn: Optional[str] = None,
    token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> List[Dict[str, Any]]:
    fqn = (table_fqn or os.getenv("BQ_BILLING_EXPORT_TABLE") or DEFAULT_BQ_TABLE).strip()
    sql = build_platform_billing_sql(table_fqn=fqn, start_date=start_date, end_date=end_date)
    return _run_bq_sql(sql, project_id=project_id, token=token, client=client)


def query_gemini_daily_sku_billing(
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    project_id: str = DEFAULT_BQ_PROJECT,
    table_fqn: Optional[str] = None,
    token: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> List[Dict[str, Any]]:
    fqn = (table_fqn or os.getenv("BQ_BILLING_EXPORT_TABLE") or DEFAULT_BQ_TABLE).strip()
    sql = build_gemini_daily_sku_sql(table_fqn=fqn, start_date=start_date, end_date=end_date)
    return _run_bq_sql(sql, project_id=project_id, token=token, client=client)


def sync_gemini_billed_events(
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    fx_rate: float = 93.1553,
    gemini_sku_rows: Optional[List[Dict[str, Any]]] = None,
) -> List[CostEvent]:
    """Record daily BigQuery-billed Gemini API events (source='billed', operation='bigquery_billing')."""
    rows = gemini_sku_rows if gemini_sku_rows is not None else query_gemini_daily_sku_billing(start_date=start_date, end_date=end_date)
    by_day: Dict[str, float] = {}
    for r in rows:
        d = (r.get("day") or "")[:10]
        if not d:
            continue
        by_day[d] = by_day.get(d, 0.0) + float(r.get("net_cost") or 0.0)

    events: List[CostEvent] = []
    for d_str, inr_val in sorted(by_day.items()):
        if inr_val <= 0:
            continue
        curr_d = date.fromisoformat(d_str)
        ev = record_event(
            category="gemini",
            operation="bigquery_billing",
            units={"billed_inr": round(inr_val, 4)},
            source="billed",
            cost_inr=round(inr_val, 4),
            cost_usd=round(inr_val / fx_rate, 6),
            fx_rate=fx_rate,
            period=curr_d.strftime("%Y-%m"),
            dedupe_key=f"bq:gemini:{d_str}",
            note=f"BigQuery billing_export Gemini API for {d_str}",
            occurred_at=datetime.combine(curr_d, time(23, 59, 59), tzinfo=timezone.utc),
        )
        if ev:
            events.append(ev)
    return events


def reconcile_platform_costs(
    db: Session,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    billing_rows: Optional[List[Dict[str, Any]]] = None,
    gemini_sku_rows: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Compare BigQuery billed platform totals against metered CostEvent rows (daily & per model)."""
    rows = billing_rows if billing_rows is not None else query_bigquery_billing_export(start_date=start_date, end_date=end_date)
    billed = aggregate_billing_export_rows(rows)

    eff_start = start_date or (date.fromisoformat(billed["min_day"]) if billed["min_day"] else date.today() - timedelta(days=14))
    eff_end = end_date or (date.fromisoformat(billed["max_day"]) if billed["max_day"] else date.today())

    st_dt = datetime.combine(eff_start, time.min, tzinfo=timezone.utc)
    et_dt = datetime.combine(eff_end + timedelta(days=1), time.min, tzinfo=timezone.utc)

    gem_events = (
        db.query(CostEvent)
        .filter(
            CostEvent.category == "gemini",
            CostEvent.operation.notin_(("invoice", "bigquery_billing")),
            CostEvent.occurred_at >= st_dt,
            CostEvent.occurred_at < et_dt,
        )
        .all()
    )

    gem_metered_by_day: Dict[str, float] = {}
    gem_metered_by_model: Dict[str, float] = {}
    gem_metered_total = 0.0
    for ev in gem_events:
        inr = float(ev.cost_inr or 0.0)
        gem_metered_total += inr
        d_str = ev.occurred_at.strftime("%Y-%m-%d") if ev.occurred_at else ""
        if d_str:
            gem_metered_by_day[d_str] = gem_metered_by_day.get(d_str, 0.0) + inr
        m = (ev.model or "gemini-3.5-flash-lite").lower().strip()
        gem_metered_by_model[m] = gem_metered_by_model.get(m, 0.0) + inr

    sku_rows = gemini_sku_rows if gemini_sku_rows is not None else (
        query_gemini_daily_sku_billing(start_date=eff_start, end_date=eff_end) if billing_rows is None else []
    )
    gem_billed_by_day: Dict[str, float] = {}
    gem_billed_by_model: Dict[str, float] = {}
    for r in sku_rows:
        d_str = (r.get("day") or "")[:10]
        net = float(r.get("net_cost") or 0.0)
        mod = extract_model_from_sku(r.get("sku") or "")
        if d_str:
            gem_billed_by_day[d_str] = gem_billed_by_day.get(d_str, 0.0) + net
        gem_billed_by_model[mod] = gem_billed_by_model.get(mod, 0.0) + net

    cr_metered = float(
        db.query(func.coalesce(func.sum(CostEvent.cost_inr), 0.0))
        .filter(
            CostEvent.category.in_(("cloud_run_service", "cloud_run_job")),
            CostEvent.operation != "invoice",
            CostEvent.occurred_at >= st_dt,
            CostEvent.occurred_at < et_dt,
        )
        .scalar() or 0.0
    )

    def _gap(metered: float, billed_val: float) -> Dict[str, Any]:
        diff = round(metered - billed_val, 2)
        pct = round((diff / billed_val) * 100.0, 2) if billed_val > 0 else 0.0
        return {
            "metered_inr": round(metered, 2),
            "billed_net_inr": round(billed_val, 2),
            "gap_inr": diff,
            "gap_pct": pct,
        }

    all_days = sorted(set(gem_metered_by_day.keys()) | set(gem_billed_by_day.keys()))
    gemini_daily = [
        {"day": d, **_gap(gem_metered_by_day.get(d, 0.0), gem_billed_by_day.get(d, 0.0))}
        for d in all_days
    ]
    # Headline: billed for exported days, measured for days not yet exported
    gemini_headline_inr = round(
        sum(gem_billed_by_day[d] if d in gem_billed_by_day else gem_metered_by_day.get(d, 0.0) for d in all_days),
        2,
    )

    all_models = sorted(set(gem_metered_by_model.keys()) | set(gem_billed_by_model.keys()))
    gemini_by_model = [
        {"model": m, **_gap(gem_metered_by_model.get(m, 0.0), gem_billed_by_model.get(m, 0.0))}
        for m in all_models
    ]

    return {
        "range": {"start": eff_start.isoformat(), "end": eff_end.isoformat()},
        "scope": "platform_only",
        "gemini": _gap(gem_metered_total, billed["gemini_billed_net_inr"]),
        "gemini_headline_inr": gemini_headline_inr,
        "gemini_daily": gemini_daily,
        "gemini_by_model": gemini_by_model,
        "cloud_run": _gap(cr_metered, billed["cloud_run_billed_net_inr"]),
        "platform_other_billed_inr": billed["platform_other_billed_inr"],
        "total_platform_billed_net_inr": billed["total_platform_billed_net_inr"],
        "by_service": billed["by_service"],
    }
