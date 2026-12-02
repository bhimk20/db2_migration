"""Dataset explorer page: inspect loaded ARM, BA-AS-SERVER, and CMDB exports."""

import io
from pathlib import Path

import pandas as pd
import streamlit as st

from app_pages.dataset_ui import dataset_manager_panel
from app_pages.db2_connection import page_header
from core.dataset_loader import convert_df_to_excel_bytes
from core.schemas import KNOWN_SCHEMAS, resolve_schema

page_header("Dataset explorer", "Inspect loaded ARM, BA-AS-SERVER, and CMDB exports")
dataset_manager_panel()

if not st.session_state.datasets:
    st.info(
        "Load your ARM Service Now, BA_AS_SERVER, or CMDB_CI_SERVER files above, or click **Sample data** "
        "to explore the built-in datasets.",
        title="No datasets loaded",
        icon=":material/table_chart:",
    )
    st.stop()

total_files = len(st.session_state.datasets)
total_rows = sum(len(m["df"]) for m in st.session_state.datasets.values())
schema_types = [m["detected_schema"] for m in st.session_state.datasets.values()]
known_matched = sum(1 for s in schema_types if s != "Custom / Unknown")

kpi1, kpi2, kpi3 = st.columns(3)
kpi1.metric("Loaded files", f"{total_files}", border=True, height="stretch")
kpi2.metric("Total records", f"{total_rows:,}", border=True, height="stretch")
kpi3.metric("Recognized schemas", f"{known_matched} / {total_files}", border=True, height="stretch")

file_list = list(st.session_state.datasets.keys())
subtabs = st.tabs([f":material/description: {f}" for f in file_list])

for i, file_name in enumerate(file_list):
    with subtabs[i]:
        meta = st.session_state.datasets[file_name]
        df = meta["df"]
        detected = meta["detected_schema"]

        if meta.get("is_excel") and len(meta.get("sheets", [])) > 1:
            col_sheet, _ = st.columns([2, 4])
            with col_sheet:
                new_sheet = st.selectbox(
                    f"Select sheet for {file_name}",
                    options=meta["sheets"],
                    index=meta["sheets"].index(meta["active_sheet"]),
                    key=f"sheet_select_{file_name}",
                )
                if new_sheet != meta["active_sheet"]:
                    meta["active_sheet"] = new_sheet
                    if meta.get("file_path") and Path(meta["file_path"]).exists():
                        new_df = pd.read_excel(meta["file_path"], sheet_name=new_sheet)
                    else:
                        new_df = pd.read_excel(io.BytesIO(meta["file_bytes"]), sheet_name=new_sheet)
                    meta["df"] = new_df
                    meta["detected_schema"] = resolve_schema(file_name, new_df.columns)
                    st.rerun()

        schema_info = KNOWN_SCHEMAS.get(detected, {})
        desc = schema_info.get("description", "Uploaded custom or unclassified dataset")
        with st.container(horizontal=True, vertical_alignment="center"):
            st.badge(
                detected,
                color="blue" if detected != "Custom / Unknown" else "gray",
                icon=":material/schema:",
            )
            st.caption(desc)

        ctrl_col1, ctrl_col2, ctrl_col3 = st.columns([3, 2, 2], vertical_alignment="bottom")
        with ctrl_col1:
            search_term = st.text_input(
                "Search across all columns",
                key=f"search_{file_name}",
                placeholder="Type keyword, hostname, app number, IP...",
            )
        with ctrl_col2:
            all_cols = list(df.columns)
            selected_cols = st.multiselect(
                "Select columns to display",
                options=all_cols,
                default=all_cols if len(all_cols) <= 15 else all_cols[:15],
                key=f"cols_{file_name}",
                help=f"Total columns available: {len(all_cols)}",
            )
        with ctrl_col3:
            with st.container(horizontal=True):
                stem = file_name.rsplit(".", 1)[0]
                st.download_button(
                    label="CSV",
                    icon=":material/description:",
                    data=lambda d=df: d.to_csv(index=False).encode("utf-8"),
                    file_name=f"{stem}.csv",
                    mime="text/csv",
                    width="stretch",
                    key=f"dl_csv_{file_name}",
                )
                st.download_button(
                    label="Excel",
                    icon=":material/table_view:",
                    data=lambda d=df, s=stem: convert_df_to_excel_bytes({s: d}),
                    file_name=f"{stem}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    width="stretch",
                    key=f"dl_xlsx_{file_name}",
                )

        display_df = df if not selected_cols else df[selected_cols]
        if search_term.strip():
            mask = display_df.astype(str).apply(
                lambda row: row.str.contains(search_term.strip(), case=False, na=False).any(),
                axis=1,
            )
            filtered_df = display_df[mask]
            st.caption(f"Showing **{len(filtered_df):,}** of **{len(df):,}** rows matching `'{search_term}'`")
        else:
            filtered_df = display_df
            st.caption(f"Displaying **{len(filtered_df):,}** rows and **{len(filtered_df.columns)}** columns")

        st.dataframe(
            filtered_df,
            height=450,
            hide_index=True,
            alt=f"Records from {file_name}",
        )

        with st.expander(f"Column details & data types ({len(df.columns)} columns)", icon=":material/view_column:"):
            col_stats = []
            for col in df.columns:
                non_null = df[col].dropna()
                col_stats.append(
                    {
                        "Column Name": col,
                        "Data Type": str(df[col].dtype),
                        "Non-Null Count": f"{df[col].notna().sum():,} / {len(df):,}",
                        "Unique Values": df[col].nunique(),
                        "Sample Value": str(non_null.iloc[0]) if not non_null.empty else "—",
                    }
                )
            st.dataframe(
                pd.DataFrame(col_stats),
                height=250,
                hide_index=True,
                alt=f"Column statistics for {file_name}",
            )
