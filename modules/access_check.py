"""What the query identity can see, and why not when it can't.

UCViz must never show an empty list when the real answer is "the app is
missing a grant" or "this catalog isn't available in this workspace". These
helpers turn a failed or empty metadata read into a message that names the fix.

Recommended access for the app service principal (one grant, read-only,
covers every current and future catalog):

    GRANT READ METADATA ON METASTORE TO `<app-sp-application-id>`;
"""

from __future__ import annotations

import os

from modules.db import query_identity, run_query

READ_METADATA_SQL = "GRANT READ METADATA ON METASTORE TO `{sp}`;"


def app_sp_id() -> str:
    """The app service principal's application ID (set by Databricks Apps)."""
    return os.environ.get("DATABRICKS_CLIENT_ID") or "<app-service-principal-id>"


def grant_hint() -> str:
    """The SQL to fix missing metadata access for whoever runs the queries."""
    if query_identity() == "app":
        return ("A metastore admin can fix this with "
                f"`` {READ_METADATA_SQL.format(sp=app_sp_id())} ``")
    return ("Queries run as you (on-behalf-of-user), so you need access to "
            "this catalog yourself (BROWSE, or USE CATALOG + USE SCHEMA).")


def _first_line(exc: Exception) -> str:
    return (str(exc).strip().splitlines() or [""])[0][:220]


def catalog_binding(catalog: str) -> dict:
    """Workspace-binding state of ``catalog``.

    ``{"isolation": "OPEN"|"ISOLATED"|None, "bound": True|False|None}``.
    ``bound`` is None when it can't be determined (bindings need the catalog
    owner or a metastore admin to read).
    """
    out = {"isolation": None, "bound": None}
    try:
        from databricks.sdk import WorkspaceClient

        w = WorkspaceClient()
        info = w.catalogs.get(catalog)
        mode = getattr(info, "isolation_mode", None)
        mode = getattr(mode, "value", mode)
        out["isolation"] = str(mode) if mode else None
        if out["isolation"] != "ISOLATED":
            out["bound"] = True
            return out
        ws_id = os.environ.get("DATABRICKS_WORKSPACE_ID")
        if not ws_id:
            ws_id = str(w.get_workspace_id())
        resp = w.workspace_bindings.get_bindings(
            securable_type="catalog", securable_name=catalog)
        # Older SDKs return a response with ``.bindings``; newer ones return
        # an iterator of WorkspaceBinding (paginated).
        items = getattr(resp, "bindings", None)
        if items is None:
            items = list(resp)
        ids = {str(getattr(b, "workspace_id", "")) for b in items or []}
        out["bound"] = str(ws_id) in ids
    except Exception:
        pass
    return out


def explain_catalog(catalog: str, exc: Exception | None = None) -> str:
    """Why ``catalog``'s schemas or tables can't be listed, and the fix."""
    b = catalog_binding(catalog)
    if b["isolation"] == "ISOLATED" and b["bound"] is False:
        return (f"Catalog `{catalog}` is not available in this workspace (it is "
                "bound to other workspaces only). A catalog owner or metastore "
                "admin can add this workspace under Catalog → Workspaces.")
    detail = f" ({_first_line(exc)})" if exc is not None else ""
    who = ("the app's service principal" if query_identity() == "app"
           else "you")
    return (f"No schemas of `{catalog}` are visible to {who}{detail}. "
            + grant_hint())


def _visibility_fix(catalog: str) -> str:
    """How to let the query identity see everyone's grants on ``catalog``."""
    if query_identity() == "app":
        sp = app_sp_id()
        return (f"Fix: GRANT READ METADATA ON METASTORE TO `{sp}` "
                f"(or ON CATALOG `{catalog}`).")
    return ("Queries run as you, so you only see grants you're allowed to "
            "see on this catalog.")


def check_catalog(catalog: str) -> dict:
    """Admin diagnostics for one catalog.

    Returns ``{"catalog", "schemas", "read", "grants_info_schema",
    "grants_show", "binding", "status", "detail"}``. ``grants_*`` compare how
    many grantees ``information_schema`` returns versus ``SHOW GRANTS`` — a gap
    means the identity can't see everyone's grants through information_schema.
    """
    safe = catalog.replace("`", "")
    out = {"catalog": catalog, "schemas": None, "read": False,
           "grants_info_schema": None, "grants_show": None,
           "binding": catalog_binding(catalog), "status": "missing",
           "detail": ""}
    try:
        df = run_query(
            "SELECT count(*) AS n FROM system.information_schema.schemata "
            "WHERE catalog_name = :c", {"c": catalog})
        out["schemas"] = int(df["n"].iloc[0]) if not df.empty else 0
    except Exception as exc:
        out["detail"] = _first_line(exc)
    try:
        run_query("SELECT 1 FROM system.information_schema.tables "
                  "WHERE table_catalog = :c LIMIT 1", {"c": catalog})
        out["read"] = True
    except Exception as exc:
        out["detail"] = out["detail"] or _first_line(exc)
    try:
        df = run_query(
            "SELECT count(DISTINCT grantee) AS n "
            "FROM system.information_schema.catalog_privileges "
            "WHERE catalog_name = :c", {"c": catalog})
        out["grants_info_schema"] = int(df["n"].iloc[0]) if not df.empty else 0
    except Exception:
        pass
    try:
        df = run_query(f"SHOW GRANTS ON CATALOG `{safe}`")
        col = next((c for c in df.columns if c.lower() == "principal"),
                   df.columns[0] if len(df.columns) else None)
        out["grants_show"] = int(df[col].nunique()) if col is not None else 0
    except Exception:
        pass

    b = out["binding"]
    if out["read"] and out["schemas"]:
        b["bound"] = True  # readable from here, so it is bound to this workspace
    if b["isolation"] == "ISOLATED" and b["bound"] is False:
        out["status"] = "missing"
        out["detail"] = "Not available in this workspace (catalog binding)."
    elif not out["read"] or not out["schemas"]:
        out["status"] = "missing"
        out["detail"] = out["detail"] or "No schemas visible."
    elif (out["grants_show"] is not None
          and out["grants_info_schema"] is not None
          and out["grants_show"] > out["grants_info_schema"]):
        out["status"] = "partial"
        out["detail"] = (f"The app sees {out['grants_info_schema']} of "
                         f"{out['grants_show']} principals with access here, "
                         "so Access and Principal Access will be incomplete. "
                         + _visibility_fix(catalog))
    elif out["grants_show"] is None:
        out["status"] = "partial"
        out["detail"] = ("The app can list this catalog's schemas but can't see "
                         "who has access to it, so Access and Principal Access "
                         "will be incomplete here. " + _visibility_fix(catalog))
    else:
        out["status"] = "granted"
        out["detail"] = "Schemas, tables and grants are readable."
    return out
