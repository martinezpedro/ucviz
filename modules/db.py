"""Shared Databricks SQL connection + app-config loader.

By default (``query_identity: app`` in ``config/app_config.yaml``) every SQL
query runs as the **app service principal**: viewers need no grants of their
own on ``system.access`` / ``information_schema``, and access to what UCViz
shows is controlled by who holds ``CAN_USE`` on the app (every app user sees
what the SP can see — see README, "v2 — per-group catalog scoping").

``query_identity: viewer`` switches to **on-behalf-of-user** auth instead:
Databricks Apps forward the viewer's OAuth token in the
``X-Forwarded-Access-Token`` header, so queries run as the person viewing the
app and reflect exactly the objects they can see. With no forwarded token
(e.g. local dev) the SP identity is used either way.

The SQL warehouse is chosen via the ``DATABRICKS_WAREHOUSE_ID`` environment
variable declared in ``app.yaml``.
"""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from functools import lru_cache

import pandas as pd
import yaml
from databricks import sql
from databricks.sql import exc as sql_exc
from databricks.sdk.core import Config

CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "config", "app_config.yaml"
)

_cfg = Config()


# --------------------------------------------------------------------------- #
# Viewer identity (on-behalf-of-user)
# --------------------------------------------------------------------------- #
def _headers() -> dict:
    """Return the current request headers, or {} when unavailable."""
    try:
        import streamlit as st

        return dict(st.context.headers or {})
    except Exception:
        return {}


def user_access_token() -> str | None:
    """The viewer's forwarded OAuth token, if the app runs with user auth."""
    h = _headers()
    return h.get("X-Forwarded-Access-Token") or h.get(
        "x-forwarded-access-token"
    )


def viewer_email() -> str:
    """Best-effort viewer identity for display and per-user cache keys."""
    h = _headers()
    for key in ("X-Forwarded-Email", "x-forwarded-email",
                "X-Forwarded-Preferred-Username",
                "x-forwarded-preferred-username", "X-Forwarded-User"):
        if h.get(key):
            return h[key]
    # Fall back to the service-principal identity in non-app contexts.
    try:
        return _cfg.username or "service-principal"
    except Exception:
        return "service-principal"


# --------------------------------------------------------------------------- #
# Connection
# --------------------------------------------------------------------------- #
# Read timeout (seconds) for every request the SQL connector sends. Without it a
# connection that the network silently dropped blocks a read forever (seen as a
# page that never finishes); with it the read fails, run_query drops the cached
# connection and retries once on a new one. Warehouse start-up retries are
# separate and unaffected.
SQL_SOCKET_TIMEOUT = 120


def _connect(token: str | None):
    """Open a Databricks SQL connection (viewer token, or the app SP)."""
    warehouse_id = os.environ.get("DATABRICKS_WAREHOUSE_ID")
    if not warehouse_id:
        raise RuntimeError(
            "DATABRICKS_WAREHOUSE_ID is not set — bind a SQL warehouse "
            "resource in app.yaml (see README)."
        )
    hostname = _cfg.host.replace("https://", "")
    http_path = f"/sql/1.0/warehouses/{warehouse_id}"
    if token:
        return sql.connect(
            server_hostname=hostname, http_path=http_path, access_token=token,
            _socket_timeout=SQL_SOCKET_TIMEOUT,
        )
    return sql.connect(
        server_hostname=hostname,
        http_path=http_path,
        credentials_provider=lambda: _cfg.authenticate,
        _socket_timeout=SQL_SOCKET_TIMEOUT,
    )


def _query_token() -> str | None:
    return None if query_identity() == "app" else user_access_token()


@contextmanager
def get_connection():
    """Yield a fresh Databricks SQL connection, closing it on exit.

    Authenticates as the app service principal, unless ``query_identity`` is
    ``viewer`` and a forwarded viewer token is present (on-behalf-of-user).
    """
    conn = _connect(_query_token())
    try:
        yield conn
    finally:
        conn.close()


# One open connection per thread and identity. Streamlit runs each browser
# session's script on its own thread, so connections are never shared across
# sessions, and a page that issues ~30 metadata queries pays the connection
# handshake once instead of ~30 times.
_local = threading.local()


def _cached_connection(token: str | None):
    conns = getattr(_local, "conns", None)
    if conns is None:
        conns = _local.conns = {}
    key = token or "__app_sp__"
    if key not in conns:
        conns[key] = _connect(token)
    return key, conns


def _drop_connection(key, conns) -> None:
    conn = conns.pop(key, None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def run_query(query: str, params=None) -> pd.DataFrame:
    """Run ``query`` and return a pandas DataFrame (empty on no rows).

    ``params`` is a dict for native named parameters (``:name`` markers).
    Reuses this thread's connection; if it has gone stale the query is
    retried once on a new one. SQL errors (``ServerOperationError``, e.g.
    permission denied) are raised as-is, without a retry.
    """
    token = _query_token()
    for attempt in (0, 1):
        key, conns = _cached_connection(token)
        try:
            with conns[key].cursor() as cur:
                cur.execute(query, params or {})
                try:
                    return cur.fetchall_arrow().to_pandas()
                except Exception:
                    rows = cur.fetchall()
                    cols = [d[0] for d in (cur.description or [])]
                    return pd.DataFrame([tuple(r) for r in rows],
                                        columns=cols)
        except sql_exc.ServerOperationError:
            raise
        except Exception:
            _drop_connection(key, conns)
            if attempt:
                raise
    raise RuntimeError("unreachable")


def viewer_in_any_group(groups: list[str]) -> bool | None:
    """Whether the *signed-in user* belongs to any of ``groups``.

    Runs ``is_member`` (workspace groups, e.g. ``admins``) and
    ``is_account_group_member`` (account groups) in SQL with the viewer's own
    forwarded token, whatever ``query_identity`` is — so it needs no SCIM
    rights for the app SP. Returns None when there is no forwarded token
    (outside a Databricks App) or the check fails.
    """
    token = user_access_token()
    names = [g for g in groups if g]
    if not token or not names:
        return None
    params = {f"g{i}": g for i, g in enumerate(names)}
    checks = " OR ".join(
        f"is_member(:g{i}) OR is_account_group_member(:g{i})"
        for i in range(len(names)))
    try:
        conn = _connect(token)
        try:
            with conn.cursor() as cur:
                cur.execute(f"SELECT ({checks}) AS m", params)
                row = cur.fetchone()
        finally:
            conn.close()
        return bool(row[0]) if row else False
    except Exception:
        return None


def viewer_member_groups(groups: list[str]) -> list[str] | None:
    """Which of ``groups`` the *signed-in user* belongs to, nested included.

    ``is_account_group_member`` resolves membership through nested groups, but
    only for the caller, so this runs with the viewer's forwarded token.
    Returns None without a forwarded token (or on failure).
    """
    token = user_access_token()
    names = [g for g in dict.fromkeys(groups) if g]
    if not token or not names:
        return None
    found: list[str] = []
    try:
        conn = _connect(token)
        try:
            for start in range(0, len(names), 200):
                chunk = names[start:start + 200]
                params = {f"g{i}": g for i, g in enumerate(chunk)}
                cols = ", ".join(
                    f"(is_member(:g{i}) OR is_account_group_member(:g{i})) "
                    f"AS m{i}" for i in range(len(chunk)))
                with conn.cursor() as cur:
                    cur.execute(f"SELECT {cols}", params)
                    row = cur.fetchone()
                found += [g for i, g in enumerate(chunk) if row and row[i]]
        finally:
            conn.close()
    except Exception:
        return None
    return found


def _forwarded_email() -> str | None:
    """The signed-in viewer's email from the Apps proxy headers, if any."""
    h = _headers()
    for key in ("X-Forwarded-Email", "x-forwarded-email"):
        if h.get(key):
            return h[key]
    return None


def current_user() -> dict:
    """Return the *viewer's* identity (username + direct group memberships).

    Groups are looked up in SCIM for the forwarded viewer email (the app SP
    does the lookup), so this works with either ``query_identity``. Outside a
    Databricks App (no forwarded email) it reflects the SP itself. Groups may
    be empty if SCIM can't be read — callers must treat that as "not admin".
    """
    from modules.principals import user_groups

    email = _forwarded_email()
    if email:
        return {"user_name": email, "display_name": email,
                "groups": user_groups(email)}
    display = viewer_email()
    groups: list[str] = []
    try:
        from databricks.sdk import WorkspaceClient

        me = WorkspaceClient().current_user.me()
        display = me.display_name or me.user_name or display
        groups = [g.display for g in (me.groups or []) if g.display]
        return {"user_name": me.user_name or display, "display_name": display,
                "groups": groups}
    except Exception:
        return {"user_name": display, "display_name": display, "groups": []}


# --------------------------------------------------------------------------- #
# App config
#
# Two layers:
#   * ``config/app_config.yaml`` — deploy-time defaults, written by the
#     installer into the deployed source (query identity, admin groups, where
#     the settings file lives). Read-only at runtime.
#   * the **settings file** (``settings_path``, a workspace file outside the
#     deployed source, e.g. /Workspace/Users/<app-sp-id>/ucviz/settings/settings.yaml) —
#     everything an admin changes in the Admin page. The app service principal
#     reads and writes it, so edits survive restarts, redeploys and installer
#     re-runs (the installer never overwrites it).
# --------------------------------------------------------------------------- #
_DEFAULT_CONFIG = {
    "catalogs": [],
    "query_identity": "app",
    "max_hops": 5,
    "max_graph_tables": 50,
    "lineage_days": 90,
    "layer_rules": [],
    "tag_roles": {"domain": [], "sensitivity": [], "abac": []},
    "high_sensitivity_values": [],
    "admin_groups": ["account admins"],
    "settings_path": "",
}

# Keys the Admin page may change at runtime (stored in the settings file).
RUNTIME_KEYS = ("catalogs", "max_hops", "max_graph_tables", "lineage_days",
                "layer_rules", "tag_roles", "high_sensitivity_values")

_SETTINGS_TTL = 30  # seconds; a save invalidates immediately
_settings_cache: dict = {"at": 0.0, "path": None, "data": None, "error": None}
_settings_lock = threading.Lock()


def _load_base(path: str = CONFIG_PATH) -> dict:
    try:
        with open(path, "r") as f:
            return yaml.safe_load(f) or {}
    except FileNotFoundError:
        return {}


def _read_settings(settings_path: str) -> tuple[dict, str | None]:
    """Read the runtime settings file as the app SP. ``({}, error)`` on failure.

    A missing file is not an error (nothing saved yet).
    """
    import time

    with _settings_lock:
        c = _settings_cache
        if (c["path"] == settings_path and c["data"] is not None
                and time.time() - c["at"] < _SETTINGS_TTL):
            return c["data"], c["error"]
    data, error = {}, None
    try:
        from databricks.sdk import WorkspaceClient
        from databricks.sdk.errors import NotFound

        try:
            raw = WorkspaceClient().workspace.download(settings_path).read()
            data = yaml.safe_load(raw) or {}
        except NotFound:
            data = {}
    except Exception as exc:  # noqa: BLE001 — surfaced to the Admin page
        error = (f"Could not read the settings file {settings_path}: "
                 f"{str(exc).splitlines()[0][:200]}")
    data = {k: v for k, v in (data or {}).items()
            if k in RUNTIME_KEYS and v is not None}
    with _settings_lock:
        _settings_cache.update(at=time.time(), path=settings_path,
                               data=data, error=error)
    return data, error


def settings_status() -> dict:
    """Where runtime settings live and whether they can be read."""
    base = _load_base()
    path = str(base.get("settings_path") or "")
    if not path:
        return {"path": "", "ok": False,
                "message": "No settings file is configured (installed with an "
                           "older installer). Re-run the installer notebook "
                           "to enable saving settings from this page."}
    _, error = _read_settings(path)
    return {"path": path, "ok": error is None, "message": error or ""}


def load_config(path: str = CONFIG_PATH) -> dict:
    """Deploy-time defaults overlaid with the admin-saved runtime settings."""
    cfg = dict(_DEFAULT_CONFIG)
    cfg.update({k: v for k, v in _load_base(path).items() if v is not None})
    if cfg.get("settings_path"):
        saved, _ = _read_settings(str(cfg["settings_path"]))
        cfg.update(saved)
    # Ensure tag_roles always has the three expected buckets.
    roles = dict(_DEFAULT_CONFIG["tag_roles"])
    roles.update(cfg.get("tag_roles") or {})
    cfg["tag_roles"] = roles
    return cfg


def _write_workspace_file(w, path: str, data: bytes) -> None:
    """Create or overwrite a workspace *file* (not a notebook).

    Uses the REST import endpoint with ``format=AUTO`` directly, so it works on
    any databricks-sdk version (``ImportFormat.RAW`` is missing on older ones).
    AUTO keeps a ``.yaml`` path as a plain file.
    """
    import base64

    w.api_client.do("POST", "/api/2.0/workspace/import", body={
        "path": path, "format": "AUTO", "overwrite": True,
        "content": base64.b64encode(data).decode()})


def save_config(cfg: dict) -> tuple[bool, str]:
    """Persist the runtime keys of ``cfg`` to the settings file (as the SP).

    Returns ``(ok, message)``. Only :data:`RUNTIME_KEYS` are written; deploy
    settings (query identity, admin groups) stay with the installer.
    """
    import time

    path = str(_load_base().get("settings_path") or "")
    if not path:
        return False, settings_status()["message"]
    payload = {k: cfg.get(k) for k in RUNTIME_KEYS}
    body = ("# UCViz runtime settings — written by the app's Admin page.\n"
            "# Safe to edit by hand; the installer never overwrites this file.\n"
            + yaml.safe_dump(payload, sort_keys=False,
                             default_flow_style=False))
    try:
        from databricks.sdk import WorkspaceClient

        w = WorkspaceClient()
        w.workspace.mkdirs(path.rsplit("/", 1)[0])
        _write_workspace_file(w, path, body.encode())
    except Exception as exc:  # noqa: BLE001
        return False, (f"Could not save to {path}: "
                       f"{str(exc).splitlines()[0][:200]}. The app's service "
                       "principal needs Can Manage on that folder — re-run the "
                       "installer to grant it.")
    with _settings_lock:
        _settings_cache.update(at=time.time(), path=path, data=payload,
                               error=None)
    return True, f"Saved to {path}."


@lru_cache(maxsize=1)
def query_identity() -> str:
    """``app`` (service principal, default) or ``viewer`` (on-behalf-of-user).

    Read once per process — it's a deploy-time choice, not a per-session one.
    """
    value = str(_load_base().get("query_identity") or "app").lower()
    return "app" if value in ("app", "sp", "service_principal") else "viewer"
