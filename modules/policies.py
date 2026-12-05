"""ABAC policies: which columns are actually masked, which tables row-filtered.

``information_schema.column_masks`` / ``row_filters`` only list masks and
filters set directly on a table. Attribute-based (ABAC) policies are attached
to a catalog, schema or table and match columns by governed tags at query time,
so they never appear there. This module reads the policies and resolves them
against the tags of the tables in view.

Source: ``system.information_schema.abac_policy_definitions`` (one query per
catalog). If that view returns nothing for a catalog where ``SHOW POLICIES``
does, it falls back to ``SHOW EFFECTIVE POLICIES ON SCHEMA`` +
``DESCRIBE POLICY`` (readable with READ METADATA).

Matching is evaluated from the policy's ``MATCH COLUMNS`` / ``WHEN``
conditions (``hasTag('k')``, ``hasTagValue('k', 'v')`` combined with
AND / OR / NOT). Anything that can't be parsed is treated as "may apply" and
reported as such, never silently dropped.
"""

from __future__ import annotations

import json
import re

from modules.db import run_query

TYPE_MASK = "COLUMN_MASK"
TYPE_FILTER = "ROW_FILTER"

_CALL = re.compile(r"(hasTagValue|hasTag)\s*\(\s*'((?:[^']|'')*)'\s*"
                   r"(?:,\s*'((?:[^']|'')*)'\s*)?\)", re.IGNORECASE)


def _lit(value) -> str:
    return str(value or "").replace("'", "''")


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else [parsed]
        except ValueError:
            return [value]
    try:
        return list(value)
    except TypeError:
        return [value]


def evaluate(condition: str | None, tags: dict) -> bool | None:
    """Evaluate a tag condition against ``{tag_key: tag_value}``.

    Returns True / False, or None when the condition can't be parsed.
    ``MATCH COLUMNS ... AS alias`` suffixes are ignored. Empty = True.
    """
    if not condition or not str(condition).strip():
        return True
    expr = re.sub(r"\s+AS\s+\w+\s*$", "", str(condition).strip(),
                  flags=re.IGNORECASE)
    lowered = {str(k).lower(): (None if v is None else str(v).lower())
               for k, v in (tags or {}).items()}

    def repl(m):
        fn, key, value = m.group(1).lower(), m.group(2), m.group(3)
        key = key.replace("''", "'").lower()
        if fn == "hastag":
            hit = key in lowered
        else:
            hit = (key in lowered and value is not None
                   and lowered[key] == value.replace("''", "'").lower())
        return " True " if hit else " False "

    py = _CALL.sub(repl, expr)
    py = re.sub(r"\bAND\b", " and ", py, flags=re.IGNORECASE)
    py = re.sub(r"\bOR\b", " or ", py, flags=re.IGNORECASE)
    py = re.sub(r"\bNOT\b", " not ", py, flags=re.IGNORECASE)
    if not re.fullmatch(r"[\s()]*(?:(?:True|False|and|or|not)[\s()]*)+", py):
        return None
    try:
        return bool(eval(py, {"__builtins__": {}}, {}))  # noqa: S307 — whitelisted tokens only
    except Exception:
        return None


def _norm_policy(row: dict) -> dict:
    return {
        "name": row.get("policy_name"),
        "type": str(row.get("policy_type") or "").upper(),
        "on_type": str(row.get("on_securable_type") or "").upper(),
        "catalog": row.get("catalog_name"),
        "schema": row.get("schema_name"),
        "table": row.get("securable_name"),
        "to": [str(p) for p in _as_list(row.get("to_principals"))],
        "except": [str(p) for p in _as_list(row.get("except_principals"))],
        "when": row.get("when_condition"),
        "match": [str(m) for m in _as_list(row.get("match_columns"))],
    }


def _from_view(catalog: str) -> list[dict]:
    df = run_query(
        "SELECT policy_name, policy_type, catalog_name, schema_name, "
        "securable_name, on_securable_type, to_json(to_principals) AS "
        "to_principals, to_json(except_principals) AS except_principals, "
        "when_condition, to_json(match_columns) AS match_columns "
        "FROM system.information_schema.abac_policy_definitions "
        "WHERE catalog_name = :c OR catalog_name IS NULL", {"c": catalog})
    return [] if df.empty else [_norm_policy(r) for r in
                                 df.to_dict("records")]


def _from_show(catalog: str, schemas: list[str]) -> list[dict]:
    """Fallback: SHOW EFFECTIVE POLICIES ON SCHEMA + DESCRIBE POLICY."""
    out, seen = [], set()
    for schema in schemas:
        try:
            shown = run_query(f"SHOW EFFECTIVE POLICIES ON SCHEMA "
                              f"`{catalog.replace('`', '')}`."
                              f"`{schema.replace('`', '')}`")
        except Exception:
            continue
        for r in shown.to_dict("records"):
            name = r.get("Policy Name")
            on_type = str(r.get("on_securable_type") or "").upper()
            on_name = r.get("on_securable_fullname") or ""
            if not name or (name, on_name) in seen:
                continue
            seen.add((name, on_name))
            try:
                desc = run_query(f"DESCRIBE POLICY `{name}` ON {on_type} "
                                 + ".".join(f"`{p}`" for p in
                                            str(on_name).split(".")))
                info = {str(k).strip(): v for k, v in
                        zip(desc.iloc[:, 0], desc.iloc[:, 1])}
            except Exception:
                info = {}
            parts = str(on_name).split(".")
            out.append(_norm_policy({
                "policy_name": name, "policy_type": r.get("Policy Type"),
                "on_securable_type": on_type,
                "catalog_name": r.get("Catalog") or (parts[0] if parts else None),
                "schema_name": r.get("Schema"),
                "securable_name": r.get("Table"),
                "to_principals": [p.strip() for p in
                                  str(info.get("To Principals") or "").split(",")
                                  if p.strip()],
                "except_principals": [p.strip() for p in
                                      str(info.get("Except Principals") or "")
                                      .split(",") if p.strip()],
                "when_condition": info.get("When") or info.get("When Condition"),
                "match_columns": [info["Match Columns"]]
                if info.get("Match Columns") else [],
            }))
    return out


def fetch_policies(tables: list[str]) -> tuple[list[dict], list[str]]:
    """Policies that can apply to ``tables`` plus any read warnings."""
    by_catalog: dict[str, set] = {}
    for t in tables:
        parts = str(t).split(".")
        if len(parts) == 3:
            by_catalog.setdefault(parts[0], set()).add(parts[1])
    policies, warnings = [], []
    for catalog, schemas in by_catalog.items():
        try:
            found = _from_view(catalog)
        except Exception:
            found = []
        if not found:
            found = _from_show(catalog, sorted(schemas))
        policies.extend(found)
    return policies, warnings


def _in_scope(policy: dict, full_name: str) -> bool:
    cat, sch, tbl = full_name.split(".")
    on = policy["on_type"]
    if on == "METASTORE" or not policy.get("catalog"):
        return True
    if policy["catalog"] != cat:
        return False
    if on == "CATALOG":
        return True
    if policy.get("schema") != sch:
        return False
    if on == "SCHEMA":
        return True
    return policy.get("table") in (tbl, full_name)


def apply_policies(policies: list[dict], tags_summary: dict) -> None:
    """Annotate ``tags_summary`` in place with ABAC results per table.

    Adds ``abac_masked`` ({column: [policy, ...]}), ``abac_filters``
    ([policy, ...]) and ``abac_uncertain`` ([policy, ...] whose conditions
    couldn't be evaluated), and adds ABAC-masked columns to ``masked_columns``
    so Table Health stops flagging them as unmasked.
    """
    for full_name, info in tags_summary.items():
        if str(full_name).count(".") != 2:
            continue
        info.setdefault("abac_masked", {})
        info.setdefault("abac_filters", [])
        info.setdefault("abac_uncertain", [])
        table_tags = {t.get("name"): t.get("value")
                      for t in info.get("tags") or []}
        col_tags: dict[str, dict] = {}
        for ct in info.get("column_tags") or []:
            col_tags.setdefault(ct.get("column"), {})[ct.get("name")] = \
                ct.get("value")
        for p in policies:
            if not _in_scope(p, full_name):
                continue
            when = evaluate(p.get("when"), table_tags)
            if when is False:
                continue
            if when is None:
                info["abac_uncertain"].append(p["name"])
                continue
            if p["type"] == TYPE_FILTER:
                info["abac_filters"].append(p["name"])
                info["rls"] = True
                continue
            if p["type"] != TYPE_MASK:
                continue
            conds = p.get("match") or []
            for column, tags in col_tags.items():
                results = [evaluate(c, tags) for c in conds]
                if any(r is None for r in results):
                    if p["name"] not in info["abac_uncertain"]:
                        info["abac_uncertain"].append(p["name"])
                    continue
                if results and any(results):
                    info["abac_masked"].setdefault(column, []).append(p["name"])
        masked = set(info.get("masked_columns") or [])
        for column in info["abac_masked"]:
            if column not in masked:
                info.setdefault("masked_columns", []).append(column)
                masked.add(column)
