"""Display names for the workspace objects that read or write UC tables.

Lineage records jobs, pipelines, Genie spaces, dashboards, SQL queries and apps
by ID only. These are workspace objects, not Unity Catalog objects, so UCViz
shows them as *readers/writers* of tables (never as graph nodes) — by name.

* Jobs, pipelines — ``system.lakeflow.jobs`` / ``system.lakeflow.pipelines``
  (one SQL query each), falling back to the Jobs / Pipelines REST APIs.
* Genie spaces, dashboards, SQL queries — their REST APIs.
* Apps — the Apps list, matched by ID.
* Notebooks — no lookup by ID exists; they keep their (linked) ID.

A name the app's identity isn't allowed to see falls back to the ID.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from modules.db import run_query

_REST = {
    "Genie space": ("/api/2.0/genie/spaces/{id}", "title"),
    "Dashboard": ("/api/2.0/lakeview/dashboards/{id}", "display_name"),
    "SQL query": ("/api/2.0/sql/queries/{id}", "display_name"),
    "Job": ("/api/2.1/jobs/get?job_id={id}", "settings.name"),
    "Pipeline": ("/api/2.0/pipelines/{id}", "name"),
}


def _dig(d: dict, path: str):
    for part in path.split("."):
        if not isinstance(d, dict):
            return None
        d = d.get(part)
    return d


def _lakeflow(kind: str, ids: list[str]) -> dict:
    table, col = (("system.lakeflow.jobs", "job_id") if kind == "Job"
                  else ("system.lakeflow.pipelines", "pipeline_id"))
    params = {f"i{n}": v for n, v in enumerate(ids)}
    keys = ", ".join(f":i{n}" for n in range(len(ids)))
    df = run_query(
        f"SELECT {col} AS id, max_by(name, change_time) AS name FROM {table} "
        f"WHERE {col} IN ({keys}) GROUP BY {col}", params)
    return {str(r["id"]): r["name"] for r in df.to_dict("records")
            if r.get("name")}


_VIEWER_KINDS = ("Genie space", "Dashboard", "SQL query")


def _viewer_rest(kind: str, item_id: str, token: str):
    """GET a Genie space / dashboard / query name with the viewer's token."""
    import json
    import urllib.request

    from modules.db import _cfg

    path, field = _REST[kind]
    req = urllib.request.Request(
        _cfg.host.rstrip("/") + path.format(id=item_id),
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return _dig(json.loads(resp.read().decode("utf-8") or "{}"), field)


def resolve_names(items, viewer_token: str | None = None) -> dict:
    """``{(kind, id): name}`` for ``items`` = iterable of {kind, id} dicts.

    Names are looked up as the app's service principal; Genie spaces,
    dashboards and queries it can't see are retried with ``viewer_token`` (the
    signed-in user's token, ``genie`` / ``sql`` scopes), so each person sees
    the names of the objects they're allowed to see.
    """
    want: dict[str, set] = {}
    for it in items or []:
        if it and it.get("kind") and it.get("id"):
            want.setdefault(it["kind"], set()).add(str(it["id"]))
    names: dict[tuple, str] = {}
    for kind in ("Job", "Pipeline"):
        ids = sorted(want.get(kind, set()))
        if ids:
            try:
                for i, n in _lakeflow(kind, ids).items():
                    names[(kind, i)] = n
            except Exception:  # noqa: BLE001 — fall back to REST below
                pass
    try:
        from databricks.sdk import WorkspaceClient

        w = WorkspaceClient()
    except Exception:  # noqa: BLE001
        return names

    def rest(kind, i):
        path, field = _REST[kind]
        return kind, i, _dig(w.api_client.do("GET", path.format(id=i)), field)

    jobs = [(k, i) for k, ids in want.items() if k in _REST
            for i in ids if (k, i) not in names]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for fut in [pool.submit(rest, k, i) for k, i in jobs[:40]]:
            try:
                k, i, n = fut.result()
                if n:
                    names[(k, i)] = str(n)
            except Exception:  # noqa: BLE001 — not visible to this identity
                pass
    if viewer_token:
        missing = [(k, i) for k, ids in want.items() if k in _VIEWER_KINDS
                   for i in ids if (k, i) not in names][:40]
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = {pool.submit(_viewer_rest, k, i, viewer_token): (k, i)
                    for k, i in missing}
            for fut, (k, i) in futs.items():
                try:
                    n = fut.result()
                    if n:
                        names[(k, i)] = str(n)
                except Exception:  # noqa: BLE001 — not visible to the viewer
                    pass
    if want.get("App"):
        try:
            for app in w.apps.list():
                aid = str(getattr(app, "id", "") or "")
                if aid in want["App"]:
                    names[("App", aid)] = app.name
        except Exception:  # noqa: BLE001
            pass
    return names
