"""
DB2 explorer page: browse what a Db2 database contains (tables, views, stored procedures / functions),
for all its schemas or one picked schema.
Inventory only. The catalog is read by the background assessment that starts when you connect,
so it is already there when you come back. Sizing and the Azure recommendation live on the DB2 assessment page.
"""

import pandas as pd
import streamlit as st

from app_pages.db2_connection import connection_form
from core.dataset_loader import convert_df_to_excel_bytes
from core.db2_jobs import get_job
from core.db2_metrics import (COMPLEXITY_HIGH, COMPLEXITY_MEDIUM, Db2Error, get_routine_source, get_table_ddl,
                              get_view_source)
from core.db2_scope import scope_objects



@st.cache_data(show_spinner="Reading from Db2...", ttl=600)
def _source_text(_src, kind: str, key: tuple) -> str:
    """One object's SQL / DDL, read on demand. `key` identifies the connection and object for the cache."""
    schema, name = key[-2], key[-1]
    if kind == "table":
        return get_table_ddl(_src, schema, name)
    if kind == "view":
        return get_view_source(_src, schema, name)
    return get_routine_source(_src, schema, name)


def show_source(kind: str, pairs: list, labels: list, label: str, key: str, note: str = "") -> None:
    """Pick one object and show its SQL. pairs = [(schema, name used for lookup)], labels = display names."""
    if not pairs:
        return
    with st.container(border=True):
        st.markdown(f"**{label}**")
        pick = st.selectbox(label, range(len(pairs)), format_func=lambda i: labels[i], index=None,
                            placeholder="Pick one to show its SQL...", key=key, label_visibility="collapsed")
        if pick is None:
            return
        schema, name = pairs[pick]
        conn = (src.database, src.container, src.host, src.port)
        try:
            text = _source_text(src, kind, (*conn, schema, name))
        except (Db2Error, ValueError) as exc:
            st.error(f"Could not read it: {exc}")
            return
        if text.strip():
            if note:
                st.caption(note)
            st.code(text, language="sql", line_numbers=True)
            st.download_button("Download .sql", data=text, icon=":material/download:", key=f"{key}_dl",
                               file_name=f"{schema}.{labels[pick].split('.')[-1]}.sql", mime="text/plain")
        else:
            st.caption("No SQL source in the catalog (external routine or encrypted text).")


src = connection_form("DB2 explorer", "Read-only look at the objects in one database, or one schema of it: tables, views, "
                      "stored procedures and functions.", needs="objects")
if src is None:
    st.info("Open **Not connected** at the top right to enter your Db2 details. Results appear here after the assessment runs.",
            icon=":material/info:")
    st.stop()
job = get_job(src)
objs = scope_objects(job.objects, src.database, src.schema) if job else None

# A refresh runs in the background. The previous read stays on screen until it finishes.
refreshing = bool(job and job.active)
if refreshing:
    pct = min(max(float(job.progress), 0.0), 1.0)
    st.info(f"{job.stage}. You can keep working and browsing other pages.", title="Refreshing objects",
            icon=":material/progress_activity:")
    st.progress(pct, text=f"{int(pct * 100)}%")
    if objs:
        st.caption("Showing the previous read until the refresh finishes.")

if not objs:
    if not refreshing and not (job and job.status == "error"):
        st.info("Reading the catalog. The tables appear here in a few seconds.", icon=":material/hourglass_top:")
    st.stop()

with st.expander("How to read this page"):
    st.markdown(
        "- **Tables**: structure per table. 'rows' = -1 means Db2 has no statistics (RUNSTATS never ran).\n"
        "- **Views**: views and how many tables / views each one depends on. Invalid = depends on a changed or "
        "dropped object.\n"
        "- **Stored procedures & functions**: routines written in Db2 SQL PL must be rewritten for PostgreSQL. "
        "Effort is a rough guide: High = external language, two or more Db2-only features, or very long.\n"
        "- Nothing is changed on the database."
    )

tdf, vdf, rdf = objs["tables"], objs["views"], objs["routines"]
scope_name = objs["schema"] or "all schemas"
with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
    st.subheader(f"{objs['database']} / {scope_name}")
    st.download_button(
        "Download object inventory (.xlsx)",
        data=lambda: convert_df_to_excel_bytes({"Tables": tdf, "Views": vdf, "Routines": rdf}),
        icon=":material/download:",
        file_name=f"db2_{objs['database']}_{objs['schema'] or 'all'}_objects.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

with st.grid(5):
    st.metric("Tables", len(tdf), border=True, height="stretch")
    st.metric("Views", len(vdf), border=True, height="stretch")
    st.metric("Stored procedures", int((rdf["type"] == "Procedure").sum()), border=True, height="stretch")
    st.metric("Functions", int((rdf["type"] == "Function").sum()), border=True, height="stretch")
    st.metric("Triggers", objs["counts"]["triggers"], border=True, height="stretch")

t_tab, t_view, t_rt = st.tabs(["Tables", "Views", "Stored procedures & functions"])
with t_tab:
    multi_schema = tdf["schema"].nunique() > 1 if "schema" in tdf.columns else False
    schemas = sorted(tdf["schema"].unique()) if multi_schema else []

    with st.container(border=True):
        st.markdown("**Filter tables**")
        q = st.text_input("Table name", key="db2_filter_tables", placeholder="name contains...")
        schema_sel = "All"
        if multi_schema:
            schema_sel = (st.pills("Schema", ["All"] + schemas, default="All", key="db2_table_schema")
                          or "All")
        st.caption("Rows = -1 means Db2 has no statistics (RUNSTATS never ran).")

    tdf_view = tdf if schema_sel == "All" else tdf[tdf["schema"] == schema_sel]
    with st.container(border=True):
        st.markdown("**Largest tables by rows**")
        with_stats = tdf_view[tdf_view["rows"] >= 0]
        if len(with_stats):
            top = with_stats.nlargest(15, "rows").copy()
            top["label"] = (top["schema"] + "." + top["table"]) if multi_schema else top["table"]
            st.bar_chart(top, x="label", y="rows", horizontal=True, sort=False,
                         x_label="Table", y_label="Rows", alt="Bar chart of the 15 largest tables by row count")
        else:
            st.caption("No table statistics yet.")
        n_stale = int((tdf_view["rows"] < 0).sum())
        if n_stale:
            st.caption(f"{n_stale} table(s) have no statistics and are left out of the chart.")

    shown = tdf_view[tdf_view["table"].str.contains(q, case=False, regex=False)] if q else tdf_view
    st.dataframe(shown, hide_index=True,
                 column_config={"rows": st.column_config.NumberColumn("Rows", format="localized")},
                 alt="Table inventory with schema, columns, rows and keys per table")
    show_source("table", list(zip(shown["schema"], shown["table"])),
                [f"{a}.{b}" for a, b in zip(shown["schema"], shown["table"])], "Table DDL", "db2_ddl_pick",
                note="Rebuilt from the catalog (columns, keys, foreign keys, indexes). Not exact db2look output: "
                     "no tablespace or storage clauses.")
with t_view:
    with st.expander("Column guide"):
        st.caption("Views and how many tables / views each one depends on. Invalid = depends on a changed or dropped object.")
    st.markdown("**Views with most dependencies**")
    if len(vdf):
        top_views = vdf.nlargest(15, "dependencies").copy()
        multi_schema = vdf["schema"].nunique() > 1
        top_views["label"] = (top_views["schema"] + "." + top_views["view"]) if multi_schema else top_views["view"]
        st.bar_chart(top_views, x="label", y="dependencies", horizontal=True, sort=False,
                     x_label="View", y_label="Dependencies",
                     alt="Bar chart of the 15 views with the most dependencies")
        is_valid = vdf["valid"].str.upper() == "Y"
        is_invalid = vdf["valid"].str.upper() == "N"
        st.caption(f"{int(is_valid.sum())} valid, {int(is_invalid.sum())} invalid view(s).")
    else:
        st.caption("No views in this selection.")
    view_filter = st.segmented_control("Show", ["All", "Invalid only"], default="All", key="db2_view_filter")
    vshow = vdf[vdf["valid"].str.upper() == "N"] if view_filter == "Invalid only" else vdf
    st.dataframe(vshow, hide_index=True, alt="View inventory with schema, validity and dependencies")
    show_source("view", list(zip(vshow["schema"], vshow["view"])),
                [f"{a}.{b}" for a, b in zip(vshow["schema"], vshow["view"])], "View SQL", "db2_view_pick")
with t_rt:
    with st.expander("Column guide"):
        st.caption("Routines written in Db2 SQL PL must be rewritten for PostgreSQL. The count columns show how often "
                   "each construct appears in the routine body. Complexity score = weighted sum (cursor 3, handler 3, "
                   "dynamic SQL 4, temp table 3, loop 2, diagnostics 2, branch / call / signal 1, plus 0.05 per line). "
                   f"Effort: High = external language or score >= {COMPLEXITY_HIGH}, "
                   f"Medium = score >= {COMPLEXITY_MEDIUM}, else Low.")
    if len(rdf):
        rdf = rdf.copy()
        counts = ["cursor", "handler", "dynamic_sql", "signal", "diagnostics", "temp_table",
                  "branches", "loops", "calls", "lines"]
        for c in counts + ["complexity_score"]:
            if c not in rdf.columns:
                rdf[c] = 0
        if "specific" not in rdf.columns:
            rdf["specific"] = rdf["routine"]
        if not rdf["complexity_score"].any() and "lines" in rdf and not rdf["lines"].any():
            st.info("This read predates the complexity counts. Refresh the objects to fill them in.",
                    icon=":material/info:")
        order = ["Low", "Medium", "High"]
        edf = (rdf["effort"].value_counts().reindex(order, fill_value=0)
               .rename("routines").rename_axis("effort").reset_index())
        flags = {"cursor": "Cursor", "handler": "Handler", "dynamic_sql": "Dynamic SQL", "signal": "Signal",
                 "diagnostics": "Get diagnostics", "temp_table": "Temporary table"}
        fdf = pd.DataFrame({"feature": list(flags.values()),
                            "routines": [int((rdf[c] > 0).sum()) for c in flags]})

        c_effort, c_feature = st.columns(2)
        with c_effort:
            with st.container(border=True):
                st.markdown("**Routine rewrite effort**")
                st.bar_chart(edf, x="effort", y="routines", x_label="Effort", y_label="Routines",
                             alt="Bar chart of stored procedures and functions by rewrite effort (low, medium, high)")
        with c_feature:
            with st.container(border=True):
                st.markdown("**Routines using each Db2-specific feature**")
                st.bar_chart(fdf, x="feature", y="routines", horizontal=True, sort=False,
                             x_label="Feature", y_label="Routines",
                             alt="Bar chart of routines using each Db2-specific feature")

        multi = rdf["schema"].nunique() > 1
        top = rdf.nlargest(15, "complexity_score").copy()
        top["label"] = (top["schema"] + "." + top["routine"]) if multi else top["routine"]
        with st.container(border=True):
            st.markdown("**Most complex routines**")
            st.bar_chart(top, x="label", y="complexity_score", horizontal=True, sort=False,
                         x_label="Routine", y_label="Complexity score",
                         alt="Bar chart of the 15 stored procedures and functions with the highest complexity score")

        effort_sel = st.pills("Effort", order, selection_mode="multi",
                              default=order, key="db2_routine_effort")
        rshow = rdf[rdf["effort"].isin(effort_sel or [])].sort_values("complexity_score", ascending=False)
        st.dataframe(rshow.drop(columns=["specific"]), hide_index=True,
                     column_config={"text_length": st.column_config.NumberColumn("Text length", format="localized"),
                                    "complexity_score": st.column_config.NumberColumn("Complexity score", format="%.1f")},
                     alt="Stored procedures and functions with schema, type, language, construct counts and complexity score")
        show_source("routine", list(zip(rshow["schema"], rshow["specific"])),
                    [f"{a}.{b}" for a, b in zip(rshow["schema"], rshow["routine"])], "Routine SQL", "db2_rt_pick")
    else:
        st.caption("No stored procedures or functions in this schema.")
