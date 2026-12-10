# Databricks notebook source
# MAGIC %md
# MAGIC # UCViz installer
# MAGIC
# MAGIC Installs (or updates) the **UCViz** Databricks App in this workspace — no CLI needed.
# MAGIC
# MAGIC **How to use**
# MAGIC 1. Fill in the boxes at the top of this page (they appear after the first run of the next cell, or click **Run all** once).
# MAGIC 2. Click **Run all**.
# MAGIC 3. Read the summary at the bottom: the app URL, what was done, and — if anything needs someone with more rights — the exact SQL to send them.
# MAGIC
# MAGIC Re-run this notebook any time to **update** the app after pulling a new version of the Git folder (top right: *Pull*). Settings changed in the app's **Admin** page (catalogs, layer rules, tag roles, limits) are kept on re-run. Set **action** to `uninstall` to remove it.
# MAGIC
# MAGIC **Who should run it:** a **workspace admin**. The metadata and system-table grants need a **metastore admin** (or account admin); if you aren't one, the summary lists the exact SQL to send to one.
# MAGIC
# MAGIC **Compute:** any Unity Catalog compute — **Serverless** is easiest.
# MAGIC
# MAGIC | Box | What to enter |
# MAGIC |---|---|
# MAGIC | `catalogs` | Catalogs the app shows at first: `all` (default) = every catalog the app can see, including ones created later, or a comma-separated list, e.g. `bronze_cat, silver_cat, gold_cat`. After install, change this in the app (**Admin → Catalog Access**) — no reinstall needed |
# MAGIC | `admin_group` | Group whose members can open UCViz's Admin page |
# MAGIC | `users_group` | Who may use the app (gets *Can Use*): a group name, or comma-separated user emails, e.g. `jane@company.com, ucviz-users` |
# MAGIC | `warehouse` | SQL warehouse **name or ID**. Leave empty to use the first serverless warehouse |
# MAGIC | `app_name` | Name of the app (default `ucviz`) |
# MAGIC | `app_access` | How the app's service principal reads metadata. `read_metadata` (recommended) = one `READ METADATA ON METASTORE` grant: read-only, no data access, covers every current and future catalog. `per_catalog` = BROWSE + USE on each listed catalog (the app then can't see other people's grants). `per_catalog_manage` = the older setup, adds MANAGE on each catalog |
# MAGIC | `make_sp_workspace_admin` | `no` (default). `yes` = add the app's service principal to the workspace `admins` group so Principal Access can follow users' group memberships. Without it, Principal Access shows users' direct grants only |
# MAGIC | `reset_settings` | `no` (default) keeps what admins saved in the app. `yes` replaces it with the boxes above (catalogs) and the repo defaults |
# MAGIC | `action` | `install` (also updates) or `uninstall` |
# MAGIC | `query_identity` | `app` (default) = every query runs as the app's service principal, so all users see the same full picture. `viewer` = on-behalf-of-user: grant, tag and table queries run as the signed-in user and show only what they can see (set `app_access` to `per_catalog`). The real-time lineage API and group lookups still use the service principal |
# MAGIC | `create_demo_data` | `yes` = also build a small synthetic bronze → silver → gold demo (catalogs `ucviz_demo_bronze/_silver/_gold`) with lineage, tags and grants, and add it to the covered catalogs. Handy for a test or Free Edition workspace. With `uninstall`, `yes` also removes it. |

# COMMAND ----------

# MAGIC %pip install --quiet --upgrade databricks-sdk pyyaml

# COMMAND ----------

dbutils.library.restartPython()

# COMMAND ----------

dbutils.widgets.text("catalogs", "all", "1. Catalogs (all, or comma-separated)")
dbutils.widgets.text("admin_group", "", "2. Admin group")
dbutils.widgets.text("users_group", "", "3. Users: group or emails (Can Use)")
dbutils.widgets.text("warehouse", "", "4. SQL warehouse name or ID")
dbutils.widgets.text("app_name", "ucviz", "5. App name")
dbutils.widgets.dropdown("app_access", "read_metadata", ["read_metadata", "per_catalog", "per_catalog_manage"], "6. App access to metadata")
dbutils.widgets.dropdown("make_sp_workspace_admin", "no", ["no", "yes"], "7. Make app SP workspace admin")
dbutils.widgets.dropdown("action", "install", ["install", "uninstall"], "8. Action")
dbutils.widgets.dropdown("create_demo_data", "no", ["no", "yes"], "9. Create demo data")
dbutils.widgets.dropdown("query_identity", "app", ["app", "viewer"], "10. Queries run as (app SP / viewer = OBO)")
dbutils.widgets.dropdown("reset_settings", "no", ["no", "yes"], "11. Reset saved Admin settings")

# COMMAND ----------

import io
import os
import re

import yaml
from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import NotFound
from databricks.sdk.service import apps as A
from databricks.sdk.service import iam
from databricks.sdk.service.workspace import ImportFormat

w = WorkspaceClient()
me = w.current_user.me()

_cats = dbutils.widgets.get("catalogs").strip()
# "all" (or empty) = every catalog the person running this can see.
ALL_CATALOGS = _cats.lower() in ("", "all", "*")
CATALOGS = [] if ALL_CATALOGS else [c.strip() for c in _cats.split(",") if c.strip()]
# Never covered under "all": built-in or internal catalogs.
SKIP_CATALOGS = {"system", "samples", "hive_metastore"}
ADMIN_GROUP = dbutils.widgets.get("admin_group").strip()
USERS_GROUP = dbutils.widgets.get("users_group").strip()
WAREHOUSE = dbutils.widgets.get("warehouse").strip()
APP_NAME = dbutils.widgets.get("app_name").strip() or "ucviz"
APP_ACCESS = dbutils.widgets.get("app_access")
RESET_SETTINGS = dbutils.widgets.get("reset_settings") == "yes"
MAKE_ADMIN = dbutils.widgets.get("make_sp_workspace_admin") == "yes"
ACTION = dbutils.widgets.get("action")
DEMO = dbutils.widgets.get("create_demo_data") == "yes"
QUERY_IDENTITY = dbutils.widgets.get("query_identity")
DEMO_CATALOGS = ["ucviz_demo_bronze", "ucviz_demo_silver", "ucviz_demo_gold"]
DEMO_SCHEMAS = ["ucviz_demo_bronze", "ucviz_demo_silver", "ucviz_demo_gold"]

# Where the Git folder (this repo) lives, and where the app's source is deployed
# from. The deploy folder is a copy with the generated config, so the Git folder
# stays clean and can always be pulled.
_nb = dbutils.notebook.entry_point.getDbutils().notebook().getContext().notebookPath().get()
_nb = _nb if _nb.startswith("/Workspace") else "/Workspace" + _nb
REPO_ROOT = os.path.dirname(os.path.dirname(_nb))
# The app's source and its Admin settings live in the home folder of the app's
# OWN service principal (/Workspace/Users/<app-sp-id>/ucviz), not in a person's
# home or /Workspace/Shared:
#   * nothing depends on whoever ran the installer — if they leave, the app is
#     unaffected; the folder is removed only when the app is uninstalled;
#   * only the app and workspace admins can open it (plus the admin group);
#   * Databricks recommends service principals, not users, for production
#     deployments. Writing there needs a workspace admin to run the installer.
def app_paths(sp_id):
    base = f"/Workspace/Users/{sp_id}/ucviz"
    return base, f"{base}/app", f"{base}/settings", f"{base}/settings/settings.yaml"


# Earlier versions used these folders; settings are moved and the folders removed:
# /Workspace/Shared (Oct–Nov 2026) and the installer's home (Dec 2026).
LEGACY_DIRS = [f"/Workspace/Shared/{APP_NAME}_app", f"/Workspace/Shared/{APP_NAME}_settings"]


def _exists(path):
    try:
        w.workspace.get_status(path)
        return True
    except NotFound:
        return False


def previous_install():
    """(source folder, settings file, deployed config, app SP id) of the app's
    current deployment, if any."""
    try:
        a = w.apps.get(APP_NAME)
    except NotFound:
        return None, None, {}, None
    sp_id = a.service_principal_client_id
    src = ((a.active_deployment.source_code_path if a.active_deployment else None)
           or a.default_source_code_path)
    if not src:
        return None, None, {}, sp_id
    try:
        prev = yaml.safe_load(w.workspace.download(f"{src}/config/app_config.yaml").read()) or {}
    except Exception:
        return src, None, {}, sp_id
    return src, (prev.get("settings_path") or None), prev, sp_id


PREV_SRC, PREV_SETTINGS, PREV_CFG, PREV_SP = previous_install()


def old_app_dirs():
    """Folders earlier versions used for this app (to move from and remove)."""
    dirs = [d for d in LEGACY_DIRS if _exists(d)]
    for p in (PREV_SRC, PREV_SETTINGS):
        # Dec 2026 layout: /Workspace/Users/<person>/.ucviz/<app>/{app,settings}
        m = re.match(r"^(/Workspace/Users/[^/]+/\.ucviz/[^/]+)/", p or "")
        if m and _exists(m.group(1)):
            dirs.append(m.group(1))
        elif p and p.startswith("/Workspace/Shared/"):
            d = p if p == PREV_SRC else os.path.dirname(p)
            if _exists(d):
                dirs.append(d)
    return list(dict.fromkeys(dirs))

results = []    # (step, status, detail)
manual_sql = [] # grants the runner couldn't make, to forward to an admin


def step(name, status, detail=""):
    results.append((name, status, detail))
    print(f"[{status}] {name}" + (f" — {detail}" if detail else ""))


if not re.fullmatch(r"[a-z0-9-]{2,30}", APP_NAME):
    raise ValueError("app_name: 2–30 characters, lowercase letters, numbers and '-' only.")
print(f"Running as {me.user_name}\nRepo: {REPO_ROOT}\nApp: {APP_NAME}")

# COMMAND ----------

# MAGIC %md ## Uninstall (only when action = uninstall)

# COMMAND ----------

def drop_demo():
    """Remove the demo data in either layout (own catalogs, or schemas)."""
    for cat in DEMO_CATALOGS:
        try:
            spark.sql(f"DROP CATALOG IF EXISTS `{cat}` CASCADE")
        except Exception:
            pass
    fallback = CATALOGS[0] if CATALOGS else spark.sql("SELECT current_catalog()").first()[0]
    for sch in DEMO_SCHEMAS:
        try:
            spark.sql(f"DROP SCHEMA IF EXISTS `{fallback}`.`{sch}` CASCADE")
        except Exception:
            pass


if ACTION == "uninstall":
    if DEMO:
        drop_demo()
        step("Remove demo data", "OK")
    folders = old_app_dirs()
    if PREV_SP and _exists(app_paths(PREV_SP)[0]):
        folders.insert(0, app_paths(PREV_SP)[0])
    try:
        w.apps.delete(APP_NAME)
        step("Delete app", "OK", APP_NAME)
    except Exception as e:
        step("Delete app", "SKIPPED", str(e)[:200])
    for folder in dict.fromkeys(folders):
        try:
            w.workspace.delete(folder, recursive=True)
            step("Delete folder", "OK", folder)
        except Exception as e:
            step("Delete folder", "SKIPPED", f"{folder}: {str(e)[:160]}")
    print("\nThe app's service principal is removed with the app; its grants go with it.")
    dbutils.notebook.exit("uninstalled")

# COMMAND ----------

# MAGIC %md ## 0. Demo data (only when create_demo_data = yes)

# COMMAND ----------

def build_demo():
    """Synthetic bronze -> silver -> gold demo with cross-layer lineage.

    Tries one catalog per layer first; if the workspace can't create catalogs,
    falls back to three schemas inside an existing catalog. Returns the
    catalogs UCViz should cover for it.
    """
    try:
        for cat in DEMO_CATALOGS:
            spark.sql(f"CREATE CATALOG IF NOT EXISTS `{cat}` "
                      "COMMENT 'UCViz demo data (synthetic) — safe to delete'")
        layers = [f"`{c}`.`sales`" for c in DEMO_CATALOGS]
        for sch in layers:
            spark.sql(f"CREATE SCHEMA IF NOT EXISTS {sch}")
        covered = list(DEMO_CATALOGS)
        layout = "catalogs " + ", ".join(DEMO_CATALOGS)
    except Exception as e:
        fallback = CATALOGS[0] if CATALOGS else spark.sql("SELECT current_catalog()").first()[0]
        print(f"Can't create catalogs here ({str(e).splitlines()[0][:120]}) — "
              f"using schemas in catalog '{fallback}' instead.")
        layers = [f"`{fallback}`.`{s}`" for s in DEMO_SCHEMAS]
        for sch in layers:
            spark.sql(f"CREATE SCHEMA IF NOT EXISTS {sch} "
                      "COMMENT 'UCViz demo data (synthetic) — safe to delete'")
        covered = [fallback]
        layout = f"schemas {', '.join(DEMO_SCHEMAS)} in {fallback}"
    B, S, G = layers

    core = [
        f"""CREATE OR REPLACE TABLE {B}.raw_customers COMMENT 'Raw CRM customer extract' AS
        SELECT id AS customer_id,
          element_at(array('Ava','Liam','Noah','Emma','Olivia','Sophia','Mateo','Lucas','Mia','Ethan'), cast(pmod(id,10)+1 AS int)) AS first_name,
          element_at(array('Kim','Patel','Garcia','Chen','Nguyen','Silva','Muller','Haddad','Rossi','Okafor'), cast(pmod(id*7,10)+1 AS int)) AS last_name,
          concat('user', id, '@example.com') AS email,
          concat('+1-555-', lpad(cast(pmod(id*13,10000) AS string),4,'0')) AS phone,
          element_at(array('North','South','East','West','Central'), cast(pmod(id,5)+1 AS int)) AS region
        FROM (SELECT explode(sequence(1,500)) AS id)""",
        f"""CREATE OR REPLACE TABLE {B}.raw_products COMMENT 'Raw product master' AS
        SELECT id AS product_id,
          element_at(array('Flash 1TB','SSD 2TB','Card 256GB','USB 128GB','HDD 8TB'), cast(id AS int)) AS product_name,
          element_at(array('Flash','SSD','Card','USB','HDD'), cast(id AS int)) AS category
        FROM (SELECT explode(sequence(1,5)) AS id)""",
        f"""CREATE OR REPLACE TABLE {B}.raw_orders COMMENT 'Raw order events' AS
        SELECT id AS order_id, cast(pmod(id*13,500)+1 AS int) AS customer_id,
          cast(pmod(id*3,5)+1 AS int) AS product_id,
          date_add(DATE'2026-01-01', cast(pmod(id,300) AS int)) AS order_date,
          round(rand(42)*490+10, 2) AS amount,
          element_at(array('PLACED','SHIPPED','DELIVERED','CANCELLED','RETURNED'), cast(pmod(id,5)+1 AS int)) AS status
        FROM (SELECT explode(sequence(1,2000)) AS id)""",
        f"""CREATE OR REPLACE TABLE {S}.customers COMMENT 'Conformed customers' AS
        SELECT customer_id, initcap(first_name) AS first_name, initcap(last_name) AS last_name,
          lower(email) AS email, phone, region FROM {B}.raw_customers""",
        f"""CREATE OR REPLACE TABLE {S}.products COMMENT 'Conformed products' AS
        SELECT product_id, product_name, category FROM {B}.raw_products""",
        f"""CREATE OR REPLACE TABLE {S}.orders COMMENT 'Valid orders with customer region' AS
        SELECT o.order_id, o.customer_id, o.product_id, o.order_date, o.amount, o.status, c.region
        FROM {B}.raw_orders o JOIN {S}.customers c ON o.customer_id = c.customer_id
        WHERE o.status <> 'CANCELLED'""",
        f"""CREATE OR REPLACE TABLE {G}.customer_360 COMMENT 'One row per customer with lifetime value' AS
        SELECT c.customer_id, c.first_name, c.last_name, c.region,
          count(o.order_id) AS lifetime_orders, round(coalesce(sum(o.amount),0),2) AS lifetime_value
        FROM {S}.customers c LEFT JOIN {S}.orders o ON c.customer_id = o.customer_id
        GROUP BY c.customer_id, c.first_name, c.last_name, c.region""",
        f"""CREATE OR REPLACE TABLE {G}.sales_by_region COMMENT 'Monthly sales by region and category' AS
        SELECT o.region, p.category, date_trunc('MONTH', o.order_date) AS sales_month,
          count(*) AS order_count, round(sum(o.amount),2) AS total_sales
        FROM {S}.orders o JOIN {S}.products p ON o.product_id = p.product_id
        GROUP BY o.region, p.category, date_trunc('MONTH', o.order_date)""",
    ]
    for sql in core:
        spark.sql(sql)
    # Optional extras — skipped quietly if tag policies or permissions refuse them.
    extras = [
        f"ALTER TABLE {S}.customers SET TAGS ('classification'='restricted')",
        f"ALTER TABLE {G}.customer_360 SET TAGS ('classification'='restricted')",
        f"ALTER TABLE {G}.sales_by_region SET TAGS ('classification'='public')",
        f"ALTER TABLE {S}.customers ALTER COLUMN email SET TAGS ('classification'='restricted')",
        f"""CREATE OR REPLACE FUNCTION {S}.mask_email(v STRING)
            RETURN CASE WHEN is_account_group_member('admins') THEN v
                   ELSE regexp_replace(v, '(^.).*(@.*$)', '$1***$2') END""",
        f"ALTER TABLE {S}.customers ALTER COLUMN email SET MASK {S}.mask_email",
        f"GRANT SELECT ON TABLE {G}.sales_by_region TO `account users`",
    ]
    skipped = 0
    for sql in extras:
        try:
            spark.sql(sql)
        except Exception:
            skipped += 1
    step("Demo data", "OK", f"8 tables in {layout}"
         + (f" ({skipped} optional tag/mask/grant statements skipped)" if skipped else ""))
    return covered


if ACTION == "install" and DEMO:
    for cat in build_demo():
        if cat not in CATALOGS:
            CATALOGS.append(cat)

if ACTION == "install" and ALL_CATALOGS and APP_ACCESS != "read_metadata":
    for row in spark.sql("SHOW CATALOGS").collect():
        cat = row[0]
        if cat not in SKIP_CATALOGS and not cat.startswith("__") and cat not in CATALOGS:
            CATALOGS.append(cat)
if ACTION == "install" and not CATALOGS and APP_ACCESS != "read_metadata":
    raise ValueError("No catalogs found to cover. Enter catalog names in 'catalogs', "
                     "or set 'create_demo_data' to yes.")
print(f"Catalogs UCViz will cover: {'all (READ METADATA on the metastore)' if not CATALOGS else CATALOGS}")

# COMMAND ----------

# MAGIC %md ## 1. SQL warehouse

# COMMAND ----------

def pick_warehouse(value):
    whs = list(w.warehouses.list())
    if value:
        for wh in whs:
            if value in (wh.id, wh.name):
                return wh
        raise ValueError(f"No SQL warehouse with name or ID '{value}'. Available: "
                         + ", ".join(f"{x.name} ({x.id})" for x in whs))
    # Prefer a running serverless warehouse, then any serverless, then anything.
    def rank(x):
        running = (x.state.value if x.state else "") == "RUNNING"
        return (not x.enable_serverless_compute, not running, x.name or "")
    if whs:
        return sorted(whs, key=rank)[0]
    raise ValueError("No SQL warehouse found — create one (SQL Warehouses → Create) and re-run.")


wh = pick_warehouse(WAREHOUSE)
step("SQL warehouse", "OK", f"{wh.name} ({wh.id})")

# COMMAND ----------

# MAGIC %md ## 2. Create (or update) the app

# COMMAND ----------

resource = A.AppResource(
    name="sql-warehouse-id",
    description="SQL warehouse UCViz queries system tables through.",
    sql_warehouse=A.AppResourceSqlWarehouse(
        id=wh.id, permission=A.AppResourceSqlWarehouseSqlWarehousePermission.CAN_USE),
)
spec = A.App(
    name=APP_NAME,
    description="Unity Catalog lineage and access visualizer (read-only)",
    resources=[resource],
    # sql: the Admin sign-in check (and viewer mode); genie: show Genie space
    # names the app's service principal can't see, using the user's own access.
    user_api_scopes=["sql", "genie"],
)

try:
    w.apps.get(APP_NAME)
    exists = True
except NotFound:
    exists = False

if exists:
    w.apps.update(APP_NAME, app=spec)
    step("App", "OK", "already existed — warehouse and settings updated")
else:
    print("Creating the app (takes 2–5 minutes the first time)…")
    w.apps.create_and_wait(app=spec)
    step("App", "OK", "created")

app = w.apps.get(APP_NAME)
SP = app.service_principal_client_id
SP_NAME = app.service_principal_name
step("App service principal", "OK", f"{SP_NAME} ({SP})")

BASE_DIR, DEPLOY_DIR, SETTINGS_DIR, SETTINGS_PATH = app_paths(SP)
try:
    w.workspace.mkdirs(SETTINGS_DIR)
except Exception as e:
    raise PermissionError(
        f"Couldn't create {BASE_DIR}, the app's own folder (in its service principal's "
        "home). Run this installer as a workspace admin. Nothing else was changed "
        f"beyond creating/updating the app. Details: {str(e)[:200]}") from e
step("App folder", "OK", f"{BASE_DIR} — belongs to the app's service principal, not a person")

# COMMAND ----------

# MAGIC %md ## 3. Copy the app source and write its configuration

# COMMAND ----------

SKIP_DIRS = {".git", "install", "__pycache__", ".databricks"}

cfg_path = os.path.join(REPO_ROOT, "config", "app_config.yaml")
with open(cfg_path) as f:
    cfg_text = f.read()
cfg = yaml.safe_load(cfg_text) or {}
# "all" leaves the app unfiltered, so catalogs granted to it later show up too.
cfg["catalogs"] = [] if ALL_CATALOGS else CATALOGS
cfg["admin_groups"] = sorted({*(cfg.get("admin_groups") or []), *([ADMIN_GROUP] if ADMIN_GROUP else [])})
cfg["query_identity"] = QUERY_IDENTITY
cfg["settings_path"] = SETTINGS_PATH
cfg.pop("enable_external_source_writes", None)

# Runtime settings: keep what admins saved in the app unless reset_settings=yes.
RUNTIME_KEYS = ("catalogs", "max_hops", "max_graph_tables", "lineage_days",
                "layer_rules", "tag_roles", "high_sensitivity_values")
settings_exist = _exists(SETTINGS_PATH)
# The live settings are wherever the running app reads them from; when that's
# another folder (an earlier version, or another admin's install), bring them here.
carried = None
if PREV_SETTINGS and PREV_SETTINGS != SETTINGS_PATH and not RESET_SETTINGS:
    try:
        carried = w.workspace.download(PREV_SETTINGS).read()
    except Exception as e:
        step("Admin settings", "WARNING", f"couldn't read the current settings at {PREV_SETTINGS} "
             f"({str(e)[:120]}); using {'the saved copy' if settings_exist else 'defaults'}")
w.workspace.mkdirs(SETTINGS_DIR)
if carried is not None:
    w.workspace.upload(SETTINGS_PATH, io.BytesIO(carried), format=ImportFormat.RAW, overwrite=True)
    step("Admin settings", "OK", f"moved from {PREV_SETTINGS} to {SETTINGS_PATH} (kept as saved)")
elif settings_exist and not RESET_SETTINGS:
    step("Admin settings", "OK", f"kept {SETTINGS_PATH} (catalogs etc. as saved in the app; "
         "set reset_settings=yes to replace them)")
elif not settings_exist and PREV_CFG and not PREV_SETTINGS and not RESET_SETTINGS:
    # Upgrading from a version without a settings file: its Admin changes were
    # saved into the deployed config, so start from those values.
    seed = {k: PREV_CFG.get(k, cfg.get(k)) for k in RUNTIME_KEYS}
    body = ("# UCViz runtime settings — written by the installer and the app's Admin page.\n"
            + yaml.safe_dump(seed, sort_keys=False))
    w.workspace.upload(SETTINGS_PATH, io.BytesIO(body.encode()),
                       format=ImportFormat.RAW, overwrite=True)
    step("Admin settings", "OK", f"created {SETTINGS_PATH} from the running app's settings "
         f"(catalogs: {', '.join(seed.get('catalogs') or []) or 'all'})")
else:
    seed = {k: cfg.get(k) for k in RUNTIME_KEYS}
    body = ("# UCViz runtime settings — written by the installer and the app's Admin page.\n"
            + yaml.safe_dump(seed, sort_keys=False))
    w.workspace.upload(SETTINGS_PATH, io.BytesIO(body.encode()),
                       format=ImportFormat.RAW, overwrite=True)
    step("Admin settings", "OK", f"{'reset' if settings_exist else 'created'} {SETTINGS_PATH}")

try:
    w.workspace.delete(DEPLOY_DIR, recursive=True)
except Exception:
    pass  # first install

copied = 0
for root, dirs, files in os.walk(REPO_ROOT):
    dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    rel = os.path.relpath(root, REPO_ROOT)
    target_dir = DEPLOY_DIR if rel == "." else f"{DEPLOY_DIR}/{rel}"
    w.workspace.mkdirs(target_dir)
    for name in files:
        src = os.path.join(root, name)
        if rel == "config" and name == "app_config.yaml":
            data = yaml.safe_dump(cfg, sort_keys=False).encode()
        else:
            with open(src, "rb") as f:
                data = f.read()
        w.workspace.upload(f"{target_dir}/{name}", io.BytesIO(data),
                           format=ImportFormat.RAW, overwrite=True)
        copied += 1

step("Copy app source", "OK", f"{copied} files → {DEPLOY_DIR}")
step("Configuration", "OK", f"admin_groups={cfg['admin_groups']}, query_identity={QUERY_IDENTITY}, "
     f"app_access={APP_ACCESS}")

# Folder access: the folder is in the app SP's own home, so the SP already
# manages it and only workspace admins can open it. The explicit grants below
# make that visible; the admin group gets Can Manage. Nobody else can see it.
from databricks.sdk.service.workspace import (WorkspaceObjectAccessControlRequest,
                                              WorkspaceObjectPermissionLevel)


def _share(folder, level=WorkspaceObjectPermissionLevel.CAN_MANAGE, **who):
    oid = w.workspace.get_status(folder).object_id
    w.workspace.update_permissions(
        workspace_object_type="directories", workspace_object_id=str(oid),
        access_control_list=[WorkspaceObjectAccessControlRequest(
            permission_level=level, **who)])


try:
    _share(SETTINGS_DIR, service_principal_name=SP)
    step("Settings folder access", "OK", f"app SP can save Admin settings in {SETTINGS_DIR}")
except Exception as e:
    step("Settings folder access", "FAILED",
         f"give '{SP_NAME}' Can Manage on {SETTINGS_DIR}, or Admin saves will fail: {str(e)[:160]}")
# Databricks Apps docs: the app's SP needs read access to its source folder.
try:
    _share(DEPLOY_DIR, WorkspaceObjectPermissionLevel.CAN_READ, service_principal_name=SP)
    step("Source folder access", "OK", f"app SP can read {DEPLOY_DIR}")
except Exception as e:
    step("Source folder access", "WARNING",
         f"give '{SP_NAME}' Can Read on {DEPLOY_DIR}: {str(e)[:160]}")
if ADMIN_GROUP:
    try:
        _share(BASE_DIR, group_name=ADMIN_GROUP)
        step("App folder access", "OK", f"{ADMIN_GROUP} can manage {BASE_DIR}; other users can't see it")
    except Exception as e:
        step("App folder access", "WARNING", f"couldn't share {BASE_DIR} with {ADMIN_GROUP}: {str(e)[:160]}")

# COMMAND ----------

# MAGIC %md ## 4. Grants for the app's service principal

# COMMAND ----------

def grant(sql, why, who):
    try:
        spark.sql(sql)
        step(f"GRANT {why}", "OK")
    except Exception as e:
        msg = str(e).split("\n")[0][:160]
        step(f"GRANT {why}", "NEEDS ADMIN", f"{who}: {msg}")
        manual_sql.append((who, sql + ";"))


sp = f"`{SP}`"
SYSTEM_WHO = "account admin or metastore admin"
for sql, why in [
    (f"GRANT USE CATALOG ON CATALOG system TO {sp}", "USE CATALOG system"),
    (f"GRANT USE SCHEMA ON SCHEMA system.access TO {sp}", "USE SCHEMA system.access"),
    (f"GRANT SELECT ON TABLE system.access.table_lineage TO {sp}", "SELECT table_lineage"),
    (f"GRANT SELECT ON TABLE system.access.column_lineage TO {sp}", "SELECT column_lineage"),
    (f"GRANT USE SCHEMA ON SCHEMA system.information_schema TO {sp}", "USE SCHEMA system.information_schema"),
    # Names of the jobs and pipelines that write/read tables (lineage shows IDs only).
    (f"GRANT USE SCHEMA ON SCHEMA system.lakeflow TO {sp}", "USE SCHEMA system.lakeflow"),
    (f"GRANT SELECT ON TABLE system.lakeflow.jobs TO {sp}", "SELECT lakeflow.jobs"),
    (f"GRANT SELECT ON TABLE system.lakeflow.pipelines TO {sp}", "SELECT lakeflow.pipelines"),
]:
    grant(sql, why, SYSTEM_WHO)

if APP_ACCESS == "read_metadata":
    # One read-only grant: every current and future catalog, including
    # everyone's grants, row filters, column masks and ABAC policies. No data
    # access, no USE grants needed.
    grant(f"GRANT READ METADATA ON METASTORE TO {sp}",
          "READ METADATA on the metastore", "metastore admin")
else:
    for cat in CATALOGS:
        grant(f"GRANT BROWSE, USE CATALOG, USE SCHEMA ON CATALOG `{cat}` TO {sp}",
              f"BROWSE/USE on {cat}", f"owner of catalog {cat} or metastore admin")
        if APP_ACCESS == "per_catalog_manage":
            grant(f"GRANT MANAGE ON CATALOG `{cat}` TO {sp}",
                  f"MANAGE on {cat}", f"owner of catalog {cat} or metastore admin")

# COMMAND ----------

# MAGIC %md ## 5. Workspace admin for the service principal (optional)

# COMMAND ----------

if MAKE_ADMIN:
    try:
        sp_obj = next(iter(w.service_principals.list(filter=f'applicationId eq "{SP}"')))
        admins = next(iter(w.groups.list(filter='displayName eq "admins"')))
        w.groups.patch(
            admins.id,
            operations=[iam.Patch(op=iam.PatchOp.ADD, value={"members": [{"value": sp_obj.id}]})],
            schemas=[iam.PatchSchema.URN_IETF_PARAMS_SCIM_API_MESSAGES_2_0_PATCH_OP],
        )
        step("Add app SP to workspace admins", "OK")
    except Exception as e:
        step("Add app SP to workspace admins", "NEEDS ADMIN",
             f"a workspace admin must add '{SP_NAME}' to the admins group: {str(e)[:160]}")
else:
    step("Add app SP to workspace admins", "SKIPPED",
         "Principal Access will show users' direct access only")

# COMMAND ----------

# MAGIC %md ## 6. Deploy

# COMMAND ----------

if (w.apps.get(APP_NAME).compute_status.state.value or "") not in ("ACTIVE",):
    print("Starting app compute…")
    w.apps.start_and_wait(APP_NAME)

print("Deploying (1–3 minutes)…")
dep = w.apps.deploy_and_wait(APP_NAME, app_deployment=A.AppDeployment(source_code_path=DEPLOY_DIR))
state = dep.status.state.value if dep.status and dep.status.state else "UNKNOWN"
step("Deploy", "OK" if state == "SUCCEEDED" else "FAILED",
     (dep.status.message or "") if dep.status else "")

# Remove the folders earlier versions used (/Workspace/Shared, or a person's
# home), now that the app runs from its own folder.
if state == "SUCCEEDED":
    for d in old_app_dirs():
        if d.startswith(BASE_DIR) or BASE_DIR.startswith(d):
            continue
        try:
            w.workspace.delete(d, recursive=True)
            step("Remove old app folder", "OK", d)
        except Exception as e:
            step("Remove old app folder", "WARNING", f"{d}: {str(e)[:160]} — delete it by hand")

# COMMAND ----------

# MAGIC %md ## 7. Who can use the app

# COMMAND ----------

# Managed by the admin group, not by whoever ran the installer (workspace
# admins can always manage apps). Nobody is removed: this only adds entries.
acl = []
# Each entry is a group name or a user's email (contains "@").
for who in [u.strip() for u in USERS_GROUP.split(",") if u.strip()]:
    key = "user_name" if "@" in who else "group_name"
    acl.append(A.AppAccessControlRequest(**{key: who},
                                         permission_level=A.AppPermissionLevel.CAN_USE))
if ADMIN_GROUP:
    acl.append(A.AppAccessControlRequest(group_name=ADMIN_GROUP,
                                         permission_level=A.AppPermissionLevel.CAN_MANAGE))
if not acl:
    step("App permissions", "SKIPPED", "no admin group or users given; existing access unchanged "
         "(workspace admins can always manage the app)")
else:
    try:
        w.apps.update_permissions(APP_NAME, access_control_list=acl)
        step("App permissions", "OK",
             ", ".join(f"{a.group_name or a.user_name}={a.permission_level.value}" for a in acl))
    except Exception as e:
        step("App permissions", "FAILED", str(e)[:200])

# COMMAND ----------

# MAGIC %md ## Summary

# COMMAND ----------

app = w.apps.get(APP_NAME)
rows = "".join(
    f"<tr><td>{s}</td><td style='color:{ {'OK':'#00a972','SKIPPED':'#8892b0','WARNING':'#d97706'}.get(st,'#ff3621') };font-weight:600'>{st}</td><td>{d}</td></tr>"
    for s, st, d in results)
todo = ""
if manual_sql:
    by_who = {}
    for who, sql in manual_sql:
        by_who.setdefault(who, []).append(sql)
    todo = "<h3>Still to do — send this SQL to the right person</h3>" + "".join(
        f"<p><b>{who}</b> runs:</p><pre>{chr(10).join(sqls)}</pre>" for who, sqls in by_who.items())
    todo += ("<p>Then re-run this notebook (or just reload the app). If <b>Admin → "
             "Connection Test</b> in the app already shows <b>Granted</b> for every "
             "line, the access is already covered (for example by a grant to "
             "<code>account users</code>) and you can ignore these.</p>")
obo_hint = ("<p><b>On-behalf-of-user mode:</b> queries run as each signed-in user, so each "
            "user sees only the grants and objects their own permissions allow. For lineage history "
            "each user also needs <code>SELECT</code> on <code>system.access.table_lineage</code> "
            "(and <code>USE</code> on <code>system</code> / <code>system.access</code>); without it "
            "lineage falls back to the real-time API.</p>") if QUERY_IDENTITY == "viewer" else ""
optional_sql = "\n".join([
    f"GRANT USE SCHEMA ON SCHEMA system.data_classification TO {sp};",
    f"GRANT SELECT ON TABLE system.data_classification.results TO {sp};",
    f"GRANT USE SCHEMA ON SCHEMA system.data_quality_monitoring TO {sp};",
    f"GRANT SELECT ON TABLE system.data_quality_monitoring.table_results TO {sp};",
    f"GRANT USE SCHEMA ON SCHEMA system.storage TO {sp};",
    f"GRANT SELECT ON TABLE system.storage.table_metrics_history TO {sp};",
])
optional_hint = ("<h3>Optional — extra Table Health signals</h3><p>An account admin can run "
                 "these to let Table Health use Databricks Data Classification results (instead "
                 "of column names), data-quality anomaly results, and table sizes. Not run "
                 "automatically: the classification and data-quality tables hold sample data "
                 "values (UCViz never reads them), so agree it with your security team first.</p>"
                 f"<pre>{optional_sql}</pre>")
demo_hint = ("<p><b>Demo data:</b> in the app pick catalog <code>ucviz_demo_gold</code> (or the "
             "<code>ucviz_demo_gold</code> schema) → <code>customer_360</code>. Lineage can take a few "
             "minutes to appear the first time.</p>") if DEMO else ""
displayHTML(f"""
<h2>UCViz: {'ready' if not manual_sql else 'installed — a few grants still needed'}</h2>
{obo_hint}
{demo_hint}
<p><b>Open the app:</b> <a href="{app.url}" target="_blank">{app.url}</a></p>
<p>First check: in the app, <b>Settings → Admin → Connection Test</b> — every line should say <b>Granted</b>.
Users: <b>Help → User Guide</b> in the app.</p>
{todo}
{optional_hint}
<h3>What was done</h3>
<table border="1" cellpadding="6" style="border-collapse:collapse">
<tr><th>Step</th><th>Status</th><th>Detail</th></tr>{rows}</table>
""")
