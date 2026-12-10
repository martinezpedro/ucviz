# Installing UCViz

There are two ways to install. **Use the Quick install** unless you prefer the
command line. Both end in the same app. What the app does and how to use it is
in the in-app **Help → User Guide** (source: `docs/USER_GUIDE.md`).

## Quick install — from a notebook, no CLI (about 15 minutes)

**You need:** to be a **workspace admin**, and a **metastore admin** to run
one read-only grant (the installer prints it if you aren't one). Section 0
below explains every prerequisite in detail.

1. **Import the code.** In the workspace: **Workspace → Create → Git folder**
   → *Git repository URL* `https://github.com/martinezpedro/ucviz` → **Create
   Git folder**.
2. **Open the installer.** In the new folder open **`install/UCViz_Installer`**
   and attach **Serverless** compute (or any Unity Catalog compute).
3. **Fill in the boxes** at the top of the notebook (click **Run all** once if
   they don't show yet):
   - **Catalogs** — what the app shows at first: `all` (the default) shows
     every catalog the app can see, including catalogs created later; or list
     them, e.g. `bronze_cat, silver_cat, gold_cat`. You can change this later
     in the app (**Admin → Catalog Access**) without reinstalling
   - **Admin group** — who can open UCViz's Admin page
   - **Users** — who can use the app: a group, or one or more user emails
     (comma-separated)
   - **SQL warehouse** — name or ID (empty = first serverless warehouse)
   - **Create demo data** — `yes` only for a test workspace: builds a small
     synthetic bronze → silver → gold demo so you can see UCViz working
     before pointing it at real data
   - **Queries run as** — `app` (default): the app's service principal reads
     everything, so all users see the same full picture. `viewer`
     (on-behalf-of-user): each user sees only what their own permissions
     allow (set *App access* to `per_catalog`)
   - leave the rest as they are
4. **Click Run all.** It creates the app, binds the warehouse, writes the
   configuration and the Admin settings file, grants the app read-only
   metadata access (`READ METADATA` on the metastore), deploys, and sets who
   can use it. First run: 5–10 minutes.
5. **Read the summary** at the bottom: the app URL, what was done, and — if
   your account couldn't make some grants (READ METADATA and the
   `system.access` grants need a metastore admin) — the exact SQL to send to
   that person. Once they've run it, open the app.

**Check it works:** open the app → **Settings → Admin → Connection Test** —
every line should say **Granted**.

**Update later:** in the Git folder click **Pull** (top right), then open the
installer and **Run all** again. Settings saved in the app's Admin page
(catalogs, limits, layer rules, tag roles) are kept. **Remove:** set *Action*
to `uninstall` and **Run all**.

Before running it, agree with your security team that the app's service
principal may hold `READ METADATA` on the metastore (see 0.4): read-only, no
data access, and it can't change anything. Making the service principal a
workspace admin is optional and off by default.

---

# Manual install — step by step (CLI)

This route does the same as the Quick install, by hand. Allow about 45
minutes, most of it waiting for the right people to run a few grants. If
something doesn't work, jump to [Troubleshooting](#troubleshooting) at the end.

---

## 0. Before you start — prerequisites

### 0.1 Platform

| Requirement | How to check |
|---|---|
| A Databricks workspace with **Unity Catalog** enabled | Catalog Explorer opens and shows catalogs. |
| **Databricks Apps** enabled on the workspace | The left menu shows **Compute → Apps** (or **+ New → App**). |
| A **SQL warehouse** (Serverless or Pro) UCViz can use | **SQL Warehouses** lists at least one warehouse. Note its **ID** (warehouse → *Connection details* → the last part of the HTTP path). |
| The **`system.access`** system schema enabled | An account admin can confirm under *Account console → System tables*, or run `SELECT 1 FROM system.access.table_lineage LIMIT 1`. |
| Lineage capture (on by default in Unity Catalog) | Catalog Explorer → any table → **Lineage** tab shows something. |

### 0.2 People you need

Some steps need elevated rights. Line these people up first:

| Who | Needed for |
|---|---|
| **Workspace admin** | Creating the app, setting app permissions (step 8), and optionally adding its service principal to the workspace `admins` group (step 6). |
| **Metastore admin** (or account admin) | Granting the app read access to `system.access` and `READ METADATA` on the metastore (step 5). |
| **Your security team** | Signing off that the app's service principal holds `READ METADATA` on the metastore, and (optional) is a workspace admin (see 0.4). |

### 0.3 On your computer

| Tool | Version | Install |
|---|---|---|
| **Databricks CLI** | v0.230 or later (tested with v1.20) | `brew install databricks/tap/databricks` (macOS), or see the Databricks CLI install docs. Check with `databricks --version`. |
| **git** | any recent | `git --version` |

You don't need Python locally. The app installs its own dependencies when it
is deployed.

### 0.4 Decisions to make up front

1. **App name.** This guide uses `ucviz`. The app URL becomes
   `https://ucviz-<workspace-id>.<region>.azuredatabricksapps.com` (Azure) or
   similar on other clouds.
2. **Which catalogs UCViz should show** (for example your bronze, silver and
   gold catalogs), or all of them. Admins can change this later in the app.
3. **Who may use the app.** Pick or create one group (for example
   `ucviz-users`). Everyone in it sees who-has-access-to-what for the covered
   catalogs, so keep it to people who should see that.
4. **Who administers UCViz** (can open the Admin page). Pick a group, for
   example `ucviz-admins`.
5. **Security sign-off** on the app's service principal holding:
   - `READ METADATA` on the metastore — needed to *see* other principals'
     grants, owners, tags, masks and policies in every catalog, including ones
     created later. It is read-only: no data access, no grant/revoke, no
     changes. (The older setup used `MANAGE` per catalog, which can also grant,
     revoke and drop; it's no longer needed.)
   - **Workspace admin** (optional) — needed to read users' group memberships
     (Principal Access → "Include access through group membership"). Without
     it the app still works but shows users' direct access only.

---

## 1. Get the code

```bash
git clone https://github.com/martinezpedro/ucviz.git
cd ucviz
```

(If you received the code as a zip or in your own repository, use that copy
instead.) The repository contains no workspace-specific settings — no
workspace URLs, IDs, catalogs or users. Everything specific to your
environment is set in steps 2–8.

The folder is the app. Everything under it is uploaded to the workspace in
step 7.

## 2. Configure the app

Edit `config/app_config.yaml`. At minimum set these two keys:

```yaml
# Catalogs UCViz may show. Leave empty only if the app should show every
# catalog its service principal can see.
catalogs:
  - <bronze_catalog>
  - <silver_catalog>
  - <gold_catalog>

# Groups allowed into the Admin page (workspace or account groups).
admin_groups:
  - ucviz-admins
```

Leave `query_identity: app` (the default). Everything else can stay as is and
can be tuned later in the Admin page — see "Configuration reference" at the end.

If your tables follow a naming convention that doesn't contain
`bronze`/`silver`/`gold`, also adjust `layer_rules` so the graph colors layers
correctly (the first rule whose text appears in `catalog.schema.table` wins).

## 3. Log the CLI in to your workspace

```bash
databricks auth login --host https://<your-workspace-url> --profile ucviz
```

A browser window opens; sign in. Check it worked:

```bash
databricks current-user me -p ucviz
```

All commands below use `-p ucviz`.

## 4. Create the app

### Option A — CLI (recommended)

Replace `<warehouse-id>` with the warehouse ID from 0.1:

```bash
databricks apps create --no-compute -p ucviz --json '{
  "name": "ucviz",
  "description": "Unity Catalog lineage and access visualizer (read-only)",
  "resources": [
    {
      "name": "sql-warehouse-id",
      "description": "SQL warehouse UCViz queries system tables through.",
      "sql_warehouse": { "id": "<warehouse-id>", "permission": "CAN_USE" }
    }
  ],
  "user_api_scopes": ["sql", "genie"]
}'
```

### Option B — UI

1. **Compute → Apps → Create app → Create a custom app**. Name: `ucviz`.
2. **Configure → App resources → Add resource → SQL warehouse**. Pick the
   warehouse, permission **Can use**, and set the resource key to exactly
   **`sql-warehouse-id`** (the app reads it by that name).
3. **User authorization → Add scope → `sql`**.
4. Create the app. Don't deploy yet.

### Get the app's service principal

Creating the app also creates a service principal for it. You need its
**application ID** for the grants:

```bash
databricks apps get ucviz -p ucviz -o json | grep service_principal
```

Note `service_principal_client_id` (a UUID) — referred to below as
`<app-sp>` — and `service_principal_name` (for example `app-xxxx ucviz`).

## 5. Grant the app read access

Run these in a SQL editor (or notebook) attached to any SQL warehouse. Always
quote the application ID with backticks.

### 5.1 System tables — metastore admin (or account admin)

```sql
GRANT USE CATALOG ON CATALOG system TO `<app-sp>`;
GRANT USE SCHEMA  ON SCHEMA  system.access TO `<app-sp>`;
GRANT SELECT ON TABLE system.access.table_lineage  TO `<app-sp>`;
GRANT SELECT ON TABLE system.access.column_lineage TO `<app-sp>`;
GRANT USE SCHEMA  ON SCHEMA  system.information_schema TO `<app-sp>`;
-- names of the jobs and pipelines shown as table writers/readers
GRANT USE SCHEMA  ON SCHEMA  system.lakeflow TO `<app-sp>`;
GRANT SELECT ON TABLE system.lakeflow.jobs      TO `<app-sp>`;
GRANT SELECT ON TABLE system.lakeflow.pipelines TO `<app-sp>`;
```

### 5.2 Metadata for every catalog — metastore admin

```sql
GRANT READ METADATA ON METASTORE TO `<app-sp>`;
```

- One grant covers every current and future catalog: names, columns, tags,
  owners, **everyone's grants**, row filters, column masks and ABAC policies.
  No `USE CATALOG` / `USE SCHEMA` needed. UCViz never reads table contents.
- It is read-only: it can't grant, revoke, drop or change anything, and it
  gives no access to data.
- If you'd rather limit the app to some catalogs, grant
  `READ METADATA ON CATALOG <catalog>` per catalog instead (new catalogs then
  need their own grant).

### 5.3 Workspace-catalog bindings (only if you use them)

If a covered catalog is bound to specific workspaces, bind it (read-only is
enough) to the workspace that hosts the app: Catalog Explorer → catalog →
**Workspaces** tab. Unbound catalogs don't appear in UCViz.

## 6. Make the app's service principal a workspace admin

Optional. Needed only so Principal Access can read users' group memberships
(decision 0.4.5). As a workspace admin:

1. **Settings → Identity and access → Groups → `admins`**.
2. **Add members** → search for the app's `service_principal_name`
   (from step 4) → **Add**.

CLI alternative (replace both IDs):

```bash
# admins group ID
databricks api get "/api/2.0/preview/scim/v2/Groups?filter=displayName%20eq%20%22admins%22&attributes=id" -p ucviz
# the SP's workspace SCIM ID (not the application ID)
databricks api get "/api/2.0/preview/scim/v2/ServicePrincipals?filter=applicationId%20eq%20%22<app-sp>%22&attributes=id" -p ucviz
databricks api patch "/api/2.0/preview/scim/v2/Groups/<admins-group-id>" -p ucviz --json '{
  "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
  "Operations": [{"op": "add", "value": {"members": [{"value": "<sp-scim-id>"}]}}]
}'
```

Skip this step if security doesn't approve; the app works without it (users'
group access just isn't folded in).

## 7. Upload and deploy

From the repo folder:

```bash
# upload the source (re-run after every change)
databricks sync . /Workspace/Users/<your-email>/ucviz -p ucviz --full

# deploy it
databricks apps deploy ucviz \
  --source-code-path /Workspace/Users/<your-email>/ucviz -p ucviz
```

The deploy takes 1–3 minutes the first time (it installs the Python packages
from `requirements.txt`). It should end with `"state": "SUCCEEDED"`. Get the
URL:

```bash
databricks apps get ucviz -p ucviz -o json | grep '"url"'
```

## 8. Give your users access

```bash
databricks apps update-permissions ucviz -p ucviz --json '{
  "access_control_list": [
    {"group_name": "ucviz-users",  "permission_level": "CAN_USE"},
    {"group_name": "ucviz-admins", "permission_level": "CAN_MANAGE"}
  ]
}'
```

Or in the UI: **Apps → ucviz → Permissions**. Users don't need any data
grants of their own — the app reads metadata as its service principal.

## 9. Verify (5 minutes)

1. Open the app URL. Approve the sign-in/consent prompt the first time.
2. **Settings → Admin** (as a member of an `admin_groups` group) →
   **Connection Test → Run connection test**. Every line must say **Granted**.
3. **Explore → Lineage & Access** → pick a Gold table in a covered catalog.
   The **Lineage** tab should trace back to Silver and Bronze, with a
   "Catalogs in this lineage" legend when the layers are in different catalogs.
4. **Access** tab: you should see grants for groups other than the app itself.
   If you only see owners and the app, `READ METADATA` (step 5.2) is missing.
   **Settings → Admin → Catalog Access → Access Check** shows it per catalog.
5. **Explore → Principal Access** → pick a user → with "Include access through
   group membership" ticked you should see "Including groups: …". If it says
   memberships can't be read, step 6 is missing.
6. **Help → User Guide** opens.

## 10. Updating, rolling back, removing

- **Update:** `git pull`, re-run both commands in step 7. Users keep their URL.
- **Config change:** catalogs, limits, layer rules and tag roles are changed in
  the app (**Settings → Admin**) and saved to the settings file — see
  "Admin settings file" below. Deploy-time keys (`admin_groups`,
  `query_identity`) are edited in `config/app_config.yaml`, then step 7.
- **Roll back:** check out the previous commit and re-run step 7, or redeploy
  an earlier deployment from **Apps → ucviz → Deployments**.
- **Stop / remove:** `databricks apps stop ucviz -p ucviz` /
  `databricks apps delete ucviz -p ucviz`. Then revoke the grants from step 5,
  remove the service principal from `admins` if you added it, and delete the
  settings folder.

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Deploy fails: "DATABRICKS_WAREHOUSE_ID is not set" | The warehouse resource isn't named `sql-warehouse-id` | Step 4 — rename the resource key. |
| App shows "App Not Available" | App is stopped or still starting | `databricks apps start ucviz -p ucviz`; check `databricks apps logs ucviz -p ucviz`. |
| Catalog dropdown is empty | No visibility, or the catalog list names catalogs the app can't see | Step 5.2 grant; **Admin → Catalog Access**; step 5.3 bindings. |
| A catalog lists no schemas | The app can't read it, or it isn't bound to this workspace | The sidebar message says which; **Admin → Access Check**. |
| Admin page: "Could not save" | Settings folder missing or the app SP has no Can Manage on it | Re-run the installer, or see "Admin settings file". |
| Connection Test: `system.access.*` not granted | Step 5.1 not done | Ask an account/metastore admin to run 5.1. |
| Lineage shows a warning that the system table couldn't be read | Same as above | Step 5.1. |
| Access tab only shows owners + the app | No `READ METADATA` | Step 5.2. |
| Principal Access: "No group memberships could be read" | SP isn't a workspace admin | Step 6. |
| Admin page: "You are not a UCViz administrator" | Your group isn't in `admin_groups`, or the app lost its `sql` user scope | Step 2 (`admin_groups`), step 4 (user authorization `sql`), redeploy. |
| Sidebar shows plain file names instead of Explore / Settings / Help | A `pages/` folder exists in the uploaded source | Page files must live in `views/`; delete any `pages/` folder from the workspace copy and redeploy. |
| Changes in grants/tags don't show | Cache | Wait ~5 minutes and reload. |
| First load of a table takes 20–45 s | Normal on large metastores | Cached for 5 minutes afterwards. |

Logs: `databricks apps logs ucviz -p ucviz` (add `--tail-lines 200` for more).

---

## Configuration reference (`config/app_config.yaml`)

| Key | Default | Purpose |
|---|---|---|
| `catalogs` | `[]` | Catalogs UCViz shows. Empty = all the SP can see. Set in the Admin page. |
| `admin_groups` | `account admins`, `metastore_admins`, `admins` | Groups allowed into the Admin page. |
| `query_identity` | `app` | `app` = the service principal runs all queries. `viewer` = queries run as the signed-in user (each user then needs their own grants). |
| `max_hops` | `5` | Default lineage depth (1–10 in the sidebar). |
| `max_graph_tables` | `50` | Above this, a whole schema/catalog pick must be narrowed first. |
| `lineage_days` | `90` | Lookback for lineage, read checks and column lineage (30–395). |
| `layer_rules` | bronze/silver/gold/… | Name substring → layer, first match wins. |
| `tag_roles` | domain / sensitivity / abac keys | Which tag keys color as which role. |
| `high_sensitivity_values` | `pii, high, restricted, …` | Tag values shown in red. |
| `settings_path` | `""` | Workspace file for Admin-page settings (the Quick install sets `/Workspace/Users/<app-sp-id>/ucviz/settings/settings.yaml`). Empty = Admin saves are off. |

### Admin settings file

The Admin page saves `catalogs`, `max_hops`, `max_graph_tables`, `lineage_days`,
`layer_rules`, `tag_roles` and `high_sensitivity_values` to the file in
`settings_path`, as the app's service principal. Values there override
`config/app_config.yaml`. The file lives outside the deployed source, so it
survives restarts, redeploys and installer re-runs (the installer only writes
it on the first install, or when *reset_settings* = `yes`).

Where the installer puts things: the deployed source in
`/Workspace/Users/<app-sp-id>/ucviz/app` and the settings file in
`/Workspace/Users/<app-sp-id>/ucviz/settings`, the home folder of the **app's own
service principal**. Nothing depends on the person who runs the installer: if
they leave, the app and its settings are unaffected, and the folder goes away
only when the app is uninstalled. Only the app, workspace admins and the admin
group (Can Manage) can open it. Nothing goes under `/Workspace/Shared`, where
every workspace user can edit everything. This follows Databricks' guidance to
use service principals, not users, for production deployments. Writing to the
app's home needs the installer to be run by a **workspace admin**. The app is
managed by the admin group, not by whoever ran the installer.
Earlier versions used `/Workspace/Shared/<app>_app` and
`/Workspace/Shared/<app>_settings`, or `.ucviz/<app>/` in the installer's home;
the installer moves the settings and deletes those folders after a successful
deploy. Versions without a settings
file kept the Admin page's catalogs and limits in the deployed config; the first
upgrade starts the settings file from those values, not from the installer boxes.

For a manual install: as a workspace admin, create
`/Workspace/Users/<app-sp-id>/ucviz/settings` (the app's service principal
already manages its own home), and set `settings_path` to
`<that folder>/settings.yaml` before step 7.

## What gets installed

- One **Databricks App** (`ucviz`) and its auto-created **service principal**.
- No tables, jobs, pipelines or clusters. Queries run on the SQL warehouse you
  bound in step 4 and are billed as normal warehouse usage.
- Optional, for demos only: `scripts/seed_cross_catalog_demo.py` creates
  synthetic bronze/silver/gold demo tables — don't run it in production.
