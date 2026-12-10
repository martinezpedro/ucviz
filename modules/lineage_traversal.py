"""Backwards BFS lineage traversal over ``system.access.table_lineage``.

Starting from a target table, walk upstream (target -> source) one hop at a
time, tracking visited nodes to avoid cycles, and build a NetworkX DiGraph
whose edges point in the direction of data flow (source -> target).

The walk is **not** scoped to a catalog: ``table_lineage`` is metastore-wide,
so a Gold table in a ``*_gold`` catalog traces back through ``*_silver`` and
``*_bronze`` catalogs (customers that split medallion layers by catalog).

Layer classification is fully config-driven (admin-managed rules) so nothing is
hardcoded to a particular customer's catalog names.
"""

from __future__ import annotations

import networkx as nx

from modules.db import run_query
from modules.hidden import collapse_hidden, is_hidden, visible_sql

LAYER_EXTERNAL = "EXTERNAL"
LAYER_BRONZE = "BRONZE"
LAYER_SILVER = "SILVER"
LAYER_GOLD = "GOLD"
LAYER_CONSUMER = "CONSUMER"
LAYER_UNKNOWN = "UNKNOWN"

LAYER_LEVEL = {
    LAYER_EXTERNAL: 0,
    LAYER_BRONZE: 1,
    LAYER_SILVER: 2,
    LAYER_GOLD: 3,
    LAYER_CONSUMER: 4,
    LAYER_UNKNOWN: 2,
}


def classify_layer(full_name: str, layer_rules: list[dict] | None = None) -> str:
    """Classify a table name into a layer using admin-configured rules.

    ``layer_rules`` is an ordered list of ``{"match": substr, "layer": LAYER}``;
    the first case-insensitive substring hit wins. Falls back to UNKNOWN.
    """
    name = (full_name or "").lower()
    for rule in layer_rules or []:
        match = str(rule.get("match", "")).lower()
        if match and match in name:
            layer = str(rule.get("layer", LAYER_UNKNOWN)).upper()
            return layer if layer in LAYER_LEVEL else LAYER_UNKNOWN
    return LAYER_UNKNOWN


# --------------------------------------------------------------------------- #
# Cascading table picker
#
# A metastore can hold hundreds of thousands of tables (this was verified live:
# 3.6k catalogs / 500k tables), which is far too many for a single dropdown, so
# the picker resolves catalog -> schema -> table and scopes each query.
# --------------------------------------------------------------------------- #
def list_catalogs(allowed: list[str] | None = None) -> list[str]:
    """List catalogs, optionally restricted to the admin-configured set.

    Raises on a read failure so the caller can say what's wrong instead of
    showing an empty picker.
    """
    df = run_query(
        "SELECT catalog_name FROM system.information_schema.catalogs "
        "WHERE catalog_name <> 'system' AND " + visible_sql("catalog_name")
        + " ORDER BY catalog_name"
    )
    cats = df["catalog_name"].astype(str).tolist() if not df.empty else []
    if allowed:
        allowed_set = set(allowed)
        cats = [c for c in cats if c in allowed_set]
    return cats


# The picker reads ``system.information_schema`` filtered by catalog rather
# than ``<catalog>.information_schema``: the system views honor BROWSE and
# READ METADATA, while a catalog's own information_schema needs USE CATALOG —
# a catalog added in Admin after install would otherwise list no schemas.
# Every function raises on failure (callers explain it; see access_check).
def list_schemas(catalog: str) -> list[str]:
    """List schemas within a catalog (excluding information_schema)."""
    if not catalog:
        return []
    df = run_query(
        "SELECT schema_name FROM system.information_schema.schemata "
        "WHERE catalog_name = :c AND schema_name <> 'information_schema' "
        "AND " + visible_sql("schema_name") + " ORDER BY schema_name",
        {"c": catalog})
    return df["schema_name"].astype(str).tolist() if not df.empty else []


def list_schemas_with_tables(catalog: str) -> list[str]:
    """Schemas of a catalog that hold at least one table or view.

    Used to pre-select a useful schema: a new catalog also gets an empty
    ``default`` schema, which sorts first.
    """
    if not catalog:
        return []
    df = run_query(
        "SELECT DISTINCT table_schema FROM system.information_schema.tables "
        "WHERE table_catalog = :c AND table_schema <> 'information_schema' "
        "AND " + visible_sql("table_schema", "table_name")
        + " ORDER BY table_schema", {"c": catalog})
    return df["table_schema"].astype(str).tolist() if not df.empty else []


def list_tables_in_catalog(catalog: str, limit: int = 5000) -> list[str]:
    """List fully-qualified tables across every schema of one catalog."""
    if not catalog:
        return []
    df = run_query(
        "SELECT table_schema, table_name FROM system.information_schema.tables "
        "WHERE table_catalog = :c AND table_schema <> 'information_schema' "
        "AND " + visible_sql("table_schema", "table_name")
        + f" ORDER BY table_schema, table_name LIMIT {int(limit)}",
        {"c": catalog})
    if df.empty:
        return []
    return [f"{catalog}.{s}.{t}" for s, t in
            zip(df["table_schema"].astype(str), df["table_name"].astype(str))]


def search_tables(term: str, catalogs: list[str] | None = None,
                  limit: int = 200) -> list[str]:
    """Find tables in *any* catalog whose name contains ``term``.

    Powers the "All catalogs" picker. Optionally restricted to the
    admin-configured catalogs.
    """
    term = (term or "").strip()
    if not term:
        return []
    params = {"term": f"%{term.lower()}%"}
    cat_clause = ""
    if catalogs:
        keys = []
        for i, c in enumerate(catalogs):
            params[f"c{i}"] = c
            keys.append(f":c{i}")
        cat_clause = f" AND table_catalog IN ({', '.join(keys)})"
    df = run_query(
        "SELECT table_catalog, table_schema, table_name "
        "FROM system.information_schema.tables "
        "WHERE table_schema <> 'information_schema' "
        "AND table_catalog <> 'system' "
        "AND " + visible_sql("table_catalog", "table_schema", "table_name") +
        " AND lower(table_name) LIKE :term" + cat_clause +
        f" ORDER BY table_catalog, table_schema, table_name LIMIT {int(limit)}",
        params,
    )
    if df.empty:
        return []
    return [f"{c}.{s}.{t}" for c, s, t in zip(
        df["table_catalog"].astype(str), df["table_schema"].astype(str),
        df["table_name"].astype(str))]


def list_tables_in_schema(catalog: str, schema: str) -> list[str]:
    """List fully-qualified tables within one catalog.schema."""
    if not (catalog and schema):
        return []
    df = run_query(
        "SELECT table_name FROM system.information_schema.tables "
        "WHERE table_catalog = :c AND table_schema = :s AND "
        + visible_sql("table_name") + " ORDER BY table_name",
        {"c": catalog, "s": schema})
    if df.empty:
        return []
    return [f"{catalog}.{schema}.{t}" for t in df["table_name"].astype(str)]


# A lineage row is a *write* by its entity only when the target is a real table
# and the access was direct. Rows whose target is a VIEW come from querying the
# view (view expansion): a Genie agent, app or dashboard reading through it,
# not writing it.
_WRITE_COND = ("coalesce(direct_access, true) AND coalesce(target_type, 'TABLE') "
               "NOT IN ('VIEW', 'METRIC_VIEW')")


# entity_metadata fields that newer workspaces have but the docs don't list
# everywhere (app_id) or that arrived late (genie_space_id). Probed once; a
# missing field becomes NULL instead of failing every lineage query.
_OPTIONAL_META = ("genie_space_id", "app_id")
_meta_ok: dict[str, bool] = {}


def _m(field: str) -> str:
    """SQL for ``entity_metadata.<field>``, or NULL when the field doesn't exist."""
    if field not in _meta_ok:
        try:
            run_query(f"SELECT entity_metadata.{field} FROM system.access.table_lineage LIMIT 0")
            _meta_ok[field] = True
        except Exception as exc:
            # Only a missing field disables it; other errors (auth, warehouse)
            # surface from the real query as before.
            _meta_ok[field] = not any(k in str(exc).upper() for k in
                                      ("FIELD_NOT_FOUND", "UNRESOLVED_FIELD",
                                       "NO SUCH STRUCT FIELD", "CANNOT RESOLVE"))
    return f"entity_metadata.{field}" if _meta_ok[field] else "CAST(NULL AS STRING)"


def _fetch_upstream(frontier: set[str], days: int = 90):
    """Return distinct source->target edges whose target is in ``frontier``.

    One query per BFS hop against ``system.access.table_lineage``. This is read
    through the SQL warehouse, which works under the app's on-behalf-of-user
    ``sql`` scope (the lineage REST API is not covered by that scope). Also
    captures external/path origins via source_path when a table source is null.
    """
    placeholders = ",".join("'" + t.replace("'", "''") + "'" for t in frontier)
    query = f"""
        SELECT
            source_table_full_name,
            MAX(source_path)  AS source_path,
            MAX(source_type)  AS source_type,
            target_table_full_name,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_type END)  AS entity_type,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_id END)    AS entity_id,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_metadata.job_info.job_id END)                  AS job_id,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_metadata.dlt_pipeline_info.dlt_pipeline_id END) AS pipeline_id,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_metadata.notebook_id END)                     AS notebook_id,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_metadata.dashboard_id END)                    AS dashboard_id,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_metadata.sql_query_id END)                    AS query_id,
            MAX(CASE WHEN {_WRITE_COND} THEN {_m('genie_space_id')} END)                  AS genie_space_id,
            MAX(CASE WHEN {_WRITE_COND} THEN {_m('app_id')} END)                          AS app_id,
            MAX(created_by)   AS created_by,
            MAX(event_date)   AS last_seen
        FROM system.access.table_lineage
        WHERE target_table_full_name IN ({placeholders})
          AND (source_table_full_name IS NOT NULL OR source_path IS NOT NULL)
          AND (source_table_full_name IS NULL
               OR source_table_full_name <> target_table_full_name)
          AND event_date >= current_date() - INTERVAL {int(days)} DAYS
        GROUP BY source_table_full_name, target_table_full_name
    """
    return run_query(query)


def _fetch_downstream(frontier: set[str], days: int = 90):
    """Return distinct source->target edges whose *source* is in ``frontier``.

    The consumer-side mirror of ``_fetch_upstream``: given a table, find every
    table built from it (its Silver/Gold consumers). Same system table, filtered
    on ``source_table_full_name`` instead of the target.
    """
    placeholders = ",".join("'" + t.replace("'", "''") + "'" for t in frontier)
    query = f"""
        SELECT
            source_table_full_name,
            target_table_full_name,
            MAX(target_path)  AS target_path,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_type END)  AS entity_type,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_id END)    AS entity_id,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_metadata.job_info.job_id END)                  AS job_id,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_metadata.dlt_pipeline_info.dlt_pipeline_id END) AS pipeline_id,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_metadata.notebook_id END)                     AS notebook_id,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_metadata.dashboard_id END)                    AS dashboard_id,
            MAX(CASE WHEN {_WRITE_COND} THEN entity_metadata.sql_query_id END)                    AS query_id,
            MAX(CASE WHEN {_WRITE_COND} THEN {_m('genie_space_id')} END)                  AS genie_space_id,
            MAX(CASE WHEN {_WRITE_COND} THEN {_m('app_id')} END)                          AS app_id,
            MAX(created_by)   AS created_by,
            MAX(event_date)   AS last_seen
        FROM system.access.table_lineage
        WHERE source_table_full_name IN ({placeholders})
          AND (target_table_full_name IS NOT NULL OR target_path IS NOT NULL)
          AND (target_table_full_name IS NULL
               OR source_table_full_name <> target_table_full_name)
          AND event_date >= current_date() - INTERVAL {int(days)} DAYS
        GROUP BY source_table_full_name, target_table_full_name
    """
    return run_query(query)


# The real-time table-lineage API is rate-limited ACCOUNT-WIDE (about 300
# calls/hour, shared with every other caller in the account), so the graph is
# built from system.access.table_lineage and the API only tops up the newest
# edges around the table(s) the user picked. External lineage isn't in the
# system tables, so it is read per table from its own endpoint, within a budget.
_REST_SEED_BUDGET = 5        # table-lineage calls per trace (seed tables only)
_EXTERNAL_BUDGET = 40        # tables per trace checked for external lineage

# Cap on graph size for a full (non-progressive) trace — a hub table can fan
# out to thousands of consumers; stop growing the frontier past this.
MAX_TRACE_NODES = 300

_SYSTEM_TABLE_WARNING = (
    "system.access.table_lineage could not be read by the query identity — "
    "showing real-time API lineage for the picked table only. Grant SELECT on "
    "system.access.table_lineage (and USE on system / system.access)."
)

# Parallel real-time API calls (HTTP only — SQL stays on the calling thread,
# which owns the reused warehouse connection).
_REST_WORKERS = 8


class RestBudget:
    """Per-trace allowance for REST calls; stops everything on a 429."""

    def __init__(self, seeds: int = _REST_SEED_BUDGET,
                 external: int = _EXTERNAL_BUDGET):
        self.seeds = seeds
        self.external = external
        self.stopped = False
        self.external_checked: set[str] = set()
        self.seed_results: dict[str, dict] = {}

    def take_seeds(self, nodes) -> list[str]:
        if self.stopped:
            return []
        batch = sorted(nodes)[:max(self.seeds, 0)]
        self.seeds -= len(batch)
        return batch

    def take_external(self, nodes) -> list[str]:
        if self.stopped:
            return []
        fresh = [n for n in sorted(nodes) if n not in self.external_checked]
        batch = fresh[:max(self.external, 0)]
        self.external -= len(batch)
        self.external_checked.update(batch)
        return batch


def _parallel(fn, nodes, budget: RestBudget, warnings: list):
    """``[(node, result)]`` for ``fn(node)`` in parallel; records failures.

    A rate-limit (429) stops every further REST call for this trace.
    """
    from concurrent.futures import ThreadPoolExecutor

    from modules.lineage_api import LineageAPIError, describe_error

    nodes = list(nodes)
    if not nodes:
        return []
    out = []
    with ThreadPoolExecutor(max_workers=_REST_WORKERS) as pool:
        futures = [(n, pool.submit(fn, n)) for n in nodes]
        for node, fut in futures:
            try:
                out.append((node, fut.result()))
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, LineageAPIError) and exc.rate_limited:
                    budget.stopped = True
                msg = describe_error(exc)
                if msg not in warnings:
                    warnings.append(msg)
    return out


def _fetch_edges(fetch, frontier, warnings: list):
    """Run a system-table fetch, recording (not raising) a read failure."""
    try:
        return fetch(frontier)
    except Exception:
        if _SYSTEM_TABLE_WARNING not in warnings:
            warnings.append(_SYSTEM_TABLE_WARNING)
        return None


def _add_rest_items(graph, node, items, upstream: bool, visited,
                    next_frontier, external_nodes, path_nodes):
    from modules.lineage_api import KIND_PATH, KIND_TABLE

    for it in items or []:
        other = it["name"]
        if upstream:
            graph.add_edge(other, node)
        else:
            graph.add_edge(node, other)
        if it["kind"] == KIND_TABLE:
            if other not in visited:
                next_frontier.add(other)
        elif it["kind"] == KIND_PATH:
            path_nodes.add(other)
        else:  # KIND_EXTERNAL
            external_nodes[other] = it.get("system")


def _edge_via(r) -> dict | None:
    """What wrote a lineage edge: job / pipeline / notebook / dashboard / query."""
    for kind, col in (("Pipeline", "pipeline_id"), ("Job", "job_id"),
                      ("Notebook", "notebook_id"), ("Dashboard", "dashboard_id"),
                      ("Genie agent", "genie_space_id"), ("SQL query", "query_id"),
                      ("App", "app_id")):
        v = r.get(col)
        if v is not None and str(v) not in ("", "nan", "None"):
            return {"kind": kind, "id": str(v)}
    et, eid = r.get("entity_type"), r.get("entity_id")
    if et and eid and str(eid) not in ("nan", "None"):
        return {"kind": str(et).replace("_", " ").title(), "id": str(eid)}
    return None


def _walk(graph, seeds, max_hops, visited, external_nodes, path_nodes,
          budget: RestBudget, warnings, upstream: bool, days: int = 90):
    """BFS in one direction; mutates ``graph`` and the tracking sets.

    ``upstream=True`` walks target -> source (origins); False walks
    source -> consumer. ``visited`` gives cycle protection, ``max_hops`` bounds
    depth and ``MAX_TRACE_NODES`` bounds fan-out.
    """
    from modules.lineage_api import (DIR_DOWNSTREAM, DIR_UPSTREAM,
                                     _external_lineage, table_neighbors)

    direction = DIR_UPSTREAM if upstream else DIR_DOWNSTREAM
    key = "upstream" if upstream else "downstream"
    fetch_sql = _fetch_upstream if upstream else _fetch_downstream
    frontier = set(seeds)
    hop = 0
    while frontier and hop < max_hops:
        hop += 1
        next_frontier: set[str] = set()
        visited |= frontier

        edges = _fetch_edges(lambda f: fetch_sql(f, days), frontier, warnings)
        if edges is not None and not edges.empty:
            for _, r in edges.iterrows():
                via = _edge_via(r)
                source = r["source_table_full_name"]
                target = r["target_table_full_name"]
                if upstream:
                    if target is None:
                        continue
                    if source is None:
                        source = r.get("source_path")
                        if not source:
                            continue
                        path_nodes.add(source)
                        graph.add_edge(source, target, via=via)
                        continue
                    graph.add_edge(source, target, via=via)
                    if source not in visited:
                        next_frontier.add(source)
                else:
                    if source is None:
                        continue
                    if target is None:
                        target = r.get("target_path")
                        if not target:
                            continue
                        path_nodes.add(target)
                        graph.add_edge(source, target, via=via)
                        continue
                    graph.add_edge(source, target, via=via)
                    if target not in visited:
                        next_frontier.add(target)

        # Freshest edges for the picked table(s) only (hop 1). One call per
        # seed returns both directions, so the second walk reuses it.
        if hop == 1:
            todo = [n for n in frontier if n not in budget.seed_results]
            for node, nb in _parallel(table_neighbors, budget.take_seeds(todo),
                                      budget, warnings):
                budget.seed_results[node] = nb or {}
            for node in frontier:
                nb = budget.seed_results.get(node)
                if nb:
                    _add_rest_items(graph, node, nb.get(key), upstream,
                                    visited, next_frontier, external_nodes,
                                    path_nodes)
        # Registered external systems (not in the system tables).
        for node, items in _parallel(lambda n: _external_lineage(n, direction),
                                     budget.take_external(frontier), budget,
                                     warnings):
            _add_rest_items(graph, node, items, upstream, visited,
                            next_frontier, external_nodes, path_nodes)

        if graph.number_of_nodes() >= MAX_TRACE_NODES:
            _note_truncated(warnings)
            break
        if not next_frontier:
            break
        frontier = next_frontier


def _note_truncated(warnings: list) -> None:
    msg = (f"Lineage trace stopped at {MAX_TRACE_NODES} tables — lower Max "
           "Lineage Hops or trace upstream only to see a smaller graph.")
    if msg not in warnings:
        warnings.append(msg)


def _annotate_nodes(graph, external_nodes, path_nodes, layer_rules) -> None:
    """Set layer / level / catalog attributes on every node."""
    for node in graph.nodes:
        if node in external_nodes:
            layer = LAYER_EXTERNAL
            graph.nodes[node]["system"] = external_nodes[node]
        elif node in path_nodes:
            layer = LAYER_EXTERNAL
        else:
            layer = classify_layer(node, layer_rules)
        graph.nodes[node]["layer"] = layer
        graph.nodes[node]["level"] = LAYER_LEVEL.get(layer, 2)
        parts = str(node).split(".")
        is_table = (len(parts) == 3 and node not in external_nodes
                    and node not in path_nodes)
        graph.nodes[node]["catalog"] = parts[0] if is_table else None


def build_lineage_graph(
    target_tables, max_hops: int = 6, layer_rules: list[dict] | None = None,
    direction: str = "both", days: int = 90,
) -> nx.DiGraph:
    """Walk lineage from one or more targets and build a data-flow DiGraph.

    Lineage sources, merged per hop:
      * ``system.access.table_lineage`` via SQL — the backbone of the graph
        (queries, jobs, notebooks, pipelines; tables, views, streaming tables,
        materialized views), metastore-wide.
      * the real-time table-lineage REST API (app SP) — for the seed tables
        only, to catch edges written in the last hour. It is rate-limited
        account-wide (~300 calls/hour), so see ``RestBudget``.
      * the External Lineage REST API (app SP) — registered external systems,
        which the system tables don't record; budgeted per trace.

    ``direction`` controls the walk:
      * ``"upstream"``   — trace a product back to its sources.
      * ``"downstream"`` — find every table built from the target(s).
      * ``"both"``       — the full neighborhood (default), so a Gold pick shows
        its origins and a Bronze pick shows its Silver/Gold consumers.

    Path/file and external origins are marked EXTERNAL. ``target_tables`` may be
    a single name or a list (schema-wide mode). The walk crosses catalogs;
    every table node carries a ``catalog`` attribute, and any non-fatal issue
    (system table unreadable, size cap hit) is listed in
    ``graph.graph["warnings"]``.
    """
    if isinstance(target_tables, str):
        targets = {target_tables}
    else:
        targets = {t for t in target_tables if t}

    graph = nx.DiGraph()
    for t in targets:
        graph.add_node(t)

    external_nodes: dict[str, str | None] = {}
    path_nodes: set[str] = set()
    visited: set[str] = set()
    warnings: list[str] = []
    budget = RestBudget()

    if direction in ("upstream", "both"):
        _walk(graph, targets, max_hops, visited, external_nodes, path_nodes,
              budget, warnings, upstream=True, days=days)
    if direction in ("downstream", "both"):
        # Fresh visited set so downstream can revisit the seeds as roots.
        _walk(graph, targets, max_hops, set(), external_nodes, path_nodes,
              budget, warnings, upstream=False, days=days)

    collapse_hidden(graph)
    _annotate_nodes(graph, external_nodes, path_nodes, layer_rules)
    graph.graph["warnings"] = warnings
    return graph


def lineage_chain(graph: nx.DiGraph) -> list[dict]:
    """Return source->target hops ordered left-to-right by source layer."""
    chain = []
    for source, target, data in graph.edges(data=True):
        chain.append(
            {
                "source": source,
                "target": target,
                "source_layer": graph.nodes[source].get("layer", LAYER_UNKNOWN),
                "target_layer": graph.nodes[target].get("layer", LAYER_UNKNOWN),
                "created_by": data.get("created_by"),
                "last_seen": data.get("last_seen"),
                "via": data.get("via"),
            }
        )
    chain.sort(key=lambda h: LAYER_LEVEL.get(h["source_layer"], 2))
    return chain


def lineage_stats(graph: nx.DiGraph, target_tables) -> dict:
    """Compute headline counters (max upstream depth + node count).

    ``target_tables`` may be a single name or a list; depth is the deepest
    upstream path reaching any target.
    """
    if graph.number_of_nodes() == 0:
        return {"total_hops": 0, "tables_in_chain": 0}
    targets = [target_tables] if isinstance(target_tables, str) else list(
        target_tables
    )
    try:
        best = 0
        for tgt in targets:
            if tgt not in graph:
                continue
            depths = dict(nx.single_target_shortest_path_length(graph, tgt))
            if depths:
                best = max(best, max(depths.values()))
        total_hops = best
        return {"total_hops": int(total_hops),
                "tables_in_chain": graph.number_of_nodes()}
    except Exception:
        return {"total_hops": graph.number_of_edges(),
                "tables_in_chain": graph.number_of_nodes()}


# --------------------------------------------------------------------------- #
# Progressive (on-demand) expansion for the UC-style graph
# --------------------------------------------------------------------------- #
def _fetch_neighbors_sql(table: str, days: int = 90):
    """Both directions of one table from ``system.access.table_lineage``."""
    return run_query(
        f"""
        SELECT source_table_full_name, MAX(source_path) AS source_path,
               target_table_full_name, MAX(target_path) AS target_path
        FROM system.access.table_lineage
        WHERE (target_table_full_name = :t OR source_table_full_name = :t)
          AND event_date >= current_date() - INTERVAL {int(days)} DAYS
        GROUP BY source_table_full_name, target_table_full_name
        """, {"t": table})


def direct_neighbors(table: str, realtime: bool = False, days: int = 90) -> dict:
    """Immediate upstream + downstream neighbors of one table.

    Powers click-to-expand. Reads the system table (one SQL query) plus
    external lineage; the rate-limited real-time table-lineage API is called
    only when ``realtime`` is set (the root table). Returns
    ``{"upstream": [...], "downstream": [...], "warnings": [...]}``.
    """
    from modules.lineage_api import (KIND_PATH, KIND_TABLE, describe_error,
                                     external_neighbors, table_neighbors)

    ups: dict[str, dict] = {}
    dns: dict[str, dict] = {}
    warnings: list[str] = []

    def add(bucket, item):
        if item.get("name") and item["name"] != table:
            bucket.setdefault(item["name"], item)

    try:
        df = _fetch_neighbors_sql(table, days)
        for _, r in df.iterrows():
            src, tgt = r["source_table_full_name"], r["target_table_full_name"]
            if tgt == table:
                if src:
                    add(ups, {"name": src, "kind": KIND_TABLE, "system": None})
                elif r.get("source_path"):
                    add(ups, {"name": r["source_path"], "kind": KIND_PATH,
                              "system": None})
            if src == table:
                if tgt:
                    add(dns, {"name": tgt, "kind": KIND_TABLE, "system": None})
                elif r.get("target_path"):
                    add(dns, {"name": r["target_path"], "kind": KIND_PATH,
                              "system": None})
    except Exception:
        warnings.append(_SYSTEM_TABLE_WARNING)
    calls = [external_neighbors] + ([table_neighbors] if realtime else [])
    for fn in calls:
        try:
            nb = fn(table) or {}
            for it in nb.get("upstream", []) or []:
                add(ups, it)
            for it in nb.get("downstream", []) or []:
                add(dns, it)
        except Exception as exc:  # noqa: BLE001
            msg = describe_error(exc)
            if msg not in warnings:
                warnings.append(msg)
    return {"upstream": list(ups.values()), "downstream": list(dns.values()),
            "warnings": warnings}


def _record_kind(item: dict, external_nodes: dict, path_nodes: set) -> None:
    from modules.lineage_api import KIND_EXTERNAL, KIND_PATH

    name = item.get("name")
    if not name:
        return
    if item.get("kind") == KIND_EXTERNAL:
        external_nodes[name] = item.get("system")
    elif item.get("kind") == KIND_PATH:
        path_nodes.add(name)


def build_visible_graph(
    root: str, expanded, neighbor_fn, layer_rules: list[dict] | None = None,
    max_nodes: int = 150,
) -> nx.DiGraph:
    """Build the progressively-expanded lineage subgraph.

    Starting at ``root``, a node's neighbors are added only when that node is in
    ``expanded`` (a set of full names); ``neighbor_fn(name)`` returns a
    :func:`direct_neighbors`-shaped dict (cached by the caller). Every visible
    node gets an ``expand`` attribute: ``'+'`` (collapsed, has hidden lineage),
    ``'-'`` (expanded), or ``''`` (leaf / external origin). ``max_nodes`` caps
    runaway expansion.
    """
    from modules.lineage_api import KIND_TABLE

    expanded = set(expanded or [])
    graph = nx.DiGraph()
    graph.add_node(root)
    external_nodes: dict[str, str | None] = {}
    path_nodes: set[str] = set()
    visited: set[str] = set()
    warnings: list[str] = []
    queue = [root]

    while queue:
        node = queue.pop(0)
        if node in visited:
            continue
        visited.add(node)
        nb = neighbor_fn(node) or {}
        for msg in nb.get("warnings", []) or []:
            if msg not in warnings:
                warnings.append(msg)
        ups = nb.get("upstream", []) or []
        dns = nb.get("downstream", []) or []
        # Hidden (Databricks-internal) nodes can't be clicked once collapsed,
        # so expand through them automatically.
        is_expanded = node in expanded or is_hidden(node)
        if is_expanded:
            for u in ups:
                name = u.get("name")
                if not name:
                    continue
                _record_kind(u, external_nodes, path_nodes)
                graph.add_edge(name, node)
                if (u.get("kind") == KIND_TABLE and name not in visited
                        and graph.number_of_nodes() < max_nodes):
                    queue.append(name)
            for d in dns:
                name = d.get("name")
                if not name:
                    continue
                _record_kind(d, external_nodes, path_nodes)
                graph.add_edge(node, name)
                if (d.get("kind") == KIND_TABLE and name not in visited
                        and graph.number_of_nodes() < max_nodes):
                    queue.append(name)
        # Expand marker: '+' means "click to reveal this node's next hop".
        # Expanded and leaf/external nodes carry no marker.
        graph.nodes[node]["expand"] = "+" if ((ups or dns) and not is_expanded) else ""

    collapse_hidden(graph)
    _annotate_nodes(graph, external_nodes, path_nodes, layer_rules)
    for node in graph.nodes:
        graph.nodes[node].setdefault("expand", "")
    graph.graph["warnings"] = warnings
    return graph


def column_lineage(table: str, days: int = 90):
    """Upstream column lineage of one table: which source columns feed which.

    Returns a DataFrame (source_table, source_column, target_column, last_seen).
    """
    return run_query(
        f"""
        SELECT source_table_full_name AS source_table,
               source_column_name AS source_column,
               target_column_name AS target_column,
               MAX(event_date) AS last_seen
        FROM system.access.column_lineage
        WHERE target_table_full_name = :t
          AND source_column_name IS NOT NULL
          AND event_date >= current_date() - INTERVAL {int(days)} DAYS
        GROUP BY 1, 2, 3
        ORDER BY target_column, source_table, source_column
        """, {"t": table})


def table_writers(table: str, days: int = 90) -> list[dict]:
    """What writes ``table`` (jobs, pipelines, notebooks, ...), most recent first.

    Includes writes with no source table (e.g. a job inserting literal or API
    data), which never appear as lineage edges.
    """
    df = run_query(
        f"""
        SELECT entity_type, entity_id,
               entity_metadata.job_info.job_id                  AS job_id,
               entity_metadata.dlt_pipeline_info.dlt_pipeline_id AS pipeline_id,
               entity_metadata.notebook_id                     AS notebook_id,
               entity_metadata.dashboard_id                    AS dashboard_id,
               entity_metadata.sql_query_id                    AS query_id,
               {_m('genie_space_id')} AS genie_space_id,
               {_m('app_id')} AS app_id,
               MAX(event_date) AS last_write
        FROM system.access.table_lineage
        WHERE target_table_full_name = :t
          AND {_WRITE_COND}
          AND event_date >= current_date() - INTERVAL {int(days)} DAYS
        GROUP BY ALL
        ORDER BY last_write DESC
        LIMIT 20
        """, {"t": table})
    out, seen = [], set()
    for r in df.to_dict("records"):
        via = _edge_via(r)
        if via and (via["kind"], via["id"]) not in seen:
            seen.add((via["kind"], via["id"]))
            out.append({**via, "last_write": r.get("last_write")})
    return out


def table_readers(table: str, days: int = 90) -> list[dict]:
    """What reads ``table``: Genie agents, dashboards, apps, jobs, notebooks...

    Every lineage row with the table as its *source* — including reads through
    a view and queries that write nothing (``target`` NULL). Most recent first.
    """
    df = run_query(
        f"""
        SELECT entity_type, entity_id,
               entity_metadata.job_info.job_id                  AS job_id,
               entity_metadata.dlt_pipeline_info.dlt_pipeline_id AS pipeline_id,
               entity_metadata.notebook_id                     AS notebook_id,
               entity_metadata.dashboard_id                    AS dashboard_id,
               entity_metadata.sql_query_id                    AS query_id,
               {_m('genie_space_id')} AS genie_space_id,
               {_m('app_id')} AS app_id,
               MAX(event_date) AS last_read
        FROM system.access.table_lineage
        WHERE source_table_full_name = :t
          AND event_date >= current_date() - INTERVAL {int(days)} DAYS
        GROUP BY ALL
        ORDER BY last_read DESC
        LIMIT 50
        """, {"t": table})
    out, seen = [], set()
    for r in df.to_dict("records"):
        via = _edge_via(r)
        if via and (via["kind"], via["id"]) not in seen:
            seen.add((via["kind"], via["id"]))
            out.append({**via, "last_read": r.get("last_read")})
    return out
