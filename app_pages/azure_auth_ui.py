"""Shared in-app Microsoft Entra ID sign-in UI for the sidebar and App Sizing Step 1."""

import streamlit as st

from core.azure_auth import (
    DEFAULT_CLIENT_ID,
    DEFAULT_TENANT,
    AzureAuthError,
    cancel_pending_login,
    clear_cached_auth_state,
    poll_browser_login,
    poll_device_code_login,
    set_cached_auth_state,
    start_browser_login,
    start_device_code_login,
)
from core.azure_catalog import clear_catalog_cache


@st.fragment(run_every=2)
def poll_pending_azure_login() -> None:
    """Background fragment that polls Entra ID / localhost callback until sign-in completes."""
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
        set_cached_auth_state(auth_res)
        st.session_state.azure_pending_login = None
        st.session_state.azure_auth_error = None
        st.session_state.catalog_cache_bust = int(st.session_state.get("catalog_cache_bust", 0)) + 1
        st.rerun(scope="app")


def _trigger_login(mode: str) -> None:
    tenant_val = (st.session_state.get("az_tenant_id") or "").strip() or DEFAULT_TENANT
    client_val = (st.session_state.get("az_client_id") or "").strip() or DEFAULT_CLIENT_ID
    try:
        st.session_state.azure_pending_login = (
            start_browser_login(tenant=tenant_val, client_id=client_val)
            if mode == "browser"
            else start_device_code_login(tenant=tenant_val, client_id=client_val)
        )
    except AzureAuthError as exc:
        st.session_state.azure_auth_error = str(exc)
    st.rerun()


def render_azure_signin_banner(key_prefix: str = "step1") -> None:
    """Compact inline Azure sign-in card for App Sizing Step 1."""
    ss = st.session_state
    auth = ss.get("azure_auth")
    pending = ss.get("azure_pending_login")

    with st.container(border=True):
        if ss.get("azure_auth_error"):
            st.error(ss.azure_auth_error, icon=":material/error:")
            ss.azure_auth_error = None

        if auth:
            with st.container(horizontal=True, vertical_alignment="center"):
                with st.container(width="stretch"):
                    with st.container(horizontal=True, vertical_alignment="center"):
                        st.markdown(":material/cloud: **Azure Cloud**")
                        st.badge("Live ARM API", icon=":material/verified:", color="green")
                    st.caption(f"Signed in as `{auth.get('user', 'Azure user')}` — regional SKUs & IOPS come live from Azure ARM.")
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
                        key=f"{key_prefix}_az_sub",
                        label_visibility="collapsed",
                    )
                    if chosen_sub != auth.get("subscription_id"):
                        auth["subscription_id"] = chosen_sub
                        set_cached_auth_state(auth)
                        ss.catalog_cache_bust = int(ss.get("catalog_cache_bust", 0)) + 1
                        st.rerun()
                if st.button("Sign out", icon=":material/logout:", key=f"{key_prefix}_az_out", width="content"):
                    ss.azure_auth = None
                    clear_cached_auth_state()
                    ss.catalog_cache_bust = int(ss.get("catalog_cache_bust", 0)) + 1
                    st.rerun()
        elif pending:
            with st.container(horizontal=True, vertical_alignment="center"):
                with st.container(width="stretch"):
                    if pending.get("mode") == "browser":
                        st.markdown(":material/open_in_browser: **Finish Microsoft sign-in in your browser tab...**")
                        st.caption("Waiting for the localhost OAuth callback. You can also click the button to reopen the sign-in page.")
                    else:
                        st.markdown(f":material/key: **Enter code `{pending['user_code']}` at Microsoft device login**")
                        st.caption("Waiting for authentication to complete...")
                if pending.get("mode") == "browser":
                    st.link_button("Open sign-in", pending["auth_url"], icon=":material/login:", width="content")
                else:
                    st.link_button("Open device login", pending["verification_uri"], icon=":material/open_in_new:", width="content")
                if st.button("Cancel", key=f"{key_prefix}_az_cancel", width="content"):
                    cancel_pending_login(pending)
                    ss.azure_pending_login = None
                    st.rerun()
        else:
            with st.container(horizontal=True, vertical_alignment="center"):
                with st.container(width="stretch"):
                    with st.container(horizontal=True, vertical_alignment="center"):
                        st.markdown(":material/cloud: **Azure Cloud sign-in (optional)**")
                        st.badge("Public API mode", icon=":material/public:", color="blue")
                    st.caption(
                        "Sign in with Microsoft directly from this app for live Azure ARM SKU & IOPS specs, "
                        "or continue without signing in using public Azure/Oracle pricing APIs."
                    )
                with st.popover("Options", icon=":material/settings:"):
                    st.text_input(
                        "Tenant ID (optional)",
                        value=ss.get("az_tenant_id", ""),
                        placeholder=DEFAULT_TENANT,
                        key=f"{key_prefix}_tenant_in",
                        on_change=lambda: ss.update({"az_tenant_id": ss[f"{key_prefix}_tenant_in"]}),
                    )
                    st.text_input(
                        "Client ID (optional)",
                        value=ss.get("az_client_id", ""),
                        placeholder="Default Microsoft public client",
                        key=f"{key_prefix}_client_in",
                        on_change=lambda: ss.update({"az_client_id": ss[f"{key_prefix}_client_in"]}),
                    )
                if st.button("Sign in with Microsoft", type="primary", icon=":material/login:", key=f"{key_prefix}_az_browser", width="content"):
                    _trigger_login("browser")
                if st.button("Device code", icon=":material/key:", key=f"{key_prefix}_az_device", width="content"):
                    _trigger_login("device_code")


def render_azure_sidebar_panel() -> None:
    """Compact Azure connection expander in the sidebar + active login poller."""
    ss = st.session_state
    auth = ss.get("azure_auth")
    pending = ss.get("azure_pending_login")
    if pending:
        poll_pending_azure_login()

    az_label = "Azure connection (signed in)" if auth else "Azure connection (public API)"
    with st.expander(az_label, expanded=bool(pending), icon=":material/cloud:"):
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
                    key="sidebar_az_sub_pick",
                )
                if chosen_sub != auth.get("subscription_id"):
                    auth["subscription_id"] = chosen_sub
                    set_cached_auth_state(auth)
                    ss.catalog_cache_bust = int(ss.get("catalog_cache_bust", 0)) + 1
                    st.rerun()
            c_ref, c_out = st.columns(2)
            if c_ref.button("Refresh", icon=":material/refresh:", key="sidebar_az_refresh", width="stretch"):
                clear_catalog_cache()
                ss.catalog_cache_bust = int(ss.get("catalog_cache_bust", 0)) + 1
                st.rerun()
            if c_out.button("Sign out", icon=":material/logout:", key="sidebar_az_sign_out", width="stretch"):
                ss.azure_auth = None
                clear_cached_auth_state()
                ss.catalog_cache_bust = int(ss.get("catalog_cache_bust", 0)) + 1
                st.rerun()
        elif pending:
            if pending.get("mode") == "browser":
                st.info("Finish sign-in in your browser tab.", icon=":material/open_in_browser:")
                st.link_button("Open sign-in page", pending["auth_url"], width="stretch", icon=":material/login:")
            else:
                st.info(f"Enter code `{pending['user_code']}` at Microsoft login.", icon=":material/key:")
                st.link_button("Open device login", pending["verification_uri"], width="stretch", icon=":material/open_in_new:")
            if st.button("Cancel sign-in", key="sidebar_az_cancel", width="stretch"):
                cancel_pending_login(pending)
                ss.azure_pending_login = None
                st.rerun()
        else:
            st.badge("Public API mode", icon=":material/public:", color="blue")
            st.caption("Sign in for live Azure ARM SKU & IOPS capabilities (no local Azure CLI needed).")
            if st.button("Sign in with Microsoft", type="primary", icon=":material/login:", key="sidebar_az_browser", width="stretch"):
                _trigger_login("browser")
            if st.button("Sign in with device code", icon=":material/key:", key="sidebar_az_device", width="stretch"):
                _trigger_login("device_code")
            if st.button("Refresh public cache", icon=":material/refresh:", key="sidebar_az_refresh_pub", width="stretch"):
                clear_catalog_cache()
                ss.catalog_cache_bust = int(ss.get("catalog_cache_bust", 0)) + 1
                st.rerun()
