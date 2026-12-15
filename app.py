"""
DB2 migration - entrypoint.
Sets up the page, shared session state, the sidebar and page navigation.
Pages live in app_pages/.
"""

from pathlib import Path

import streamlit as st

from core.azure_auth import (
    DEFAULT_CLIENT_ID,
    DEFAULT_TENANT,
    AzureAuthError,
    cancel_pending_login,
    poll_browser_login,
    poll_device_code_login,
    start_browser_login,
    start_device_code_login,
)
from core.azure_catalog import clear_catalog_cache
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
    st.session_state.azure_auth = None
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

    @st.fragment(run_every=2)
    def _poll_azure_signin():
        pending = st.session_state.get("azure_pending_login")
        if not pending:
            return
        try:
            auth_res = (
                poll_browser_login(pending)
                if pending.get("mode") == "browser"
                else poll_device_code_login(pending)
            )
        except AzureAuthError as exc:
            st.session_state.azure_pending_login = None
            st.session_state.azure_auth_error = str(exc)
            st.rerun(scope="app")
            return
        if auth_res:
            st.session_state.azure_auth = auth_res
            st.session_state.azure_pending_login = None
            st.session_state.azure_auth_error = None
            st.session_state.catalog_cache_bust += 1
            st.rerun(scope="app")
            return
        if pending.get("mode") == "browser":
            st.info("Finish sign-in in your browser tab.", icon=":material/open_in_browser:")
            st.link_button("Open sign-in page", pending["auth_url"], width="stretch", icon=":material/login:")
        else:
            st.info(f"Enter code `{pending['user_code']}` at Microsoft login.", icon=":material/key:")
            st.link_button(
                "Open device login",
                pending["verification_uri"],
                width="stretch",
                icon=":material/open_in_new:",
            )
        if st.button("Cancel sign-in", key="az_cancel_login", width="stretch"):
            cancel_pending_login(pending)
            st.session_state.azure_pending_login = None
            st.rerun(scope="app")

    auth = st.session_state.get("azure_auth")
    pending_login = st.session_state.get("azure_pending_login")
    az_label = "Azure connection (signed in)" if auth else "Azure connection (public API)"
    with st.expander(az_label, expanded=bool(pending_login), icon=":material/cloud:"):
        if st.session_state.get("azure_auth_error"):
            st.error(st.session_state.azure_auth_error, icon=":material/error:")
            st.session_state.azure_auth_error = None

        if auth:
            st.badge("Live ARM API", icon=":material/verified:", color="green")
            st.caption(f"Signed in as `{auth.get('user', 'Azure user')}`")
            subs = auth.get("subscriptions") or []
            if subs:
                sub_ids = [s["id"] for s in subs]
                sub_names = {s["id"]: f"{s['name']} ({s['state']})" for s in subs}
                cur_idx = sub_ids.index(auth["subscription_id"]) if auth.get("subscription_id") in sub_ids else 0
                chosen_sub = st.selectbox(
                    "Subscription",
                    options=sub_ids,
                    index=cur_idx,
                    format_func=lambda sid: sub_names.get(sid, sid),
                    key="az_sub_pick",
                )
                if chosen_sub != auth.get("subscription_id"):
                    auth["subscription_id"] = chosen_sub
                    st.session_state.catalog_cache_bust += 1
                    st.rerun()
            else:
                st.warning("No Azure subscriptions found for this account.", icon=":material/warning:")

            c_ref, c_out = st.columns(2)
            if c_ref.button("Refresh", icon=":material/refresh:", key="az_refresh_cat", width="stretch"):
                clear_catalog_cache()
                st.session_state.catalog_cache_bust += 1
                st.rerun()
            if c_out.button("Sign out", icon=":material/logout:", key="az_sign_out", width="stretch"):
                st.session_state.azure_auth = None
                st.session_state.catalog_cache_bust += 1
                st.rerun()
        elif pending_login:
            _poll_azure_signin()
        else:
            st.badge("Public API mode", icon=":material/public:", color="blue")
            st.caption("Sign in with Microsoft directly from this app to query live Azure ARM SKU & IOPS capabilities (no local Azure CLI needed).")
            tenant_val = st.text_input(
                "Tenant ID (optional)",
                value=st.session_state.get("az_tenant_input", ""),
                placeholder=DEFAULT_TENANT,
                key="az_tenant_input",
                help="Leave blank for multi-tenant ('organizations'), or enter your Entra ID tenant ID/domain.",
            ).strip() or DEFAULT_TENANT
            client_val = st.text_input(
                "Client ID (optional)",
                value=st.session_state.get("az_client_input", ""),
                placeholder="Default Microsoft public client",
                key="az_client_input",
                help="Leave blank to use Microsoft's built-in public client ID, or enter a custom App Registration client ID.",
            ).strip() or DEFAULT_CLIENT_ID

            if st.button("Sign in with Microsoft", type="primary", icon=":material/login:", key="az_browser_login", width="stretch"):
                try:
                    st.session_state.azure_pending_login = start_browser_login(tenant=tenant_val, client_id=client_val)
                    st.rerun()
                except AzureAuthError as exc:
                    st.session_state.azure_auth_error = str(exc)
                    st.rerun()
            if st.button("Sign in with device code", icon=":material/key:", key="az_device_login", width="stretch"):
                try:
                    st.session_state.azure_pending_login = start_device_code_login(tenant=tenant_val, client_id=client_val)
                    st.rerun()
                except AzureAuthError as exc:
                    st.session_state.azure_auth_error = str(exc)
                    st.rerun()
            if st.button("Refresh public cache", icon=":material/refresh:", key="az_refresh_pub", width="stretch"):
                clear_catalog_cache()
                st.session_state.catalog_cache_bust += 1
                st.rerun()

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
