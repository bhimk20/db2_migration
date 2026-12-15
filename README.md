# DB2 migration

A single-user Streamlit app that inspects migration datasets (ARM ServiceNow, BA-to-Server mapping, RVTools, CMDB-CI-SERVER, Axonius), maps applications to servers, and recommends an Azure Database for PostgreSQL Flexible Server size. It also has a guided "Research & guide" page that teaches the sizing rules.

## Run it

**Team members (no Python needed):** download the zip for your OS from the Releases page (or the Actions run), unzip, and run `DB2Migration` (`.exe` on Windows). A console window opens and so does your browser. Close the console window to stop.
- macOS: first launch may be blocked. Right-click the file, choose Open, then confirm.
- Windows: SmartScreen may warn about an unsigned app. Choose "More info", then "Run anyway".

**From source:**
```bash
./scripts/run.sh          # macOS / Linux: creates .venv on first run, then starts the app
```
```bat
scripts\run.bat           :: Windows: creates .venv on first run, then starts the app
```
Opens at `http://localhost:8501`. Press **Sample data** on the Home page for synthetic data.

**Load your files.** On the Home page, paste the path of a file or a folder into the **Load datasets** box, one path per line. Quotes and `~` are fine, and folders are scanned for `.xlsx`, `.xls` and `.csv` files. Drag-and-drop remains available under **Or drop files here**.

**File names do not matter.** Each file is identified by its column headers, using only the columns the app reads. A file that is missing a few other columns still matches. The file name is used only when the columns give no clear answer. One file is kept per dataset type, and loading a new one replaces the old one.

| Dataset | Required columns |
| :--- | :--- |
| ARM ServiceNow | `Number` |
| BA-AS-A-SERVER | `u_business_application_1.number`, `u_server_1.fqdn` |
| CMDB-CI-SERVER | `fqdn`, `cpu_core_count`, `ram`, `disk_space` |
| RVTools | `DNS Name` or `VM`, `CPUs`, `Memory`, `Total disk capacity MiB` |

A file that is missing a required column is **rejected** with an error that names the missing columns, so sizing never runs on silent zeros. Your other loaded datasets are unaffected. Axonius and unrecognised files are not checked. A file with the wrong name and a missing key column (for example a CMDB export without `fqdn`) cannot be identified, so it loads as `Custom / Unknown` and takes no part in sizing.

## Project layout

```
app.py               Streamlit entry point: page config, startup restoration, sidebar, grouped navigation
app_pages/
  app_sizing.py      Application lookup, workload tuning, and Azure PostgreSQL sizing recommendation
  dataset_explorer.py Raw dataset explorer, column filters, and statistics
  dataset_ui.py      Shared dataset loading and status panel (not a page)
  research.py        Guided lessons + full research reference
  db2_connection.py  Shared page headers, Db2 connection popup, and database/schema bar
  db2_explorer.py    DB2 object inventory (tables, views, stored procedures)
  db2_assessment.py  DB2 sizing metrics, findings and Azure recommendation
  pricing_ui.py      Shared region/pricing controls, recommendation cards, and workload measurement inputs (not a page)
  pg_mapping.py      Target PostgreSQL column type for every column of every Db2 table
core/
  azure_pricing.py      Live CAD prices from the Azure Retail Prices API (cached 24 h in ~/.db2_migration/pricing)
  azure_recommender.py  Sizing engine (SKU catalog, IOPS caps, rules)
  app_lookup.py         Application -> server lookup and Excel report
  dataset_loader.py     File loading, column-based schema detection, required-column check
  db2_jobs.py           Background assessment jobs, cached in ~/.db2_migration/db2
  db2_metrics.py        Db2 collector (docker exec or ibm_db) and analyzer
  db2_scope.py          Schema / database / all-databases views
  pg_types.py           Db2 -> PostgreSQL column type mapping and CREATE TABLE text
  path_manager.py       Saved local paths (stored in ~/.db2_migration/)
  schemas.py            Dataset schemas: used columns, detection scoring, required columns
  sample_data.py        Synthetic sample data generator
docs/
  azure_research.md     Sizing research (source of truth for the rules, with a verification log)
  schema.md             Dataset column definitions
  archive/              Older research drafts
packaging/
  launcher.py           Entry point of the executable
  build.py              Builds the executable with PyInstaller
scripts/
  run.sh                Run from source (macOS / Linux)
  run.bat               Run from source (Windows)
  setup_gsdb.sh         Installs IBM's GSDB sample database into a Db2 container
  load_test.sh          Concurrent load inside a Db2 container (for assessment testing)
  load_test.ps1         Same as load_test.sh, for Windows PowerShell
  load_test.bat         Wrapper that runs load_test.ps1
  setup_gsdb.ps1        Same as setup_gsdb.sh, for Windows PowerShell
  setup_gsdb.bat        Wrapper that runs setup_gsdb.ps1
.github/workflows/build.yml   Builds Windows and macOS executables
.streamlit/config.toml  Theme (light/dark, Azure blue accent, chart and status colors)
samples/                Local exports for your own use (git-ignored, never bundled)
```

## Build the executable

PyInstaller builds only for the OS it runs on.

```bash
pip install -r requirements.txt -r requirements-build.txt
python packaging/build.py        # -> dist/DB2Migration-<os>.zip
```

For Windows and macOS together, use GitHub Actions: run **Build executables** from the Actions tab, or push a tag (`git tag v1.0.0 && git push --tags`) to attach both zips to a release.

The bundle contains the code, `docs/` and the theme only. Real exports in `samples/` are not included, and each user's saved file paths stay in their own home folder.

## DB2

Two pages share one connection. **DB2 explorer** lists the tables (keys, indexes), views and stored procedures/functions of a schema, with a complexity score per routine (counts of cursors, handlers, dynamic SQL, loops, branches, calls) and a rough rewrite effort. Pick a table, view or routine to read its DDL / SQL; this is fetched on demand, read-only, and never stored with the scan. **DB2 assessment** runs read-only queries (`MON_GET_*`, `ADMIN_GET_TAB_INFO`, `SYSCAT.*`) against a Db2 database, takes counter snapshots to derive peak CPU, IOPS and connections, lists migration risks (XML, VECTOR, MDC, routines) and feeds the sizing engine. For a ready-made test database, `scripts/setup_gsdb.sh [container] [database]` installs IBM's Great Outdoors sample (GS_DB; use schema GOSALES or GOSALESDW). Connect with the status button at the top right of each page (Docker container, no driver needed, or TCP with `pip install ibm_db`): pick the type, press **Test connection**, then **Connect** once the test passes. The database and schema pickers then appear in a bar under the page title. The user needs SYSMON or DBADM. Short samples are a demo only: size production from a representative busy window.

**DB2 assessment.** Click **Not connected** at the top right and connect to a Docker Db2 container (or over TCP with `ibm_db`). One background job reads all databases in the container, and the result stays available across page changes and restarts in `~/.db2_migration/db2`. Use **Size for** (Docker mode) to size a **Schema**, **Database** (default), or **All databases**. Workload sampling defaults to **Off** on initial connect; use **Sampling settings** or **Re-run assessment** in the scope bar to configure/enable sampling or refresh objects, and use **Delete selected** / **Clear all** in the Workload tab to remove outlier samples per database.

**Connection persistence.** Refreshing the browser tab keeps your active Db2 connection and selected database/schema. Closing and restarting the app disconnects automatically and pre-fills your last-used connection details in `~/.db2_migration/db2_connection.json` (passwords are never written to disk).

**Load test.** Start an assessment with a sampling window at least as long as the test, then run `scripts/load_test.sh [container] [duration_s] [profile]` (default 120 s, steady; on Windows `scripts\load_test.bat [container] [duration_s] [profile]`). It runs 2 workers on SAMPLE and 6 on GS_DB (schema GOSALES) inside the container, then cleans up. Profiles: `steady` (default, flat out), `ramp` (workers connect one by one over the whole duration, so load and connections climb) and `burst` (30 s busy, 30 s idle; use 10 s or less per sample). In the **Databases** tab, GS_DB should show clearly higher CPU, IOPS and connections than SAMPLE.

## Azure sizing rules

Rules follow `docs/azure_research.md` (Canada Central, Flexible Server, v5 SKUs):

- **Production switch:** on the Home page the **Production workload** control is **Auto** (production if Environment is "production" or Business criticality is "critical" or "high"), **Production** or **Non-production**. The last two override the data by hand, per application. On the DB2 assessment page it is an on/off switch.
- **Production:** General Purpose (D-series, 4 GiB/vCore) by default. Memory Optimized (E-series) when the RAM target needs it or the source RAM:vCPU is above 4:1.
- **Non-production:** Burstable, dev/test only. No HA.
- **Advanced inputs:** both **App sizing** and **DB2 assessment** include **Advanced workload measurements (optional)** (peak CPU %, hot working set, memory profile, monthly data growth, peak IOPS, and connection counts) to override default or sampled estimates.
- **Exports:** both **App sizing** and **DB2 assessment** generate lazy, table-first Excel (`.xlsx`) reports with a `Recommendation` sheet (including **Location**, **Pricing**, SKU specs, monthly cost in CAD, and delta vs. Balanced), frozen headers, and auto-fitted columns. App sizing also exports a concise Markdown sizing brief (`.md`).
- **Storage:** 12 months of growth +30% MVCC/WAL headroom, 32 GiB minimum. IOPS are the lower of the disk's and the VM's limit.


docker run -itd --name db2 --cap-add=IPC_LOCK --cap-add=IPC_OWNER --shm-size=1g -e LICENSE=accept -e DB2INST1_PASSWORD=db2inst1 -e DBNAME=SampleDB -p 50000:50000 icr.io/db2_community/db2

## Look and feel

Light theme with an Azure blue accent (`.streamlit/config.toml`; restart Streamlit after editing it). Primary actions (Connect, Load files, Look up) are solid blue. Other buttons are color-coded by label: blue for refresh and test, red for clear and disconnect, green for downloads, orange for retry. Charts use a blue, teal, green, orange, red palette. Streamlit's theme cannot recolor secondary button backgrounds, so those stay white.

Both **DB2 assessment** and **App sizing** show color-coded option cards (Conservative 50% green, Balanced 65% blue default, Lean 80% orange target peak CPU; App sizing shows Balanced alone when Peak CPU % is blank). DB2 assessment also shows a six-metric strip and lazy-loaded tabs for Recommendation, Overview, Databases, Workload, Storage, and Findings. Long runs show live progress and the page stays usable.

## To do

- Price backup storage in the cost estimate (free up to the provisioned size, billed above it; needs retention days and daily change inputs).
