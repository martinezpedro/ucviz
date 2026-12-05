"""Databricks Data Classification results (``system.data_classification.results``).

Data Classification (GA) scans columns with a model and records a class
(e.g. EMAIL, PHONE_NUMBER, US_SSN) and a HIGH/LOW confidence per column. It is
far more accurate than matching column names, so UCViz prefers it and falls
back to the name-based scan (``pii_scan``) for columns it hasn't classified or
when the results table isn't readable.

By default only account admins can read the results table. To use it, an
account admin grants the app's service principal SELECT on it:

    GRANT USE CATALOG ON CATALOG system TO `<app-sp>`;
    GRANT USE SCHEMA ON SCHEMA system.data_classification TO `<app-sp>`;
    GRANT SELECT ON TABLE system.data_classification.results TO `<app-sp>`;
"""

from __future__ import annotations

from modules.db import run_query

RESULTS_TABLE = "system.data_classification.results"


def _pretty(class_tag) -> str:
    text = str(class_tag or "").replace("class.", "").replace("_", " ").strip()
    return text.title() if text else "Sensitive"


def fetch_classification(tables: list[str]) -> tuple[dict, str | None]:
    """``({full_name: {column: {category, confidence}}}, error)``.

    One query per catalog. ``error`` is None when the table was readable
    (even with no rows), otherwise a one-line reason for the fallback.
    """
    by_catalog: dict[str, set] = {}
    for t in tables:
        parts = str(t).split(".")
        if len(parts) == 3:
            by_catalog.setdefault(parts[0], set()).add(parts[1])
    out: dict[str, dict] = {}
    for catalog, schemas in by_catalog.items():
        params = {"c": catalog}
        keys = []
        for i, s in enumerate(sorted(schemas)):
            params[f"s{i}"] = s
            keys.append(f":s{i}")
        try:
            df = run_query(
                "SELECT catalog_name, schema_name, table_name, column_name, "
                "max_by(class_tag, latest_detected_time) AS class_tag, "
                "max_by(confidence, latest_detected_time) AS confidence "
                f"FROM {RESULTS_TABLE} WHERE catalog_name = :c "
                f"AND schema_name IN ({', '.join(keys)}) "
                "GROUP BY catalog_name, schema_name, table_name, column_name",
                params)
        except Exception as exc:  # noqa: BLE001
            return {}, str(exc).strip().splitlines()[0][:200]
        for r in df.to_dict("records"):
            full = f"{r['catalog_name']}.{r['schema_name']}.{r['table_name']}"
            out.setdefault(full, {})[str(r["column_name"])] = {
                "category": _pretty(r.get("class_tag")),
                "confidence": str(r.get("confidence") or "").upper(),
            }
    return out, None
