"""
DB2 assessment page: collect sizing metrics from a Db2 database, analyze them and feed the Azure recommender.
"""

import math
from collections import Counter

import pandas as pd
import streamlit as st

from app_pages.pricing_ui import (
    PRICING_CAPTION,
    cost_for,
    money,
    pricing_controls,
    render_recommendation_cards,
    workload_measurements_expander,
)
from core.azure_recommender import recommend_options
from core.dataset_loader import convert_df_to_excel_bytes
from app_pages.db2_connection import connection_form
from core.db2_jobs import clear_samples, delete_samples, get_job
from core.db2_metrics import Db2Source
from core.db2_scope import database_recommendations, db_breakdown, scope_objects, scope_view

SCOPE_KEYS = {"Schema": "schema", "Database": "database", "All databases": "instance"}
# level: (badge text, plural filter label, badge colour, icon)
LEVELS = {
    "risk": ("Risk", "Risks", "red", ":material/error:"),
    "warning": ("Warning", "Warnings", "orange", ":material/warning:"),
    "info": ("Info", "Info", "blue", ":material/info:"),
}
LEVEL_ORDER = {"risk": 0, "warning": 1, "info": 2}
# Findings carry no next step, so it is matched on the title (first match wins).
NEXT_STEPS = (
    ("could not be read", "Check the access rights of this database and re-run the assessment."),
    ("share this container", "Use the Databases tab to size each database on its own."),
    ("discarded", "Re-run while applications are connected, or use a longer window."),
    ("few samples", "Re-run with a longer window, so there are 20 or more samples."),
    ("short sampling window", "Measure over a representative busy period, including month-end."),
    ("no sampled workload", "Turn on workload sampling in the sidebar and re-run the assessment."),
    ("container limit", "No action needed. CPU % is measured against the container cap."),
    ("statistics", "Run RUNSTATS, then Refresh objects."),
    ("xml column", "Convert the XML columns to xml or jsonb and rewrite the code that reads them."),
    ("vector column", "Enable pgvector on Azure Flexible Server and re-check similarity queries."),
    ("lob column", "Confirm the real LOB volume, since it drives storage and backup size."),
    ("graphic", "Check the character-set conversion of these columns."),
    ("mdc table", "Replace MDC with table partitioning and indexes, then re-test query speed."),
    ("high-effort", "Plan the rewrite of the high-effort routines in PL/pgSQL first."),
    ("external routine", "Move the external routines into PL/pgSQL or an application service."),
    ("triggers", "Rewrite the stored procedures and triggers in PL/pgSQL."),
    ("sequence", "Check that identity columns behave the same after migration."),
    ("stmm", "Check the memory estimate against real Db2 memory use."),
    ("invalid view", "Fix or drop the invalid views before migrating."),
    ("hit ratio", "Re-measure under steady load before sizing memory."),
    ("log disk waits", "Size the Azure storage IOPS with log write latency in mind."),
)
LEVEL_NEXT_STEP = {
    "risk": "Plan the change before migrating.",
    "warning": "Resolve this before relying on the sizing.",
    "info": "Good to know. Usually low effort.",
}


def _size(gb: float) -> str:
    return f"{gb * 1024:,.1f} MB" if gb < 1 else f"{gb:,.1f} GB" if gb < 1024 else f"{gb / 1024:,.2f} TB"


def _series(sampled: pd.DataFrame, cols: dict) -> pd.DataFrame:
    """Sampled rates against elapsed seconds, with readable column names for the chart legend."""
    out = pd.DataFrame({"Elapsed (s)": sampled["interval_s"].cumsum().to_numpy()})
    for label, col in cols.items():
        out[label] = sampled[col].to_numpy()
    return out


def _by_database(frames: dict, col: str) -> pd.DataFrame:
    """One column per database, indexed by the sample id; samples missing in one database count as 0."""
    parts = []
    for name, s in frames.items():
        index = s["sample"].to_numpy() if "sample" in s.columns else range(len(s))
        parts.append(pd.Series(s[col].to_numpy(), index=index, name=name))
    return pd.concat(parts, axis=1).fillna(0).sort_index().rename_axis("Sample")


def _table_labels(df: pd.DataFrame, scope: str) -> pd.Series:
    """`database.schema.table` for the container scope, `schema.table` otherwise (only the columns present)."""
    parts = ["database"] if scope == "instance" else []
    parts += ["schema", "table"]
    return df[[p for p in parts if p in df.columns]].astype(str).apply(".".join, axis=1)


def _val(sm: dict, key: str, fmt: str) -> str:
    """Formatted summary value, or n/a when the workload was not sampled."""
    return fmt.format(sm[key]) if key in sm else "n/a"


def _facts(rows: list, alt: str) -> None:
    """Key-value list of source database facts."""
    st.table(pd.DataFrame(rows, columns=["Fact", "Value"]), hide_index=True, alt=alt)


def _next_step(finding: dict) -> str:
    title = str(finding["title"]).lower()
    for key, step in NEXT_STEPS:
        if key in title:
            return step
    return LEVEL_NEXT_STEP[finding["level"]]


@st.fragment(run_every=2)
def _running_view(src: Db2Source) -> None:
    """Live view while the background job runs. Reruns the whole page once the job is no longer active."""
    job = get_job(src)
    if job is None or not job.active:
        st.rerun()
    sampling = job.sample_on and job.stage.startswith("Measuring")
    progress = min(1.0, max(0.0, job.progress))
    with st.container(border=True):
        st.subheader("Azure PostgreSQL recommendation")
        if sampling:
            total = max(1, math.ceil(job.window_s / job.interval_s))
            done = min(total, max(0, round((progress - 0.30) / 0.65 * total)))
            st.caption(f"Waiting for workload samples ({done} of {total})")
        st.progress(progress, text=job.stage)
    with st.container(border=True):
        st.subheader("Source database")
        objs = scope_objects(job.objects, src.database, src.schema)
        _facts([
            ("Db2 version", "Pending"),
            ("Host", "Pending"),
            ("User data", "Pending"),
            ("Tables", str(len(objs["tables"])) if objs else "Pending"),
            ("Views / routines", f"{len(objs['views'])} / {len(objs['routines'])}" if objs else "Pending"),
            ("Window sampled", f"{job.window_s} s planned" if job.sample_on else "Not sampled"),
        ], alt="Source database facts read so far")
        st.caption("Tables and objects are read already. Version, host and size follow when the assessment finishes.")


src = connection_form("DB2 assessment", "Read-only queries against a Db2 database. Results feed the Azure PostgreSQL sizing engine. "
                      "Nothing is changed on the database.")

if src is None:
    st.info("Open **Not connected** at the top right to enter your Db2 details. Results appear here after the assessment runs.",
            icon=":material/info:")
    with st.expander("New here? How this page works"):
        st.markdown(
            "1. **Connect** with the status button at the top right (a Docker container, or over the network), then pick the database and schema from the dropdowns.\n"
            "2. **It assesses in the background** once you connect, and keeps the result. The page reads facts that are stored in the database (sizes, tables, settings) "
            "and then *watches* it for a while to measure how busy it is.\n"
            "3. **Read the results:** the decision card at the top is the Azure PostgreSQL size we suggest. Use **Size for** there to size one schema, "
            "the whole database (the default) or every database in the container. "
            "The tabs below show the databases, workload, storage and findings.\n\n"
            "Why watch for a while? Db2 only keeps running totals (like a car's odometer), not history. To get a "
            "rate such as *operations per second*, the page reads the totals, waits, reads them again and divides.")
    st.stop()

job = get_job(src)
res = job.result if job else None
if not res:
    if job is None or (not job.active and job.status != "error"):
        st.info("The assessment is running in the background. Results appear here when it finishes.", icon=":material/hourglass_top:")
    elif job.active:
        _running_view(src)
    else:
        st.error(f"The assessment failed: {job.error or 'no data was read'}", icon=":material/error:")
    st.stop()

# Compact top bar: balanced summary on the left, scope + export on the right; tabs sit immediately below.
top_l, top_r = st.columns([4, 3], vertical_alignment="center")
with top_l:
    summary_slot = st.empty()
with top_r:
    with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="right"):
        if src.container:
            scope_options = list(SCOPE_KEYS)
            scope_choice = st.selectbox(
                "Size for",
                scope_options,
                index=scope_options.index("Database"),
                key="db2_scope",
                width=180,
                label_visibility="collapsed",
                persist_state="session",
            )
            scope = SCOPE_KEYS.get(scope_choice, "database")
            if scope == "schema" and not src.schema:
                scope = "database"
        else:
            scope = "database"
        dl_slot = st.empty()

if src.container and st.session_state.get("db2_scope") == "Schema" and not src.schema:
    st.caption("Pick a schema in the bar above to size a single schema.")

try:
    view = scope_view(res, src.database, src.schema, scope)
except ValueError as exc:
    st.error(str(exc))
    st.stop()

sm = view["summary"]
sampled = view["sampled"]
has_samples = sampled is not None and len(sampled) > 0
findings = view["findings"]
breakdown = db_breakdown(res)

counts = Counter(f["level"] for f in findings)
n_risks = counts.get("risk", 0)
find_label = (
    f"Findings ({n_risks} risk{'s' if n_risks != 1 else ''})"
    if n_risks
    else (f"Findings ({len(findings)})" if findings else "Findings")
)

t_rec, t_over, t_db, t_work, t_stor, t_find = st.tabs(
    ["Recommendation", "Overview", "Databases", "Workload", "Storage", find_label],
    key="db2_tabs",
    on_change="rerun",
)

def _build_options_df() -> pd.DataFrame:
    rows = []
    for item in database_recommendations(res, is_prod, consider_workload=consider_workload):
        if item["options"] is None:
            rows.append({"Database": item["database"], "Option": "", "Error": item["error"]})
            continue
        for label, opt in item["options"].items():
            r_, s_ = opt["rec"], opt["rec"]["recommended_sku"]
            c_ = cost_for(r_, region, price_model, warn=False)
            rows.append({"Database": item["database"], "Location": region, "Pricing": price_model,
                         "Option": label.title(), "Target peak CPU": f"{opt['target_cpu_utilization']:.0%}",
                         "SKU": s_["sku"], "vCores": s_["vcpus"], "RAM (GiB)": s_["memory_gib"],
                         "Storage (GiB)": r_["target_storage_gib"], "IOPS": r_["effective_iops"],
                         "Monthly cost (CAD)": round(c_["monthly"], 2) if c_ else None, "Error": ""})
    return pd.DataFrame(rows)

with t_rec:
    with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        st.subheader("Azure PostgreSQL recommendation")
        with st.container(horizontal=True, vertical_alignment="center"):
            is_prod = st.toggle("Production workload (adds HA)", value=False,
                                help="Switch on to get a high-availability (zone-redundant) setup.")
            consider_workload = st.toggle(
                "Consider sampled workload",
                value=True,
                key="db2_consider_workload",
                persist_state="session",
                help="Use measured CPU, IOPS and connection peaks for sizing. Turn off to size from allocated hardware and storage only (useful when no real workload or load test is running).",
            )
    region, price_model = pricing_controls("db2")
    rec_kwargs = dict(view["recommender_kwargs"])
    if not consider_workload:
        for wk in ("peak_cpu_pct", "peak_iops", "client_connections"):
            rec_kwargs.pop(wk, None)
    placeholders = {}
    if "peak_cpu_pct" in rec_kwargs:
        placeholders["peak_cpu_pct"] = f"Sampled: {rec_kwargs['peak_cpu_pct']:.1f}%"
    if "peak_iops" in rec_kwargs:
        placeholders["peak_iops"] = f"Sampled: {int(round(rec_kwargs['peak_iops'])):,}"
    adv_workload = workload_measurements_expander("db2", placeholders=placeholders, persist_state="session")
    for ak, av in adv_workload.items():
        if av is not None and (ak != "memory_profile" or av != "Auto"):
            rec_kwargs[ak] = av
    options = recommend_options(is_production=is_prod, **rec_kwargs)
    balanced = options["balanced"]["rec"]

    if t_rec.open:
        _, balanced_cost = render_recommendation_cards(options, region, price_model)
        st.caption(PRICING_CAPTION)
        st.caption("Same sizing at three CPU targets. Conservative leaves the most headroom, Lean the least. "
                   "Target peak CPU is how busy the Azure server may get at the observed peak.")
    else:
        balanced_cost = cost_for(balanced, region, price_model, warn=False)

bal_sku = balanced["recommended_sku"]
cost_txt = f"~{money(balanced_cost['monthly'])}/mo" if balanced_cost else "pricing n/a"
summary_slot.markdown(
    f"**Balanced:** `{bal_sku['sku']}` · {bal_sku['vcpus']} vCPU / {bal_sku['memory_gib']} GiB · "
    f"{balanced['target_storage_gib']:,} GiB · **{cost_txt}**  \n"
    f":gray[Sized for {view['label']} · {'zone-redundant HA' if balanced['ha_enabled'] else 'standalone, no HA'}"
    f"{' · hardware-only' if not consider_workload else ''}]"
)

def _build_excel_bytes() -> bytes:
    rec_rows = []
    bal_monthly = balanced_cost["monthly"] if balanced_cost else None
    for name, item in options.items():
        o = item["rec"]
        s = o["recommended_sku"]
        c_ = cost_for(o, region, price_model, warn=False)
        monthly = round(c_["monthly"], 2) if c_ else None
        delta_val = round(c_["monthly"] - bal_monthly, 2) if (c_ and bal_monthly is not None and name != "balanced") else (0.0 if name == "balanced" and c_ else None)
        rec_rows.append({
            "Scope": view["label"],
            "Location": region,
            "Pricing": price_model,
            "Option": name.title(),
            "Tier": s["tier"],
            "HA": "Zone-redundant HA" if o["ha_enabled"] else "Standalone",
            "Target peak CPU": f"{item['target_cpu_utilization']:.0%}",
            "SKU": s["sku"],
            "vCores": s["vcpus"],
            "RAM (GiB)": s["memory_gib"],
            "Storage (GiB)": o["target_storage_gib"],
            "Effective IOPS": o["effective_iops"],
            "Monthly cost (CAD)": monthly,
            "Delta vs Balanced (CAD/mo)": delta_val,
        })
    findings_rows = [
        {
            "Level": f["level"],
            "Title": f["title"],
            "Detail": f["detail"],
            "Next step": _next_step(f),
        }
        for f in sorted(findings, key=lambda f: LEVEL_ORDER[f["level"]])
    ]
    export = {
        "Recommendation": pd.DataFrame(rec_rows),
        "Summary": pd.DataFrame([{"Metric": k_, "Value": v} for k_, v in sm.items()]),
        "Databases": breakdown,
        "Sizing options": _build_options_df(),
        "Tables": view["tables"],
        "Tablespaces": view["tablespaces"],
        "Findings": pd.DataFrame(findings_rows),
        "Recommender inputs": pd.DataFrame([{"Input": k_, "Value": v} for k_, v in rec_kwargs.items()]),
    }
    if has_samples:
        export["Samples"] = sampled
    return convert_df_to_excel_bytes(export)

dl_slot.download_button(
    "Download (.xlsx)",
    data=_build_excel_bytes,
    icon=":material/download:",
    file_name=f"db2_{src.database}_{src.schema or 'all'}_{scope}_analysis.xlsx",
    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
)

if t_over.open:
    with t_over:
        if sm.get("samples", 0) < 10:
            st.warning(f"Only {sm.get('samples', 0)} sample(s) were taken. Sizing for production needs metrics over a "
                       "representative busy period.", icon=":material/schedule:")

        with st.grid(4):
            st.metric("Peak CPU", _val(sm, "peak_cpu_pct", "{:.2f} %"),
                      f"P95 {sm['p95_cpu_pct']:.2f} %" if "p95_cpu_pct" in sm else None,
                      delta_color="off", delta_arrow="off", border=True, height="stretch",
                      help="Highest CPU use seen across all samples. P95 ignores a single freak spike.")
            st.metric("Peak IOPS", _val(sm, "peak_iops", "{:,.1f}"),
                      f"P95 {sm['p95_iops']:,.1f}" if "p95_iops" in sm else None,
                      delta_color="off", delta_arrow="off", border=True, height="stretch",
                      help="Disk reads and writes per second. Azure storage tiers are priced and limited by IOPS.")
            st.metric("Connections", _val(sm, "connections", "{}"),
                      f"{sm['window_s']:.0f} s · {sm['samples']} samples" if "window_s" in sm else "Not sampled",
                      delta_color="off", delta_arrow="off", border=True, height="stretch",
                      help="Most applications connected at the same time (the page's own connection is excluded).")
            st.metric("Allocated", _size(sm["allocated_gb"]), f"{_size(sm['used_gb'])} used",
                      delta_color="off", delta_arrow="off", border=True, height="stretch",
                      help="Disk space Db2 has reserved for the database (tablespaces). Drives recommended storage.")

        left, right = st.columns(2)
        with left, st.container(border=True):
            st.subheader("Source database")
            _facts([
                ("Db2 version", sm["db2_version"]),
                ("Host", f"{sm['host_cpus']:.0f} CPU / {sm['host_ram_gb']:.1f} GB"),
                ("User data", _size(sm["user_data_gb"])),
                ("Tables / indexes", f"{sm['tables']:,} / {sm['indexes']:,}"),
                ("Window sampled", f"{sm['window_s']:.0f} s · {sm['samples']} samples" if "window_s" in sm else "Not sampled"),
            ], alt="Source database facts")
            st.caption("User data is the real data in the chosen scope (data, indexes and large objects), without free space.")
        with right, st.container(border=True):
            st.subheader("Findings")
            with st.container(horizontal=True):
                st.badge(f"{counts.get('risk', 0)} risk(s)", icon=":material/error:", color="red")
                st.badge(f"{counts.get('warning', 0)} warning(s)", icon=":material/warning:", color="orange")
                st.badge(f"{counts.get('info', 0)} info", icon=":material/info:", color="blue")
            for f in sorted(findings, key=lambda f: LEVEL_ORDER[f["level"]])[:3]:
                alert = {"risk": st.error, "warning": st.warning, "info": st.info}[f["level"]]
                alert(f["detail"], title=f["title"], icon=LEVELS[f["level"]][3])
            st.caption("All findings are on the Findings tab.")

        with st.expander("More measurements"):
            x = st.columns(4)
            x[0].metric("Commits/s", _val(sm, "peak_commits_per_s", "{:.2f}"), "peak" if "peak_commits_per_s" in sm else None,
                        delta_color="off", delta_arrow="off",
                        help="Transactions saved per second. A simple measure of how write-heavy the workload is.")
            x[1].metric("Data hit ratio", _val(sm, "data_hit_pct", "{:.1f} %"),
                        help="Share of data reads served from memory instead of disk. Near 100% = memory is big enough.")
            x[2].metric("Index hit ratio", _val(sm, "index_hit_pct", "{:.1f} %"),
                        help="Same as the data hit ratio, but for indexes (lookup structures).")
            cap = sampled.attrs.get("cpu_limit") if sampled is not None else None
            x[3].metric("CPU % basis", f"{cap:g} cores (cap)" if cap else f"{sm['host_cpus']:.0f} cores (host)",
                        help="CPU % is measured against this many cores. If the container is capped, the cap is used; otherwise all host cores.")

        with st.expander("Inputs passed to the recommender"):
            st.json(rec_kwargs)

if t_db.open:
    with t_db:
        measure = st.segmented_control("Measure", ["Allocated", "Used"], default="Allocated", key="db2_pie_measure", required=True)
        measure = measure or "Allocated"
        col = "used_gb" if measure == "Used" else "allocated_gb"
        pie = breakdown.loc[breakdown[col] > 0, ["database", col]].rename(columns={col: "value"}).reset_index(drop=True)
        pie["legend"] = pie["database"].where(pie["database"] != src.database, pie["database"] + " (selected)")
        pie["share"] = pie["value"] / pie["value"].sum() if len(pie) else pd.Series(dtype=float)
        unit = f"{measure.lower()} (GB)"
        with st.container(border=True):
            st.markdown(f"**Storage per database ({measure.lower()})**")
            if len(pie):
                spec = {
                    "mark": {"type": "arc", "innerRadius": 60},
                    "encoding": {
                        "theta": {"field": "value", "type": "quantitative", "title": unit},
                        "color": {"field": "legend", "type": "nominal", "title": "Database"},
                        "tooltip": [
                            {"field": "database", "type": "nominal", "title": "Database"},
                            {"field": "value", "type": "quantitative", "title": unit, "format": ",.2f"},
                            {"field": "share", "type": "quantitative", "title": "Share", "format": ".1%"},
                        ],
                    },
                }
                st.vega_lite_chart(pie, spec, alt=f"Donut chart of {measure.lower()} storage per database in the container")
                st.caption(f"Container total: {pie['value'].sum():,.2f} GB {measure.lower()} across {len(pie)} database(s).")
            else:
                st.caption("No storage to show for this measure.")

        with st.expander(f"Sizing options per database ({len(breakdown)} database(s))", expanded=False):
            st.caption("Each database gets its own Azure server with three options: conservative = 50% target CPU, "
                       "balanced = 65%, lean = 80%.")
            st.dataframe(_build_options_df(), hide_index=True, alt="Azure sizing options per database")

        with st.expander(f"Per-database breakdown ({len(breakdown)} database(s))", expanded=False):
            st.caption("One row per database. Shares are percent of the container total. Container peak CPU, IOPS and connections "
                       "are the sum of per-database peaks: an upper bound, since peaks may not coincide.")
            st.dataframe(
                breakdown, hide_index=True, alt="Storage, objects and peak workload per database",
                column_config={
                    "database": st.column_config.TextColumn("Database"),
                    "allocated_gb": st.column_config.NumberColumn("Allocated (GB)", format="%.2f"),
                    "used_gb": st.column_config.NumberColumn("Used (GB)", format="%.2f"),
                    "allocated_share_pct": st.column_config.NumberColumn("Allocated share (%)", format="%.1f"),
                    "user_data_gb": st.column_config.NumberColumn("User data (GB)", format="%.3f"),
                    "bufferpool_gb": st.column_config.NumberColumn("Bufferpool (GB)", format="%.2f"),
                    "tables": st.column_config.NumberColumn("Tables", format="%d"),
                    "views": st.column_config.NumberColumn("Views", format="%d"),
                    "routines": st.column_config.NumberColumn("Routines", format="%d"),
                    "peak_cpu_pct": st.column_config.NumberColumn("Peak CPU (%)", format="%.2f"),
                    "peak_cpu_share_pct": st.column_config.NumberColumn("CPU share (%)", format="%.1f"),
                    "peak_iops": st.column_config.NumberColumn("Peak IOPS", format="%.1f"),
                    "peak_iops_share_pct": st.column_config.NumberColumn("IOPS share (%)", format="%.1f"),
                    "connections": st.column_config.NumberColumn("Connections", format="%d"),
                    "connections_share_pct": st.column_config.NumberColumn("Connections share (%)", format="%.1f"),
                    "error": st.column_config.TextColumn("Error"),
                })

if t_work.open:
    with t_work:
        st.caption("Workload is measured per database. Schema and database scope use the selected database; "
                   "All databases adds every database.")
        if not has_samples or "p95_cpu_pct" not in sm:
            st.caption("No usable samples. Turn on workload sampling in the sidebar and re-run the assessment.")
        else:
            st.caption(f"P95 CPU {sm['p95_cpu_pct']:.2f} %, P95 IOPS {sm['p95_iops']:,.1f}, "
                       f"peak commits/s {sm['peak_commits_per_s']:.2f}. Each point is one sampling interval.")
            g1, g2 = st.columns(2)
            with g1, st.container(border=True):
                st.markdown("**CPU % over time**")
                st.caption(f"Peak {sm['peak_cpu_pct']:.2f} %")
                st.line_chart(_series(sampled, {"CPU %": "cpu_pct"}), x="Elapsed (s)", y="CPU %", color="#0078D4",
                              alt="CPU use over the sampling window, with peaks")
            with g2, st.container(border=True):
                st.markdown("**IOPS over time**")
                st.caption(f"Peak {sm['peak_iops']:,.0f}")
                st.area_chart(_series(sampled, {"IOPS": "iops"}), x="Elapsed (s)", y="IOPS", color="#0D9488",
                              alt="Disk operations per second over the sampling window")
            g3, g4 = st.columns(2)
            with g3, st.container(border=True):
                st.markdown("**Commits and rollbacks per second**")
                st.caption(f"Peak {sm['peak_commits_per_s']:.2f} commits/s")
                st.line_chart(_series(sampled, {"Commits/s": "commits_per_s", "Rollbacks/s": "rollbacks_per_s"}),
                              x="Elapsed (s)", y=["Commits/s", "Rollbacks/s"], color=["#22C55E", "#EF4444"],
                              alt="Commits and rollbacks per second over the sampling window")
            with g4, st.container(border=True):
                st.markdown("**Connections over time**")
                st.caption(f"Peak {sm['connections']}")
                st.line_chart(_series(sampled, {"Connections": "connections"}), x="Elapsed (s)", y="Connections", color="#F97316",
                              alt="Applications connected to the database over the sampling window")
            if scope == "instance":
                per_db = {name: e["sampled"] for name, e in res["databases"].items()
                          if e.get("sampled") is not None and len(e["sampled"])}
                if len(per_db) >= 2:
                    with st.container(border=True):
                        st.markdown("**CPU % by database (stacked)**")
                        st.area_chart(_by_database(per_db, "cpu_pct"), stack=True,
                                      alt="CPU use per database, stacked, over the sampling window")
                    with st.container(border=True):
                        st.markdown("**IOPS by database (stacked)**")
                        st.area_chart(_by_database(per_db, "iops"), stack=True,
                                      alt="Disk operations per second per database, stacked, over the sampling window")
            with st.expander(f"Raw workload samples ({len(sampled)} rows)", expanded=False):
                toolbar_slot = st.empty()
                event = st.dataframe(
                    sampled,
                    hide_index=True,
                    on_select="rerun",
                    selection_mode="multi-row",
                    key=f"db2_samples_table_{src.database}_{scope}",
                    alt="Rates measured per sampling interval",
                )
                selected_rows = event.selection.rows if event and event.selection else []
                target_db = None if scope == "instance" else src.database
                with toolbar_slot.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
                    st.caption("One row per reading interval. Select rows to delete, or clear all.")
                    with st.container(horizontal=True, vertical_alignment="center", width="content"):
                        if st.button(
                            f"Delete selected ({len(selected_rows)})" if selected_rows else "Delete selected",
                            icon=":material/delete:",
                            disabled=not selected_rows,
                            key="db2_delete_samples",
                        ):
                            sample_ids = [
                                int(sampled.iloc[idx]["sample"]) if "sample" in sampled.columns else int(sampled.index[idx])
                                for idx in selected_rows
                            ]
                            delete_samples(src, sample_ids, database=target_db)
                            st.rerun()
                        if st.button("Clear all", icon=":material/delete_sweep:", key="db2_clear_samples"):
                            clear_samples(src, database=target_db)
                            st.rerun()

if t_stor.open:
    with t_stor:
        tables = view["tables"]
        tablespaces = view["tablespaces"]
        c_tbl, c_ts = st.columns(2)
        with c_tbl:
            if len(tables):
                top = tables.nlargest(10, "total_kb").reset_index(drop=True)
                size_mb = pd.DataFrame({
                    "Data": (top["data_kb"] / 1024).to_numpy(),
                    "Indexes": (top["index_kb"] / 1024).to_numpy(),
                    "LOB and XML": (top["lob_xml_kb"] / 1024).to_numpy(),
                }, index=_table_labels(top, scope).to_numpy())
                with st.container(border=True):
                    st.markdown("**Largest tables by size (MB)**")
                    st.bar_chart(size_mb, horizontal=True, stack=True, color=["#0078D4", "#0D9488", "#22C55E"],
                                 alt="Ten largest tables by size, split into data, indexes and large objects")
            else:
                st.caption("No tables in this scope.")
        with c_ts:
            if len(tablespaces):
                names = tablespaces["tablespace"].astype(str)
                if scope == "instance" and "database" in tablespaces.columns:
                    names = tablespaces["database"].astype(str) + " / " + names
                ts = pd.DataFrame({
                    "Allocated": tablespaces["allocated_mb"].to_numpy(),
                    "Used": tablespaces["used_mb"].to_numpy(),
                }, index=names.to_numpy())
                with st.container(border=True):
                    st.markdown("**Tablespaces: allocated vs used (MB)**")
                    st.bar_chart(ts, horizontal=True, stack=False, color=["#A1A1AA", "#0078D4"],
                                 alt="Allocated and used disk space per tablespace, in MB")
            else:
                st.caption("No tablespaces in this scope.")

        with st.expander(f"All tables ({len(tables):,})", expanded=False):
            st.dataframe(tables, hide_index=True, alt="Size per table in KB")
            st.caption("Size per table in KB. 'rows' = -1 means Db2 has no statistics for it (RUNSTATS never ran).")

        with st.expander(f"Tablespaces ({len(tablespaces):,})", expanded=False):
            st.dataframe(tablespaces, hide_index=True, alt="Allocated and used space per tablespace")
            st.caption("Tablespaces are the disk areas Db2 stores tables in. Allocated = reserved, used = filled. "
                       "In the container scope the database is shown in front of the tablespace name.")

@st.fragment
def _findings_panel(findings: list) -> None:
    """Filterable findings list; isolated in a fragment so switching levels does not rerun the whole page."""
    counts = Counter(f["level"] for f in findings)
    group = {"All": None, "Risks": "risk", "Warnings": "warning", "Info": "info"}
    shown_counts = {"All": len(findings), "Risks": counts.get("risk", 0),
                    "Warnings": counts.get("warning", 0), "Info": counts.get("info", 0)}
    pick = st.segmented_control("Level", list(group), default="All", key="db2_findings_filter", required=True,
                                format_func=lambda g: f"{g} {shown_counts[g]}")
    level = group[pick or "All"]
    shown = sorted((f for f in findings if level is None or f["level"] == level), key=lambda f: LEVEL_ORDER[f["level"]])
    if not shown:
        st.caption("No findings for this level.")
    for f in shown:
        singular, _, color, icon = LEVELS[f["level"]]
        with st.container(border=True):
            st.badge(singular, icon=icon, color=color)
            st.markdown(f"**{f['title']}**")
            st.caption(f["detail"])
            st.markdown(f"**Next step:** {_next_step(f)}")


if t_find.open:
    with t_find:
        with st.expander("What the levels mean"):
            st.markdown(":material/error: **Risk** = needs rework before or during migration. "
                        ":material/warning: **Warning** = may make the sizing unreliable. "
                        ":material/info: **Info** = good to know, usually low effort.")
        _findings_panel(findings)
