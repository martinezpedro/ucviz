"""Real-time lineage via the Unity Catalog lineage-tracking REST API.

``system.access.table_lineage`` (a system *table*) can lag table creation by up
to an hour, which makes it useless for "I just built this data product, show me
its lineage". The lineage-tracking REST API — the same source Catalog Explorer
uses — is near real-time, so UCViz reads from it instead.

We call the REST endpoints directly (not through the SDK's WorkspaceClient) to
control auth precisely: in a Databricks App the environment carries the service
principal's OAuth credentials, so handing the SDK a *viewer* token on top of
that trips its "more than one authorization method configured" guard. Here we
send exactly one Authorization header — the service principal's.

Both directions are supported: ``get_upstreams`` (source side, for tracing a
product back to origin) and ``get_downstreams`` (consumer side, for finding
every table built *from* a given one).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from modules.db import _cfg

TABLE_LINEAGE_PATH = "/api/2.0/lineage-tracking/table-lineage"
EXTERNAL_LINEAGE_PATH = "/api/2.0/lineage-tracking/external-lineage"

KIND_TABLE = "TABLE"
KIND_EXTERNAL = "EXTERNAL"
KIND_PATH = "PATH"

DIR_UPSTREAM = "UPSTREAM"
DIR_DOWNSTREAM = "DOWNSTREAM"


class LineageAPIError(Exception):
    """A lineage REST call failed. ``status`` is the HTTP code (0 = no response)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status

    @property
    def rate_limited(self) -> bool:
        return self.status == 429


RATE_LIMIT_WARNING = (
    "The real-time lineage API is rate-limited right now (Databricks allows "
    "about 300 calls per hour across the whole account). Showing lineage from "
    "system.access.table_lineage only, which can lag by about an hour."
)


def describe_error(exc: Exception) -> str:
    """One-line, user-facing explanation of a lineage REST failure."""
    if isinstance(exc, LineageAPIError):
        if exc.rate_limited:
            return RATE_LIMIT_WARNING
        if exc.status in (401, 403):
            return ("The app's service principal isn't allowed to call the "
                    f"real-time lineage API ({exc}). Showing system-table "
                    "lineage only.")
        return f"Real-time lineage API call failed ({exc})."
    return f"Real-time lineage API call failed ({exc})."


def _auth_headers() -> dict:
    """Authenticate as the service principal (full API scope).

    The lineage-tracking REST API is not covered by the on-behalf-of-user
    ``sql`` scope, so the viewer token cannot call it. Raises rather than
    sending an unauthenticated request.
    """
    try:
        # Config.authenticate() returns the SP's {'Authorization': 'Bearer ...'}.
        headers = dict(_cfg.authenticate() or {})
    except Exception as exc:
        raise LineageAPIError(0, f"service principal auth failed: {exc}") from exc
    if not headers:
        raise LineageAPIError(0, "service principal auth returned no token")
    return headers


def _request(method: str, path: str, query: dict | None = None,
             body: dict | None = None) -> dict:
    url = _cfg.host.rstrip("/") + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    headers.update(_auth_headers())
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {}  # unknown table / no lineage recorded
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("message", "")
        except Exception:
            pass
        raise LineageAPIError(exc.code, f"HTTP {exc.code} {detail}".strip()) from exc
    except LineageAPIError:
        raise
    except Exception as exc:
        raise LineageAPIError(0, str(exc)[:200]) from exc


def is_internal_table(full_name: str) -> bool:
    """Databricks-internal objects (``__``-prefixed), never shown in UCViz."""
    from modules.hidden import is_hidden

    return is_hidden(full_name)


def _parse_lineage_item(item: dict) -> dict | None:
    """Normalize a table-lineage entry into ``{name, kind, system}``.

    Works for both upstream and downstream entries (same schema either way).
    """
    if not isinstance(item, dict):
        return None
    if "tableInfo" in item:
        t = item["tableInfo"]
        cat, sch, name = (t.get("catalog_name"), t.get("schema_name"),
                          t.get("name"))
        if cat and sch and name:
            return {"name": f"{cat}.{sch}.{name}", "kind": KIND_TABLE,
                    "system": None}
    if "fileInfo" in item and isinstance(item["fileInfo"], dict):
        path = (item["fileInfo"].get("path")
                or item["fileInfo"].get("storage_location"))
        if path:
            return {"name": str(path), "kind": KIND_PATH, "system": None}
    return None


def _external_lineage(table_full_name: str, direction: str) -> list[dict]:
    """Registered external-system neighbors (e.g. SAP, Salesforce) for a table.

    ``direction`` is ``UPSTREAM`` (origins) or ``DOWNSTREAM`` (external sinks).
    Internal tables (``__materialization_…`` backing tables of materialized
    views, and other ``__``-prefixed names) can't carry external lineage, so
    they are skipped; the API's "not eligible" answer means "none", not error.
    """
    if is_internal_table(table_full_name):
        return []
    try:
        resp = _request(
            "GET", EXTERNAL_LINEAGE_PATH,
            query={"lineage_direction": direction,
                   "object_info.table.name": table_full_name},
        )
    except LineageAPIError as exc:
        if exc.status == 400 and "not eligible" in str(exc).lower():
            return []
        raise
    out: list[dict] = []
    for rel in resp.get("external_lineage_relationships", []) or []:
        info = rel.get("external_metadata_info") or {}
        if info.get("name"):
            out.append({"name": str(info["name"]), "kind": KIND_EXTERNAL,
                        "system": info.get("system_type")})
        elif rel.get("file_info"):
            path = rel["file_info"].get("path")
            if path:
                out.append({"name": str(path), "kind": KIND_PATH,
                            "system": None})
    return out


def table_neighbors(table_full_name: str) -> dict:
    """Upstream + downstream tables from ONE table-lineage call.

    The endpoint returns both directions in a single response, and it is
    rate-limited account-wide (~300/hour), so never call it twice per table.
    Returns ``{"upstream": [...], "downstream": [...]}``; raises
    :class:`LineageAPIError` on failure.
    """
    resp = _request(
        "GET", TABLE_LINEAGE_PATH,
        body={"table_name": table_full_name, "include_entity_lineage": True},
    )
    out = {}
    for key, label in (("upstreams", "upstream"), ("downstreams", "downstream")):
        items, seen = [], set()
        for item in resp.get(key, []) or []:
            parsed = _parse_lineage_item(item)
            if parsed and parsed["name"] not in seen:
                seen.add(parsed["name"])
                items.append(parsed)
        out[label] = items
    return out


def external_neighbors(table_full_name: str) -> dict:
    """Registered external origins/sinks (External Lineage) for a table.

    External lineage is not recorded in the lineage system tables, so this is
    the only way to see it. ``{"upstream": [...], "downstream": [...]}``.
    """
    return {"upstream": _external_lineage(table_full_name, DIR_UPSTREAM),
            "downstream": _external_lineage(table_full_name, DIR_DOWNSTREAM)}
