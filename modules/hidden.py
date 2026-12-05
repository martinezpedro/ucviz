"""Databricks-internal objects that users never created and don't know about.

Databricks names its internal objects with a ``__`` prefix — e.g. the backing
tables of materialized views (``__materialization_mat_…``), metric-view
materializations (``__metric_view_mat_…``) and internal catalogs/schemas
(``__databricks_internal``). UCViz hides every catalog, schema, table or view
whose name (any part) starts with ``__``: from pickers, grants, Principal
Access, Table Health and the lineage graph, where lineage that runs *through*
a hidden object is drawn straight across it.
"""

from __future__ import annotations

PREFIX = "__"


def is_hidden(name) -> bool:
    """True if any dotted part of ``name`` starts with ``__``."""
    if name is None:
        return False
    return any(part.strip("`").startswith(PREFIX)
               for part in str(name).split("."))


def visible_sql(*columns: str) -> str:
    """SQL condition that every given name column is not hidden."""
    return " AND ".join(f"left(coalesce({c}, ''), 2) <> '{PREFIX}'"
                        for c in columns)


def drop_hidden(names) -> list:
    return [n for n in names if not is_hidden(n)]


def collapse_hidden(graph) -> None:
    """Remove hidden nodes from a lineage DiGraph, bridging their edges.

    ``A -> __mat -> B`` becomes ``A -> B`` so the visible lineage stays
    connected (a materialized view links straight to its sources).
    """
    hidden = [n for n in list(graph.nodes) if is_hidden(n)]
    for n in hidden:
        preds = [p for p in graph.predecessors(n) if p != n]
        succs = [s for s in graph.successors(n) if s != n]
        for p in preds:
            for s in succs:
                if p != s and not graph.has_edge(p, s):
                    graph.add_edge(p, s, **(graph.edges[n, s] or {}))
        graph.remove_node(n)
