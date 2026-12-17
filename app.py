"""
DB2 migration - entrypoint.
Sets up the page, shared session state, the sidebar and page navigation.
Pages live in app_pages/.
"""

from pathlib import Path

import streamlit as st

from app_pages.azure_auth_ui import render_azure_sidebar_panel
from core.azure_auth import get_cached_auth_state
from core.dataset_loader import load_dataset_from_source
from core.path_manager import load_persistent_paths

st.set_page_config(
    page_title="DB2 Migration - App Sizing & Data Explorer",
    page_icon=":material/cloud:",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Session state initialization
if "datasets" not in st.session_state:
    st.session_state.datasets = {}
if "active_app_num" not in st.session_state:
    st.session_state.active_app_num = ""
if "azure_auth" not in st.session_state:
    st.session_state.azure_auth = get_cached_auth_state()
if "azure_pending_login" not in st.session_state:
    st.session_state.azure_pending_login = None
if "azure_auth_error" not in st.session_state:
    st.session_state.azure_auth_error = None
if "catalog_cache_bust" not in st.session_state:
    st.session_state.catalog_cache_bust = 0

# Automatic restoration from saved persistent paths on startup
if "initialized_from_saved_paths" not in st.session_state:
    st.session_state.initialized_from_saved_paths = True
    saved_initial_paths = load_persistent_paths()
    slot_schemas_init = {
        "arm": "ARM SERVICE NOW FILE",
        "ba": "BA-AS-A-SERVER",
        "cmdb": "CMDB-CI-SERVER",
    }
    for s_slot, s_path in saved_initial_paths.items():
        if Path(s_path).exists():
            load_dataset_from_source(s_path, expected_schema=slot_schemas_init.get(s_slot), slot_key=s_slot)

# ---------------- SIDEBAR ----------------
with st.sidebar:
    st.title("DB2 migration")
    st.caption("Multi-target Azure sizing & migration planner")

    slots_info = [
        ("ARM Service Now", "ARM SERVICE NOW FILE", "ARM Service now", ":material/apps:"),
        ("BA_AS_SERVER", "BA-AS-A-SERVER", "ba_as_server", ":material/link:"),
        ("CMDB_CI_SERVER", "CMDB-CI-SERVER", "cmdb_ci_server", ":material/dns:"),
    ]
    loaded_schemas = {v.get("detected_schema") for v in st.session_state.datasets.values()}
    loaded_count = sum(1 for _, schema_key, _, _ in slots_info if schema_key in loaded_schemas)

    with st.expander(f"Dataset status ({loaded_count}/3)", expanded=False, icon=":material/dataset:"):
        for label, schema_key, keyword, icon in slots_info:
            meta_entry = next(
                ((k, v) for k, v in st.session_state.datasets.items() if v.get("detected_schema") == schema_key),
                None,
            )
            if meta_entry:
                fname, meta = meta_entry
                path_tag = " *(local disk)*" if meta.get("file_path") else ""
                st.markdown(f"{icon} **{label}**")
                st.badge("Loaded", icon=":material/check_circle:", color="green")
                st.caption(f"`{fname}` | Rows: **{len(meta['df']):,}**{path_tag}")
            else:
                st.markdown(f"{icon} **{label}**")
                st.badge("Not loaded", color="gray")
                st.caption(f"Waiting for upload (includes `{keyword}`)")

    render_azure_sidebar_panel()

# ---------------- NAVIGATION ----------------
pg = st.navigation({
    "Catalog sizing": [
        st.Page(
            "app_pages/app_sizing.py",
            title="App sizing",
            icon=":material/calculate:",
            default=True,
            help="Look up an application from CMDB/ServiceNow exports and size its Azure PostgreSQL target.",
        ),
        st.Page(
            "app_pages/dataset_explorer.py",
            title="Dataset explorer",
            icon=":material/table_chart:",
            help="Inspect loaded Excel and CSV datasets, filter columns, and export subsets.",
        ),
    ],
    "Live Db2 migration": [
        st.Page(
            "app_pages/db2_assessment.py",
            title="DB2 assessment",
            icon=":material/monitoring:",
            help="Connect to a live Db2 instance to measure workload, risks, and Azure PostgreSQL sizing.",
        ),
        st.Page(
            "app_pages/db2_explorer.py",
            title="DB2 explorer",
            icon=":material/database:",
            help="Browse Db2 tables, views, stored procedures, complexity scores, and DDL.",
        ),
        st.Page(
            "app_pages/pg_mapping.py",
            title="PostgreSQL mapping",
            icon=":material/swap_horiz:",
            help="Map Db2 column types to PostgreSQL types and generate CREATE TABLE DDL.",
        ),
    ],
    "Resources": [
        st.Page(
            "app_pages/research.py",
            title="Research & guide",
            icon=":material/menu_book:",
            help="Interactive lessons and full reference for Azure PostgreSQL sizing rules.",
        ),
    ],
})
pg.run()
