"""Extra Table Health signals from Databricks system tables and APIs.

Each source is optional: if the app can't read it, the signal is skipped and a
note says which grant would turn it on — a missing source never produces a
false finding.

* Data quality — ``system.data_quality_monitoring.table_results`` (anomaly
  detection: freshness + completeness). Account admins only by default.
* Reads — last time anything read the table, from
  ``system.access.table_lineage`` (the table as a lineage *source*).
* Size — ``system.storage.table_metrics_history`` (latest snapshot).
* Certification — the ``system.certification_status`` governed tag
  (certified / deprecated), already in the tags summary.
* Access requests — request-for-access destinations
  (``/api/3.0/rfa/destinations``), capped per page view.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from modules.db import run_query

CERT_TAG = "system.certification_status"
RFA_PATH = "/api/3.0/rfa/destinations/TABLE/{name}"
RFA_MAX_TABLES = 30


def _split(tables):
    out = []
    for t in tables:
        parts = str(t).split(".")
        if len(parts) == 3:
            out.append(parts)
    return out


def _params(tables) -> tuple[str, dict]:
    keys, params = [], {}
    for i, t in enumerate(tables):
        params[f"t{i}"] = t
        keys.append(f":t{i}")
    return ", ".join(keys), params


def _err(exc) -> str:
    return (str(exc).strip().splitlines() or [""])[0][:160]


def data_quality(tables) -> tuple[dict, str | None]:
    """``{full_name: {status, freshness, completeness, at}}`` (last 7 days)."""
    if not tables:
        return {}, None
    keys, params = _params(tables)
    try:
        df = run_query(
            "SELECT concat_ws('.', catalog_name, schema_name, table_name) AS t, "
            "max_by(status, event_time) AS status, "
            "max_by(freshness.status, event_time) AS freshness, "
            "max_by(completeness.status, event_time) AS completeness, "
            "max(event_time) AS at "
            "FROM system.data_quality_monitoring.table_results "
            "WHERE event_time >= current_date() - INTERVAL 7 DAYS "
            f"AND concat_ws('.', catalog_name, schema_name, table_name) IN ({keys}) "
            "GROUP BY 1", params)
    except Exception as exc:  # noqa: BLE001
        return {}, ("Data quality results not readable by the app "
                    f"({_err(exc)}). An account admin can grant SELECT on "
                    "system.data_quality_monitoring.table_results.")
    return {r["t"]: r for r in df.to_dict("records")}, None


def last_reads(tables, days: int) -> tuple[dict, str | None]:
    """``{full_name: last_read_date}`` for tables read in the last ``days``."""
    if not tables:
        return {}, None
    keys, params = _params(tables)
    try:
        df = run_query(
            "SELECT source_table_full_name AS t, max(event_date) AS last_read "
            "FROM system.access.table_lineage "
            f"WHERE source_table_full_name IN ({keys}) "
            f"AND event_date >= current_date() - INTERVAL {int(days)} DAYS "
            "GROUP BY 1", params)
    except Exception as exc:  # noqa: BLE001
        return {}, f"Table reads not readable ({_err(exc)})."
    return {r["t"]: r["last_read"] for r in df.to_dict("records")}, None


def sizes(tables) -> tuple[dict, str | None]:
    """``{full_name: {bytes, created}}`` from the latest storage snapshot."""
    if not tables:
        return {}, None
    keys, params = _params(tables)
    try:
        df = run_query(
            "SELECT concat_ws('.', catalog_name, schema_name, table_name) AS t, "
            "max_by(active_bytes, snapshot_date) AS bytes, "
            "max(table_creation_time) AS created "
            "FROM system.storage.table_metrics_history "
            "WHERE snapshot_date >= current_date() - INTERVAL 7 DAYS "
            f"AND concat_ws('.', catalog_name, schema_name, table_name) IN ({keys}) "
            "GROUP BY 1", params)
    except Exception as exc:  # noqa: BLE001
        return {}, ("Table sizes not readable by the app "
                    f"({_err(exc)}). An account admin can grant SELECT on "
                    "system.storage.table_metrics_history.")
    return {r["t"]: r for r in df.to_dict("records")}, None


def access_request_destinations(tables) -> tuple[dict, str | None]:
    """``{full_name: n_destinations}`` (first ``RFA_MAX_TABLES`` tables)."""
    try:
        from databricks.sdk import WorkspaceClient

        w = WorkspaceClient()
    except Exception as exc:  # noqa: BLE001
        return {}, f"Access-request settings not readable ({_err(exc)})."

    def one(t):
        resp = w.api_client.do("GET", RFA_PATH.format(name=t))
        n = len(resp.get("destinations") or [])
        # Hidden destinations exist but aren't visible to this identity — not
        # a gap, so report "unknown" rather than 0.
        if n == 0 and resp.get("are_any_destinations_hidden"):
            return t, None
        return t, n

    out, error = {}, None
    with ThreadPoolExecutor(max_workers=8) as pool:
        for fut in [pool.submit(one, t) for t in list(tables)[:RFA_MAX_TABLES]]:
            try:
                t, n = fut.result()
                out[t] = n
            except Exception as exc:  # noqa: BLE001
                error = error or f"Access-request settings not readable ({_err(exc)})."
    return out, error


def collect(tables, tags_summary: dict, graph=None, days: int = 90) -> dict:
    """All signals for ``tables``: ``{"by_table": {...}, "notes": [...]}``."""
    tables = [".".join(p) for p in _split(tables)]
    notes: list[str] = []
    dq, e1 = data_quality(tables)
    reads, e2 = last_reads(tables, days)
    size, e3 = sizes(tables)
    rfa, e4 = access_request_destinations(tables)
    for e in (e1, e2, e3, e4):
        if e:
            notes.append(e)
    by_table = {}
    for t in tables:
        info = tags_summary.get(t) or {}
        cert = next((str(x.get("value")).lower() for x in info.get("tags") or []
                     if str(x.get("name")).lower() == CERT_TAG), None)
        downstream = (len(list(graph.successors(t)))
                      if graph is not None and t in graph else 0)
        by_table[t] = {
            "dq": dq.get(t), "last_read": reads.get(t),
            "reads_known": e2 is None,
            "bytes": (size.get(t) or {}).get("bytes"),
            "created": (size.get(t) or {}).get("created"),
            "certification": cert, "downstream": downstream,
            "rfa_destinations": rfa.get(t),
        }
    return {"by_table": by_table, "notes": notes, "days": days}
