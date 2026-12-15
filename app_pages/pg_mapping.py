"""
PostgreSQL mapping page: for every Db2 table, the target PostgreSQL type of each column.
Read-only. Uses the same database / schema pick as the DB2 explorer and assessment pages.
"""

import pandas as pd
import streamlit as st

from app_pages.db2_connection import connection_form
from core.dataset_loader import convert_df_to_excel_bytes
from core.db2_jobs import get_job
from core.db2_metrics import Db2Error, collect_columns
from core.db2_scope import scope_objects
from core.pg_types import MANUAL, OK, REVIEW, RISKS, generate_pg_ddl, map_column


@st.cache_data(show_spinner="Reading columns from Db2...", ttl=600)
def _mapped_columns(_src, key: tuple, schema: str) -> pd.DataFrame:
    """All table columns of the scope with their PostgreSQL type. `key` identifies the connection for the cache."""
    df = collect_columns(_src, schema or None)
    if df.empty:
        return df
    for c in ("length", "scale", "codepage"):
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0).astype(int)
    mapped = [map_column(t, n, s, cp) for t, n, s, cp in zip(df["db2_type"], df["length"], df["scale"], df["codepage"])]
    df["pg_type"], df["risk"], df["note"] = zip(*mapped)
    df["nullable"] = df["nulls"] != "N"
    df["identity"] = [g if i == "Y" else "" for i, g in zip(df["identity"], df["generated"])]
    return df


src = connection_form("PostgreSQL mapping", "Target PostgreSQL column type for every column of every Db2 table.",
                      needs="objects")
if src is None:
    st.info("Open **Not connected** at the top right to enter your Db2 details.", icon=":material/info:")
    st.stop()
job = get_job(src)
objs = scope_objects(job.objects, src.database, src.schema) if job else None
if not objs:
    st.info("Reading the catalog. The mapping appears here once the assessment has read the tables.",
            icon=":material/hourglass_top:")
    st.stop()

with st.expander("How to read this page"):
    st.markdown(
        "- **ok**: direct equivalent. **review**: works but behavior or size differs, see the note. "
        "**manual**: no standard mapping, decide by hand.\n"
        "- CHAR / VARCHAR lengths are copied as Db2 reports them. Db2 may count bytes where PostgreSQL counts "
        "characters, so the target is never too small.\n"
        "- Generated DDL has columns, NOT NULL and identity only: no defaults, keys, foreign keys or indexes.\n"
        "- Nothing is changed on the database."
    )

scope_name = objs["schema"] or "all schemas"
conn = (src.database, src.container, src.host, src.port)
try:
    df = _mapped_columns(src, conn, objs["schema"] or "")
except (Db2Error, ValueError) as exc:
    st.error(f"Could not read the columns: {exc}")
    st.stop()
if df.empty:
    st.caption("No tables in this selection.")
    st.stop()

summ = (df.groupby(["db2_type", "pg_type", "risk"]).size().rename("columns").reset_index()
        .sort_values("columns", ascending=False))
all_ddl = "\n\n".join(generate_pg_ddl(s, t, g.to_dict("records")) for (s, t), g in df.groupby(["schema", "table"]))

with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
    st.subheader(f"{objs['database']} / {scope_name}")
    with st.container(horizontal=True, vertical_alignment="center"):
        st.download_button(
            "Download mapping (.xlsx)",
            icon=":material/download:",
            data=lambda: convert_df_to_excel_bytes({"Mapping": df.drop(columns=["nulls", "generated", "codepage"]),
                                                    "Summary": summ}),
            file_name=f"pg_mapping_{objs['database']}_{objs['schema'] or 'all'}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        st.download_button(
            "Download all DDL (.sql)",
            icon=":material/download:",
            data=all_ddl,
            file_name=f"pg_{objs['database']}_{objs['schema'] or 'all'}.sql",
            mime="text/plain",
        )

with st.grid(5):
    st.metric("Tables", df.groupby(["schema", "table"]).ngroups, border=True, height="stretch")
    st.metric("Columns", len(df), border=True, height="stretch")
    for r in RISKS:
        st.metric(r.capitalize(), int((df["risk"] == r).sum()), border=True, height="stretch")

shown_cols = {"column": "Column", "db2_type": "Db2 type", "length": "Length", "scale": "Scale",
              "pg_type": "PostgreSQL type", "nullable": "Nullable", "risk": "Risk", "note": "Note"}
t_all, t_table, t_sum = st.tabs(["All columns", "By table & DDL", "Type summary"])

with t_all:
    c1, c2 = st.columns(2)
    q = c1.text_input("Table or column", key="pg_filter_text", placeholder="name contains...")
    risk_sel = c2.pills("Risk", RISKS, selection_mode="multi", default=RISKS, key="pg_filter_risk")
    view = df[df["risk"].isin(risk_sel or [])]
    if q:
        mask = (view["table"].str.contains(q, case=False, regex=False)
                | view["column"].str.contains(q, case=False, regex=False))
        view = view[mask]
    st.dataframe(view[["schema", "table"] + list(shown_cols)].rename(columns={"schema": "Schema", "table": "Table",
                                                                              **shown_cols}),
                 hide_index=True, alt="All table columns with Db2 type, PostgreSQL type and risk")

with t_table:
    tables = df[["schema", "table"]].drop_duplicates().itertuples(index=False)
    pairs = [(s, t) for s, t in tables]
    pick = st.selectbox("Table", range(len(pairs)), format_func=lambda i: f"{pairs[i][0]}.{pairs[i][1]}",
                        index=0 if pairs else None, placeholder="Pick a table...", key="pg_table_pick")
    if pick is not None:
        schema, table = pairs[pick]
        tcols = df[(df["schema"] == schema) & (df["table"] == table)]
        st.dataframe(tcols[list(shown_cols)].rename(columns=shown_cols), hide_index=True,
                     alt=f"Columns of {schema}.{table} with Db2 type and PostgreSQL type")
        ddl = generate_pg_ddl(schema, table, tcols.to_dict("records"))
        st.code(ddl, language="sql", line_numbers=True)
        st.download_button("Download .sql", data=ddl, icon=":material/download:", key="pg_one_dl",
                           file_name=f"{schema}.{table}.pg.sql", mime="text/plain")

with t_sum:
    st.dataframe(summ.rename(columns={"db2_type": "Db2 type", "pg_type": "PostgreSQL type", "risk": "Risk",
                                      "columns": "Columns"}),
                 hide_index=True, alt="Count of columns per Db2 type and PostgreSQL type")
    bad = df[df["risk"] != OK]
    if len(bad):
        st.caption(f"{int((df['risk'] == REVIEW).sum())} column(s) to review, "
                   f"{int((df['risk'] == MANUAL).sum())} to map by hand.")
