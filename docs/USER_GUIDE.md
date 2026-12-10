# UCViz User Guide

This guide is rendered inside the app (Help → User Guide) and lives in the repo
at `docs/USER_GUIDE.md`. Each `##` section below becomes a tab; each `###`
question under "Q&A" becomes an expandable entry.

## Overview

**UCViz (Unity Catalog Visualizer)** answers two questions about your data in
Unity Catalog:

1. **Where does this data come from?** Pick a table (for example a Gold data
   product) and UCViz traces its lineage back through Silver and Bronze to the
   original sources — even when each layer lives in a different catalog.
2. **Who can reach it?** For every table in that lineage, UCViz shows which
   users, groups and service principals have access, whether the access is
   granted directly or inherited from the schema or catalog, and who owns it.

It also works the other way round: pick a **principal** and see every catalog,
schema and table it can reach.

On top of that, it flags governance gaps per table — sensitive-looking columns
that aren't classified or masked, tables with no tags, no owner or no
description, and broad grants such as `account users`.

**What UCViz is**

- **Read-only.** It reads metadata only. It never reads table contents, and it
  never grants, revokes, alters or drops anything.
- **A view over what Unity Catalog already records** — lineage, grants, tags,
  masks, row filters and column names. It doesn't copy data or create tables.

**What UCViz is not**

- Not a place to change permissions. When it suggests a fix (for example a
  `REVOKE` or `ALTER TABLE ... SET TAGS`), it shows the SQL for you to review
  and run yourself through your normal change process.
- Not a data-quality or PII-detection engine. The sensitive-data check looks at
  **column names**, not values (see Limitations).

**Quick start (2 minutes)**

1. Open **Lineage & Access** (left navigation).
2. In the sidebar, pick a **Catalog**, a **Schema** and a **Table**. If you
   don't know which catalog the table is in, pick **★ All catalogs** and type
   part of the table name.
3. The **Lineage** tab draws the graph. Click a table to focus every other tab
   on it.
4. Open **Access** to see who can reach each table, and **Table Health** for
   governance findings.
5. To go from a person or group to their data, open **Principal Access**.

## How it works

### What's underneath

UCViz is a **Databricks App** (a small Python/Streamlit web app hosted inside
your Databricks workspace). It has no database of its own. Every screen is
built live from Unity Catalog metadata through a **SQL warehouse**, plus the
Unity Catalog **lineage API**.

```
Your browser ──► UCViz (Databricks App) ──► SQL warehouse ──► Unity Catalog system tables
                                         └─► Unity Catalog lineage API
```

### Which identity reads the metadata

- By default every query runs as the **app's service principal** (a dedicated
  identity created for the app). That's why you don't need personal grants on
  system tables to use UCViz — and why **everyone who can open the app sees the
  same results**: whatever the service principal can see.
- Access to the app itself is controlled by your administrators (who has
  *Can Use* on the app). Treat the app as a governance tool for the people who
  are allowed to see who-has-access-to-what.
- The **Admin** page checks *your own* group membership before it opens.

### Where each piece of information comes from

| What you see | Source |
|---|---|
| Lineage graph (Full trace) | `system.access.table_lineage` (last 90 days), topped up by the real-time lineage API for the table you picked, plus registered external lineage |
| Lineage graph (Step-by-step) | `system.access.table_lineage` per node, the real-time lineage API for the starting table, plus registered external lineage |
| Who has access, owners | `information_schema` privilege views (`catalog_privileges`, `schema_privileges`, `table_privileges`) and owner columns of `catalogs`, `schemata`, `tables` |
| Tags, masks, row filters | `information_schema` `table_tags`, `column_tags`, `column_masks`, `row_filters` |
| ABAC policies (tag-based masks and row filters) | `information_schema.abac_policy_definitions`, matched against column and table tags |
| Sensitive-column checks (Table Health) | Databricks Data Classification results if the app can read them, otherwise column names from `information_schema.columns` |
| Data quality, reads, size (Table Health) | `system.data_quality_monitoring.table_results`, `system.access.table_lineage`, `system.storage.table_metrics_history` — each only if readable |
| Who wrote each lineage hop; column lineage | `entity_metadata` in `system.access.table_lineage`; `system.access.column_lineage` |
| User / group / service principal labels | the workspace identity directory (SCIM) |

### How the lineage trace works

- **Full trace (cross-catalog)** starts at the table you picked and walks one
  hop at a time — upstream (where the data came from) and, if selected,
  downstream (what is built from it). Each hop looks up every table on the
  current frontier, across **all catalogs**, until there are no more parents,
  the **Max Lineage Hops** limit is reached, or the graph hits 300 tables. A
  table is never expanded twice, so circular lineage can't loop forever.
- **Step-by-step** shows the table and its direct neighbours. Nodes marked
  **＋** have more lineage; click one to reveal its next hop.
- **Why the real-time API is used sparingly.** Databricks limits the real-time
  lineage API to about 300 calls per hour for the whole account, shared with
  everything else that calls it. UCViz uses it only for the table you picked;
  the rest of the graph comes from the system table. If the limit is reached,
  a message says so and the graph uses the system table only.

### How fresh is it

- Lineage written in the **last 90 days** is included. Lineage in
  `system.access.table_lineage` can take **up to about an hour** to appear
  after a table is written; the real-time API (used for the table you picked)
  usually shows it within minutes.
- Grants, tags and owners are read live, then **cached for 5 minutes**. The
  list of catalogs and schemas is cached for 10 minutes, and the identity
  directory for 1 hour. If you just changed a grant, wait a few minutes or
  reload later.

## Using the app

### Navigation

- **Explore → Lineage & Access** — start from a table.
- **Explore → Principal Access** — start from a user, group or service principal.
- **Settings → Admin** — configuration (UCViz administrators only).
- **Help → User Guide** — this guide.

### Lineage & Access — sidebar controls

| Control | What it does |
|---|---|
| **Catalog** | Pick a catalog, or **★ All catalogs** to search for a table anywhere. Switching to ★ All catalogs keeps the table you had open. |
| **Schema** | Pick a schema, or **★ All schemas** to work across the whole catalog. A new catalog starts on its first schema that has tables (empty ones such as `default` are skipped). |
| **Table** | Pick one table, or **★ All tables in this schema / catalog** to graph the whole scope (a whole scope always traces upstream only). With ★ All catalogs, type part of a name in **Find a table**, then pick a match (up to 200 matches are listed). |
| **Lineage** | **Full trace (cross-catalog)** or **Step-by-step**. |
| **Direction** (Full trace only) | **Upstream + downstream** or **Upstream only**. |
| **Max Lineage Hops** | How many steps away from the table to trace (1–10, default 5). |
| **Filter by Layer** | Show only Gold, Silver + Gold, etc. in the Access and Tags tabs. |
| **Filter by Group** | Show only rows for one principal in the Access tab. |
| **Multi-select nodes** | When on, each click adds a table to the selection instead of replacing it. |

**Big scopes.** If "All tables" covers more than 50 tables, the graph isn't
drawn straight away. A **Narrow Scope** panel lets you filter by layer, tag
value, group with access, or name (filters combine). You can also tick
**Graph the first 50 anyway**.

**Your view is in the URL.** Catalog, schema, table and the selected node are
kept in the address bar, so a refresh restores the view and you can share the
link with a colleague who has access to the app.

### Lineage & Access — tabs

- **Lineage** — the graph. Fill color = medallion layer; the colored stripe on
  the left of each node = its catalog (see the "Catalogs in this lineage"
  legend). Click a node to select it: it gets a highlighted border, its edges
  animate, and every other tab narrows to it. **Clear** (top right) removes the
  selection. Below the graph, **Lineage Chain** lists every hop as text, with
  the job, pipeline, notebook, dashboard or query that wrote it (linked when
  possible). Under it, **written by** lists what writes the picked table, and
  **read by** lists what reads it — Genie agents, dashboards, apps, jobs and
  notebooks, by name (a name the app isn't allowed to see shows its ID). These
  are workspace objects, not Unity Catalog objects, so they appear in these
  lines rather than as nodes in the graph. Views are never "written": a Genie agent or dashboard querying a
  view shows up under **read by**. With one table selected, **Column lineage**
  shows which upstream columns feed each of its columns. Internal objects that
  Databricks creates behind the scenes (names starting with `__`, such as the
  `__materialization_…` storage tables of materialized views) are never shown:
  lineage passes straight through them, so a materialized view links directly to
  its sources.
- **Access** — one row per principal per table: **Principal** (with a
  user / group / service principal label), **Access Via** (Direct, inherited
  from Schema or Catalog, or Owner), **Privilege** and **Status**.
- **Catalog & Schema Grants** — grants made on the catalog and schema
  themselves (plus their owners), independent of the graph. It's shown even
  when no table is picked, so you can review a schema before looking at
  tables. **Include inherited** also shows catalog grants as they apply to each
  schema; **Filter principal** narrows by name.
- **Table Health** — governance findings for the tables in view, most severe
  first, each with a suggested fix (see "Reading the results").
- **Tags** — table tags, column tags, row-level security (RLS), column masks
  (CLS), and **ABAC** policies: which columns a tag-based policy masks, and
  which tables it row-filters.

The cards at the top summarise the whole scope: hops, tables in the chain,
principals with access, health warnings, distinct tags, tables with RLS,
masked columns, and unclassified sensitive columns.

### Principal Access

The first visit takes a few seconds while UCViz loads the workspace's users,
groups and service principals ("Loading users, groups and service
principals…"); after that it's cached for 10 minutes.

1. Choose a **Type** (All, Groups, Users, Service principals) and pick a
   **Principal**, or type one in **…or type one** (a user's email, a group
   name, or a service principal's application ID).
2. For a user, **Include access through group membership** adds what the
   user's groups were granted. When you look **yourself** up, every group with
   a grant is checked with your own sign-in, so groups inside groups count.
   For other users only their direct groups are followed (the page says so). **Include `account users`** adds the group every
   user belongs to — it's off by default because it usually matches a lot.
3. The top table lists every **catalog** with access, the privileges on the
   catalog itself, and **Via** (direct, or which group).
4. Use **Drill into catalog** → **Drill into schema** to go down to tables.
   **Show inherited table access** switches between all table access and only
   direct grants or ownership.

### Admin (UCViz administrators only)

- **Catalog Access** — which catalogs UCViz shows, default hops, the table
  limit before narrowing is required, and the **lineage lookback** (30–395
  days; default 90) used by lineage, read checks and column lineage. **Save** applies right away for everyone
  and is kept through restarts, updates and installer re-runs — no reinstall.
  Leave the list empty to show every catalog the app can see, including
  catalogs created later. **Access Check** tells you, per catalog, whether the
  app can list its schemas and see everyone's grants, and what to grant if not.
- **Connection Test** — checks that the app can read every system table it
  needs. Run this first when something looks empty.
- **Layer Mapping** — rules that decide which layer a table belongs to (see
  "Reading the results").
- **Tag Definitions** — which tag keys mean domain, sensitivity or ABAC, and
  which values show in red.

## Reading the results

### Layers (node color)

Layers come from **Layer Mapping** rules: the first rule whose text appears in
the table's full name (`catalog.schema.table`) wins. With the default rules, a
name containing `bronze`, `raw` or `landing` is Bronze; `silver` or `curated`
is Silver; `gold` or `semantic` is Gold; `mart` or `consumer` is Consumer;
`external` or `source` is External. Names that match nothing are **Unknown**
(grey). If your naming differs, ask your UCViz administrator to adjust the
rules.

### Access Via

| Value | Meaning |
|---|---|
| **Direct** | Granted on this exact object. |
| **Schema** | Inherited from a grant on the schema. |
| **Catalog** | Inherited from a grant on the catalog. |
| **Metastore** | Inherited from the metastore. |
| **Owner** | The principal owns the table, its schema or its catalog. Owners have full access but don't appear as grants in Unity Catalog. |

### Status

- **Granted** — normal access.
- **Unexpected** — a broad principal (`account users`, `users`, `public`) has
  more than a USE privilege. Usually means "everyone can read this".
- **No Grants** — nobody has access and there is no owner recorded.

### Table Health checks

| Check | Severity | What it means |
|---|---|---|
| Unclassified sensitive data | High | Data Classification (or the column name) says the column is sensitive, but it has no classification tag or mask. |
| Sensitive column not masked | High | The column is classified as sensitive but has no column mask and no ABAC policy masks it. |
| Data quality unhealthy | High | Anomaly detection reports stale (freshness) or incomplete data. |
| Over-permissioned | High | A broad principal has access. |
| No tags / classification | Medium | The table has no tags at all. |
| No owner set | Medium | No accountable owner. |
| No effective access | Medium | No grants and no owner — unreachable. |
| Deprecated but still used | Medium | Tagged `system.certification_status = deprecated`, but tables are still built from it or it was read recently. |
| Large unused table | Medium | No reads recorded in the lookback period and over 10 GB. |
| Missing documentation | Low | The table has no description. |
| No recorded reads | Low | Nothing in Unity Catalog lineage read it in the lookback period (reads from outside Databricks aren't recorded). |
| No access-request destination | Low | Users who find the table can't request access to it. |

Some checks depend on system tables the app may not be allowed to read (data
quality results, table sizes, classification results). When one isn't
readable, the check is skipped — never guessed — and a note under Table Health
says which grant turns it on.

Each finding comes with a suggested SQL statement. **Review it before running
it** — tag names and values must follow your organisation's tag policies.

### Sensitive-column categories

Table Health's sensitive-column checks match column names against these categories: Credential/Secret,
Government ID, Financial, Health (PHI), Email, Phone, Date of Birth, Person
Name, Online Identifier, Postal Address, Geolocation, Demographic. A column is
**Masked** if a column mask is applied, **Classified** if it has a sensitivity
tag, otherwise **Unclassified — review**.

## Limitations

- **Read-only by design.** UCViz suggests fixes; it never applies them.
- **Lineage only covers what Unity Catalog recorded** — writes through
  Databricks (SQL, notebooks, jobs, pipelines) in the last 90 days. Data moved
  by tools outside Databricks, or by file copies that Unity Catalog can't see,
  won't show unless it's registered as external lineage. Views and tables
  created long ago and never rewritten may show no lineage.
- **New lineage can lag** up to about an hour in the system table.
- **Visibility follows the app's identity.** UCViz only shows catalogs,
  schemas, tables and grants the app's service principal can see, and only
  catalogs bound to the workspace where the app runs.
- **Grant visibility needs READ METADATA.** Unity Catalog shows everyone's
  grants only to identities with READ METADATA (or MANAGE, or ownership) on the
  object. Without it, the Access and grants views show only the app's own
  grants and the owners. The installer grants READ METADATA on the metastore,
  which is read-only and covers every catalog.
- **Group membership.** Principal Access can only fold in a user's groups if
  the app can read group membership from the identity directory; otherwise it
  says so and shows the user's direct access. Groups inside groups (nested
  groups) are followed only when you look yourself up.
- **ABAC conditions** are evaluated from the policy's tag conditions
  (`hasTag`, `hasTagValue` with AND / OR / NOT). A policy whose condition can't
  be evaluated is listed as "conditions not evaluated" instead of guessed.
- **Sensitive-data detection is name-based.** It flags `email` or `ssn` columns
  by name; it can't find sensitive data hidden in a column called `notes`, and
  it may flag a column that only looks sensitive. Treat results as a review
  list.
- **Size limits.** Graphs stop at 300 tables; whole-scope graphs ask you to
  narrow above 50 tables; tables show up to 500 rows; Principal Access reads up
  to 5,000 rows per view (a warning appears if that's hit).
- **Speed.** A first trace across catalogs can take 20–45 seconds on a large
  metastore; repeating it within 5 minutes is near-instant. Principal Access for
  a principal with many grants can take up to about 40 seconds.
- **Changes appear after the cache expires** (about 5 minutes for grants and
  tags).
- **Real-time lineage is rate-limited.** Databricks allows about 300
  real-time lineage calls per hour for the whole account. UCViz uses one or two
  per table you pick; past the limit it shows system-table lineage only, which
  can lag by about an hour.

## Q&A

### Does UCViz change anything in Unity Catalog?

No. It only reads metadata. Suggested SQL (GRANT, REVOKE, SET TAGS, SET MASK)
is shown as text for you to review and run yourself.

### Does UCViz read the data inside my tables?

No. It reads metadata only: names, lineage, grants, tags, masks and column
names and types. The sensitive-column check looks at column names, never values.

### Why don't I see a catalog, schema or table I know exists?

The most common reasons:

1. The app's service principal has no visibility on it. The sidebar says so
   and shows the grant to ask for (READ METADATA on the metastore).
2. It isn't in the catalog list in **Admin → Catalog Access**. An
   administrator adds it there and saves — no reinstall.
3. The catalog isn't bound to the workspace where UCViz runs. The sidebar says
   so; a catalog owner or metastore admin adds the binding.
4. It was created in the last few minutes — the catalog and schema lists
   refresh every 10 minutes (immediately after an Admin save).

### Why is the lineage graph just one node?

Unity Catalog has no recorded lineage for that table in the last 90 days.
Typical causes: the table was loaded by a tool outside Databricks, created long
ago and never rewritten, or written in the last hour (try **Step-by-step**,
which checks the real-time API for the table you pick). Also check **Max Lineage Hops** isn't set to 1
and that **Upstream only** isn't hiding consumers you expected.

### Why does a Bronze schema show tables with no arrows?

With **★ All tables in this schema** picked, UCViz traces each table
**upstream only**, and Bronze tables usually have nothing upstream (they're
loaded from files or outside sources). Pick a single Bronze table instead and
keep **Upstream + downstream** on to see the Silver and Gold tables built from
it.

### The Lineage page says "No tables in schema …".

The selected schema is empty (or the app can't see its tables). Pick another
schema in the sidebar. Every new catalog has an empty `default` schema.

### Why does my Gold table stop at Silver instead of going back to Bronze?

Either the Silver table has no recorded upstream lineage, or **Max Lineage
Hops** is lower than the number of steps. Increase the hops. In Step-by-step
mode, click the Silver node (marked ＋) to reveal its next hop.

### Why does a table appear in a different layer color than I expect?

Layers come from name rules (Admin → Layer Mapping). A table called
`sales_summary` in a catalog called `analytics` matches no default rule and
shows as Unknown. Ask your UCViz administrator to add a rule.

### Why does the Access tab only show owners and the app itself?

The app's service principal needs **READ METADATA** (or MANAGE, or ownership)
to see other principals' grants — Unity Catalog hides grants from everyone
else. Ask a metastore admin to run
`` GRANT READ METADATA ON METASTORE TO `<app-sp-application-id>` ``. It's
read-only and covers every catalog. **Admin → Catalog Access → Access Check**
shows whether a catalog's grants are fully visible.

### What's the difference between Direct, Schema and Catalog under "Access Via"?

Direct means the grant is on the table itself. Schema or Catalog means the
principal received the privilege on the parent schema or catalog, and the table
inherits it. To remove inherited access you change the grant on the parent, not
on the table.

### A user has access but they aren't listed in the Access tab. Why?

They probably get it through a group. The Access tab lists grantees exactly as
granted (groups appear as groups). Use **Principal Access** with the user and
**Include access through group membership** to see access via their groups.

### Why does Principal Access say it couldn't read group memberships?

Reading which groups a user belongs to requires extra directory rights for the
app. Without them, Principal Access shows only the user's direct grants. Your
administrator can decide whether to grant those rights.

### Why are some principals shown as long IDs?

Service principals are granted by application ID. UCViz shows the display name
where the directory provides one; otherwise you see the ID.

### What does "Unexpected" mean in the Status column?

A broad principal — `account users`, `users` or `public` — holds more than a
USE privilege on that table, which usually means everyone in the account can
read it. Check whether that's intended.

### Is an "Unclassified sensitive data" finding confirmed PII?

No. It means the column **name** looks like a sensitive category. Review it,
then classify and mask it if it really is sensitive.

### I fixed a grant or added a tag but UCViz still shows the old state.

Results are cached for about 5 minutes. Reload the page after that.

### Why is the first load of a table slow?

UCViz queries lineage hop by hop across catalogs, then reads grants, tags and
columns for every table in the chain. On a large metastore that takes
20–45 seconds the first time; it's cached for 5 minutes afterwards.

### The page says the system lineage table "could not be read".

The app's service principal can't read `system.access.table_lineage`. The graph
still shows real-time lineage for tables the app can see, but cross-catalog
history may be incomplete. Your administrator can run **Admin → Connection
Test** to confirm and grant access. On **Databricks Free Edition** this grant
can't be made (no metastore admin), so this warning is expected there.

### Can I share what I'm looking at?

Yes. Copy the browser URL — it includes the catalog, schema, table and
selected node. The other person needs access to the app.

### Why can't I open the Admin page?

Admin opens only for members of the groups listed in the app's configuration
(`admin_groups`). Ask an existing UCViz administrator to add you or your group.

### How do I add or remove a catalog?

In the app: **Admin → Catalog Access**, pick the catalogs and click **Save
catalog settings**. It applies right away and stays through restarts and
updates — no reinstall. An empty list shows every catalog the app can see, so
new catalogs appear on their own. With the recommended READ METADATA grant the
app can already read every catalog; if it can't, **Access Check** says what to
grant.

### How do I limit which catalogs UCViz shows?

There are two levels:

- **Display filter (Admin page).** List the catalogs in **Admin → Catalog
  Access**. The catalog picker, the all-catalogs search and Principal Access then
  show only those. The lineage graph still follows data into other catalogs (a
  gold table fed from an unlisted bronze catalog still shows that source), and
  the app's service principal can still read the other catalogs' metadata.
- **Hard boundary (grants).** Instead of READ METADATA on the metastore, grant
  `READ METADATA ON CATALOG <catalog>` only on the catalogs the app may see (or
  run the installer with App access = `per_catalog`). The app then can't see
  anything else, but each new catalog needs its own grant.

Catalogs bound to other workspaces only (workspace-catalog binding) are never
visible from this workspace; **Access Check** reports them as not available
here. Note that grants such as BROWSE to `account users` also let the app list
those catalogs.

### Why does Databricks ask me to "allow" UCViz the first time?

The app uses your sign-in for a few things: showing the names of Genie agents
and dashboards you can see, and checking your own group memberships. Databricks
asks each person once per app to allow that. The app stays read-only.

### How do I give more people access to UCViz?

Either add them under **Compute → Apps → ucviz → Permissions** (**Can Use**),
or put the group or emails in the installer's **Users** box and click
**Run all**. The installer replaces the app's permission list with what's in
the box, so keep anyone who already has access in it (comma-separated). A group is easier to maintain than a list of people. Everyone with
access sees who has access to what in the covered catalogs, so keep it to
people who should see that. Users don't need any data grants of their own.

### How do I update UCViz to a newer version?

In the UCViz Git folder click the branch name (`main`) → **Pull**, then open
`install/UCViz_Installer` and click **Run all**. No re-import is needed and the
URL doesn't change.

### Can I try UCViz without pointing it at real data?

Yes. In the installer set **Create demo data** to `yes`. It builds a small
synthetic bronze → silver → gold demo (catalogs `ucviz_demo_bronze`,
`ucviz_demo_silver`, `ucviz_demo_gold`, or three schemas if the workspace
can't create catalogs) with lineage, tags and a mask. Then open
`ucviz_demo_gold` → `sales` → `customer_360`. To remove it, run the installer
with **Action** = `uninstall` and **Create demo data** = `yes`.

### Who do I ask if something is still wrong?

Start with your UCViz administrator — they can run **Admin → Connection
Test**, which shows exactly which system table or catalog the app can't read.
The "For administrators" tab lists what each check needs.

## For administrators

### Before you install (prerequisites)

Check these before you start. The install takes about 15 minutes, plus one
grant from a metastore admin.

**Workspace and platform**

| Requirement | Why |
|---|---|
| Unity Catalog enabled on the workspace | Everything UCViz shows comes from Unity Catalog. |
| Databricks Apps enabled, with **user authorization** available | UCViz runs as a Databricks App and uses the `sql` and `genie` scopes. |
| **Serverless** compute (or a Unity Catalog cluster) to run the installer notebook | The installer is a notebook. |
| A **SQL warehouse** (serverless or pro) | All metadata queries run through it; the installer binds it to the app. |
| System schemas **`system.access`** and **`system.lakeflow`** enabled in the account | Lineage, and job and pipeline names. An account admin enables system schemas. |
| The workspace can reach `github.com` | The installer comes from a Git folder of the public repo. If outbound access is blocked, import the repo as a ZIP instead. |

**People**

| Who | What they do |
|---|---|
| **Workspace admin** | Runs the installer. It must be a workspace admin: the installer creates the app, puts its files in the app's own service principal folder and sets the app's permissions. |
| **Metastore admin** | Runs `GRANT READ METADATA ON METASTORE` and the system-table grants for the app. The installer prints the exact SQL; if the person running it is a metastore admin, it's applied automatically. |
| **Security team** | Signs off that the app's service principal holds READ METADATA, which lets it see everyone's grants (never table data), and agrees who gets Can Use on the app. |

**Decide before you run it**

- **Admin group:** the group that manages the app and can open the Admin page.
  Use a group, not a person, so the app doesn't depend on any one account.
- **Users:** the group (or emails) that get Can Use. Everyone with Can Use sees
  who has access to what in the catalogs the app can read.
- **Catalogs:** `all`, or a list. You can change this later in the Admin page.
- **Optional extras:** the grants that let Table Health use Data
  Classification, data quality results and table sizes (two of those tables hold
  sample data values, so check with your security team), and whether to make
  the app's service principal a workspace admin so Principal Access can follow
  users' group memberships.

### Install, update or remove

UCViz is installed from a notebook, no CLI needed (full steps in `INSTALL.md`
in the repository):

1. **Workspace → Create → Git folder** → `https://github.com/martinezpedro/ucviz`.
2. Open **`install/UCViz_Installer`**, attach **Serverless** compute.
3. Fill in the boxes at the top (click **Run all** once if they don't show):

| Box | What to enter |
|---|---|
| Catalogs | What the app shows at first: `all` (default) = every catalog the app can see, including ones created later, or a comma-separated list. Change it later in **Admin → Catalog Access** without reinstalling. |
| Admin group | Recommended. Group allowed into the Admin page; it also gets Can Manage on the app, so the app is managed by a group rather than a person. Empty = workspace `admins`, `metastore_admins` and `account admins` only. |
| Users | Who may use the app (Can Use): a group, or comma-separated user emails. |
| SQL warehouse | Name or ID; empty = a running serverless warehouse. |
| App name | Default `ucviz`. |
| App access | `read_metadata` (recommended): one `READ METADATA ON METASTORE` grant — read-only, no data access, covers every current and future catalog. `per_catalog`: BROWSE + USE per listed catalog (the app can't see other people's grants). `per_catalog_manage`: the older setup with MANAGE per catalog. |
| Make app SP workspace admin | `no` (default). `yes` lets Principal Access follow users' group memberships; without it, it shows users' direct grants. |
| Reset saved Admin settings | `no` (default) keeps what admins saved in the app. `yes` replaces it with the Catalogs box and the repo defaults. |
| Action | `install` (also updates) or `uninstall`. |
| Create demo data | `yes` only on a test workspace. |
| Queries run as | `app` (default): everything runs as the app's service principal, so every user sees the same full picture. `viewer`: on-behalf-of-user, so grant, tag and table queries run as the signed-in user and show only what they can see; set App access to `per_catalog`. Real-time lineage and group lookups still use the service principal. |

4. Click **Run all**. The summary at the bottom shows the app URL, what was
   done, and the exact SQL for any grant your account couldn't make (READ
   METADATA and the `system.access` grants need a metastore admin).

**Update:** Git folder → **Pull**, then **Run all** again as a workspace
admin, with the same app name — settings saved in the Admin page are kept.
Updating from an older version also moves the app's files into the app's own
folder and removes the old ones. **Change catalogs:** in the app, **Admin → Catalog
Access**. **Remove:** Action = `uninstall`, **Run all**.

**Moving from MANAGE to READ METADATA** (installs before Dec 2026): run the
installer with App access = `read_metadata`, confirm **Admin → Access Check**,
then the catalog owner (or a metastore admin) revokes the old grants on each
catalog the first install covered:

```sql
REVOKE MANAGE ON CATALOG <catalog> FROM `<app-sp-application-id>`;
REVOKE BROWSE, USE CATALOG, USE SCHEMA ON CATALOG <catalog> FROM `<app-sp-application-id>`;
```

Run **Access Check** again afterwards; every catalog should still show Granted.

### What the app needs

Grants for the app's service principal (use its application ID):

```sql
GRANT USE CATALOG ON CATALOG system TO `<app-sp-application-id>`;
GRANT USE SCHEMA  ON SCHEMA  system.access TO `<app-sp-application-id>`;
GRANT SELECT ON TABLE system.access.table_lineage  TO `<app-sp-application-id>`;
GRANT SELECT ON TABLE system.access.column_lineage TO `<app-sp-application-id>`;
GRANT USE SCHEMA  ON SCHEMA  system.information_schema TO `<app-sp-application-id>`;
-- job and pipeline names (read-only):
GRANT USE SCHEMA  ON SCHEMA  system.lakeflow TO `<app-sp-application-id>`;
GRANT SELECT ON TABLE system.lakeflow.jobs      TO `<app-sp-application-id>`;
GRANT SELECT ON TABLE system.lakeflow.pipelines TO `<app-sp-application-id>`;
-- metadata for every current and future catalog (read-only, no data access):
GRANT READ METADATA ON METASTORE TO `<app-sp-application-id>`;
```

- These grants must be made by a metastore admin (or account admin).
- **READ METADATA** lets the app see everyone's grants, owners, tags, row
  filters, column masks and ABAC policies, without being able to change
  anything or read table data. It is not part of ALL PRIVILEGES and must be
  granted explicitly. Databricks recommends it only for trusted principals, so
  grant **Can Use** on the app only to people who should see who has access
  to what.
- The app's source and Admin settings live in the app's own service principal
  home (`/Workspace/Users/<app-sp-id>/ucviz/`), so nothing depends on the person
  who installed it. Only the app, workspace admins and the admin group can open
  it. Run the installer as a workspace admin.
- Bind a SQL warehouse to the app as the resource `sql-warehouse-id`.
- Keep the app's **user authorization** with the `sql` and `genie` scopes
  enabled (`genie` lets UCViz show the names of Genie agents you can see) — the
  Admin page uses it to check the signed-in user's groups.
- Grant **Can Use** on the app only to the people who should see
  who-has-access-to-what.
- Catalogs bound to other workspaces need a binding to the app's workspace to
  appear.

### Configuration (`config/app_config.yaml`)

| Key | Purpose |
|---|---|
| `catalogs` | Catalogs UCViz shows. Empty = every catalog the app can see. Set from **Admin → Catalog Access**. |
| `admin_groups` | Groups allowed into the Admin page. |
| `query_identity` | `app` (default: the service principal runs all queries) or `viewer` (on-behalf-of-user: SQL runs as the signed-in user; set by the installer's *Queries run as* box). |
| `max_hops` | Default lineage depth. |
| `max_graph_tables` | Table count above which a whole-scope pick must be narrowed. |
| `lineage_days` | Lookback in days for lineage, read checks and column lineage. |
| `layer_rules` | Name substring → layer. |
| `tag_roles`, `high_sensitivity_values` | Tag key roles and red values. |
| `settings_path` | Workspace file with the Admin page's saved settings (set by the installer). Its values override this file for `catalogs`, `max_hops`, `max_graph_tables`, `lineage_days`, `layer_rules`, `tag_roles` and `high_sensitivity_values`. |

### Troubleshooting checklist

1. **Admin → Connection Test** — every line should be Granted.
2. Empty pickers → read the message in the sidebar; **Admin → Access Check**
   shows per catalog whether the app can read it (missing READ METADATA, or the
   catalog isn't bound to this workspace).
3. Access tab shows only owners → grant READ METADATA on the metastore.
4. Admin page says settings can't be saved → re-run the installer (it creates
   the settings folder and gives the app access).
5. "System lineage table could not be read" → grant SELECT on
   `system.access.table_lineage`.
6. Admin page refuses an admin → check `admin_groups` and that user
   authorization (`sql` scope) is enabled on the app.

## Glossary

| Term | Meaning |
|---|---|
| **Unity Catalog (UC)** | Databricks' governance layer: catalogs, schemas, tables, permissions, lineage, tags. |
| **Catalog / Schema / Table** | The three-level name of every table: `catalog.schema.table`. |
| **Medallion layers** | Bronze (raw), Silver (cleaned), Gold (business-ready data products). |
| **Lineage** | Which tables a table was built from (upstream) and which are built from it (downstream). |
| **Hop** | One step in lineage, from a table to a direct parent or child. |
| **Principal** | Anyone who can be granted access: a user, a group, or a service principal. |
| **Service principal** | A non-human identity used by applications and jobs. |
| **Grant / Privilege** | A permission such as SELECT, USE CATALOG, USE SCHEMA, MODIFY, MANAGE, READ METADATA. |
| **READ METADATA** | A read-only privilege to see an object's full metadata (grants, owners, masks, filters, policies) without reading its data. Granted on the metastore, it covers every catalog. |
| **Owner** | The principal that owns an object and has full control of it. |
| **Inherited access** | A privilege granted on a catalog or schema that applies to everything inside it. |
| **Tag** | A key/value label on a table or column, e.g. `classification = restricted`. |
| **Column mask (CLS)** | A function that hides or redacts a column's values for some users. |
| **Row filter (RLS)** | A function that hides rows from some users. |
| **System tables** | Read-only tables under the `system` catalog where Databricks records lineage, audit and usage. |
| **information_schema** | Standard views describing objects, grants and tags in each catalog. |
