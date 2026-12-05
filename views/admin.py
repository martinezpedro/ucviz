"""UCViz Admin panel — catalog access, connection test, layer & tag config.

Admin-only: access is gated on the caller's group membership (config
``admin_groups``). Edits are saved by the app's service principal to the
settings file set up by the installer (a workspace file outside the deployed
source), so they survive restarts, redeploys and installer re-runs.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from modules import ui
from modules.access_check import (
    READ_METADATA_SQL,
    app_sp_id,
    check_catalog,
    grant_hint,
)
from modules.db import (
    current_user,
    load_config,
    query_identity,
    run_query,
    save_config,
    settings_status,
    viewer_in_any_group,
)
from modules.icons import icon

ui.inject_theme()


def is_admin(cfg: dict, user: dict) -> bool:
    """True if the signed-in user is in one of ``admin_groups``.

    Checked in SQL as the viewer (``is_member`` / ``is_account_group_member``)
    so it doesn't depend on the app SP being able to read SCIM group
    membership; falls back to the SCIM groups when there is no viewer token.
    Fails closed.
    """
    admin_groups = list(cfg.get("admin_groups", []))
    member = viewer_in_any_group(admin_groups)
    if member is not None:
        return member
    wanted = {g.lower() for g in admin_groups}
    return bool(wanted & {g.lower() for g in user.get("groups", [])})


def all_catalogs() -> list[str]:
    """List catalogs visible to the caller via system.information_schema."""
    try:
        df = run_query(
            "SELECT catalog_name FROM system.information_schema.catalogs "
            "WHERE catalog_name <> 'system' AND left(catalog_name, 2) <> '__' "
            "ORDER BY catalog_name"
        )
        return df["catalog_name"].astype(str).tolist() if not df.empty else []
    except Exception as exc:  # noqa: BLE001
        st.error("Could not list catalogs: "
                 f"{str(exc).splitlines()[0][:200]}. {grant_hint()}")
        return []


def persist(cfg: dict):
    """Save runtime settings; every page picks them up on its next run."""
    ok, msg = save_config(cfg)
    if ok:
        # Picker/lineage caches were built with the old settings.
        st.cache_data.clear()
        st.success(msg + " Every page uses the new settings now.")
    else:
        st.error(msg)


def render_catalog_checks(catalogs: list[str]):
    """Per-catalog: can the query identity list schemas and see grants?"""
    rows = []
    with st.spinner("Checking catalog access…"):
        for cat in catalogs:
            r = check_catalog(cat)
            rows.append(
                "<tr><td><code>" + ui.esc(cat) + "</code></td><td>"
                + ui.status_cell(r["status"]) + "</td><td>"
                + ui.esc("—" if r["schemas"] is None else str(r["schemas"]))
                + "</td><td class='uc-muted'>" + ui.esc(r["detail"])
                + "</td></tr>")
    st.markdown(
        '<table class="uc"><tr><th>Catalog</th><th>Access</th><th>Schemas '
        f'visible</th><th>Detail</th></tr>{"".join(rows)}</table>',
        unsafe_allow_html=True)


def main():
    cfg = load_config()
    user = current_user()

    st.markdown(
        f'<div class="uc-title">{icon("sliders", size=24, color="#4fc3f7")}'
        " UCViz Admin</div>"
        '<div class="uc-subtitle">Catalog access, layer mapping, tag roles, '
        "and connection testing.</div>",
        unsafe_allow_html=True,
    )

    if not is_admin(cfg, user):
        st.error("You are not a UCViz administrator. Ask an admin to add one "
                 "of your groups to `admin_groups` in the config.")
        st.caption(f"Signed in as: {user.get('user_name') or 'unknown'} · "
                   "not a member of: "
                   f"{', '.join(cfg.get('admin_groups', [])) or '(none set)'}")
        return

    status = settings_status()
    if not status["ok"]:
        st.warning(status["message"])

    tab_cat, tab_conn, tab_layers, tab_tags = st.tabs(
        ["Catalog Access", "Connection Test", "Layer Mapping",
         "Tag Definitions"]
    )

    # ---- Catalog Access ------------------------------------------------- #
    with tab_cat:
        ui.section("Catalog Access Manager", "database")
        who = ("the app's service principal" if query_identity() == "app"
               else "each signed-in user")
        st.caption(f"Choose which catalogs UCViz shows. Empty = every catalog "
                   f"{who} can see, including catalogs created later. Saved "
                   "settings apply right away — no reinstall.")
        if query_identity() == "app":
            st.markdown(
                '<div class="uc-muted" style="margin:4px 0 10px;">Recommended '
                "access for the app (read-only, covers every current and "
                "future catalog — a metastore admin runs it once):</div>",
                unsafe_allow_html=True)
            st.code(READ_METADATA_SQL.format(sp=app_sp_id()), language="sql")
        available = all_catalogs()
        current = [c for c in cfg.get("catalogs", []) if c in available] \
            if available else cfg.get("catalogs", [])
        chosen = st.multiselect(
            "Catalogs to scan", options=available or cfg.get("catalogs", []),
            default=current,
        )
        max_hops = st.slider("Default max lineage hops", 1, 10,
                             int(cfg.get("max_hops", 5)))
        max_graph_tables = st.slider(
            "Max tables before narrowing is required", 10, 200,
            int(cfg.get("max_graph_tables", 50)),
            help="A whole-schema pick larger than this must be narrowed "
                 "(layer / tag / name / group) or drilled to one table.")
        lineage_days = st.slider(
            "Lineage lookback (days)", 30, 395,
            int(cfg.get("lineage_days", 90)),
            help="How far back lineage, table reads and column lineage look. "
                 "Unity Catalog keeps lineage for 395 days by default.")
        if st.button("Save catalog settings", type="primary"):
            cfg["catalogs"] = chosen
            cfg["max_hops"] = max_hops
            cfg["max_graph_tables"] = max_graph_tables
            cfg["lineage_days"] = lineage_days
            persist(cfg)

        ui.section("Access Check", "shield")
        st.caption("Can the app list each catalog's schemas and see everyone's "
                   "grants? Checks the selected catalogs (or pick some above).")
        if st.button("Check selected catalogs"):
            targets = chosen or []
            if not targets:
                st.info("Select one or more catalogs above to check them.")
            else:
                render_catalog_checks(targets[:50])
                if len(targets) > 50:
                    st.caption(f"Checked the first 50 of {len(targets)}.")
                st.caption(grant_hint())

    # ---- Connection Test ------------------------------------------------ #
    with tab_conn:
        ui.section("Connection Test", "plug")
        st.caption("Verify the service principal can read the system tables "
                   "and each configured catalog.")
        if st.button("Run connection test", type="primary"):
            checks = []

            def check(label, query):
                try:
                    run_query(query)
                    checks.append((label, True, ""))
                except Exception as exc:
                    checks.append((label, False, str(exc)[:200]))

            check("system.access.table_lineage",
                  "SELECT 1 FROM system.access.table_lineage LIMIT 1")
            check("system.access.column_lineage",
                  "SELECT 1 FROM system.access.column_lineage LIMIT 1")
            check("system.information_schema.tables",
                  "SELECT 1 FROM system.information_schema.tables LIMIT 1")
            for view in ("catalog_privileges", "schema_privileges",
                         "table_privileges"):
                check(f"system.information_schema.{view}",
                      f"SELECT 1 FROM system.information_schema.{view} LIMIT 1")
            for cat in cfg.get("catalogs", []):
                safe = cat.replace("`", "")
                check(f"catalog: {cat}",
                      "SELECT 1 FROM system.information_schema.tables "
                      f"WHERE table_catalog = '{safe.replace(chr(39), chr(39) * 2)}' LIMIT 1")

            rows = []
            for label, ok, detail in checks:
                rows.append(
                    "<tr><td>" + ui.esc(label) + "</td><td>"
                    + ui.status_cell("granted" if ok else "missing")
                    + "</td><td class='uc-muted'>" + ui.esc(detail or "OK")
                    + "</td></tr>"
                )
            st.markdown(
                '<table class="uc"><tr><th>Check</th><th>Result</th>'
                f'<th>Detail</th></tr>{"".join(rows)}</table>',
                unsafe_allow_html=True,
            )

    # ---- Layer Mapping -------------------------------------------------- #
    with tab_layers:
        ui.section("Layer Mapping", "layers")
        st.caption("Ordered rules: the first substring that matches a table's "
                   "full name sets its layer. Top rule wins.")
        rules_df = pd.DataFrame(cfg.get("layer_rules", []) or
                                [{"match": "", "layer": "BRONZE"}])
        edited = st.data_editor(
            rules_df, num_rows="dynamic", use_container_width=True,
            column_config={
                "match": st.column_config.TextColumn("Match (substring)"),
                "layer": st.column_config.SelectboxColumn(
                    "Layer",
                    options=["EXTERNAL", "BRONZE", "SILVER", "GOLD", "CONSUMER"],
                ),
            },
            key="layer_editor",
        )
        if st.button("Save layer rules", type="primary"):
            cfg["layer_rules"] = [
                {"match": str(r["match"]), "layer": str(r["layer"])}
                for r in edited.to_dict("records")
                if str(r.get("match", "")).strip()
            ]
            persist(cfg)

    # ---- Tag Definitions ------------------------------------------------ #
    with tab_tags:
        ui.section("Tag Definitions", "tag")
        st.caption("Map tag keys to a role so pills are colored consistently. "
                   "Comma-separated substrings, matched case-insensitively.")
        roles = cfg.get("tag_roles", {})
        domain = st.text_input("Domain tag keys",
                               ", ".join(roles.get("domain", [])))
        sensitivity = st.text_input("Sensitivity tag keys",
                                    ", ".join(roles.get("sensitivity", [])))
        abac = st.text_input("ABAC tag keys", ", ".join(roles.get("abac", [])))
        high = st.text_input(
            "High-sensitivity values (render red)",
            ", ".join(cfg.get("high_sensitivity_values", [])),
        )

        def split(text):
            return [t.strip() for t in text.split(",") if t.strip()]

        if st.button("Save tag definitions", type="primary"):
            cfg["tag_roles"] = {
                "domain": split(domain),
                "sensitivity": split(sensitivity),
                "abac": split(abac),
            }
            cfg["high_sensitivity_values"] = split(high)
            persist(cfg)


# Streamlit executes page files top-to-bottom on navigation.
main()
