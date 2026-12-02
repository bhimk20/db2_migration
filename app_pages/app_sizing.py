"""App sizing page: two-step breadcrumb workflow (Collect details -> Recommendation)."""

import re

import pandas as pd
import streamlit as st

from app_pages.dataset_ui import dataset_manager_panel
from app_pages.db2_connection import page_header
from app_pages.pricing_ui import (
    PRICING_CAPTION,
    cost_for,
    money,
    pricing_controls,
    render_recommendation_cards,
    workload_measurements_expander,
)
from core.app_lookup import extract_app_numbers, generate_app_excel_bytes, lookup_application
from core.azure_recommender import (
    extract_domain_from_fqdn,
    generate_azure_markdown_report,
    recommend_azure_postgresql,
    recommend_options,
)
from core.wizard_ui import breadcrumb

WIZ_STEPS = ["Collect details", "Recommendation"]
# Widget keys (prefixes) that must survive while their step is not on screen
WIZ_KEEP = (
    "sizing_app_pick",
    "cfg_env_",
    "cfg_domain_",
    "peak_cpu_",
    "ws_",
    "memprof_",
    "growth_",
    "iops_",
    "inst_",
    "pool_",
    "otherconn_",
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Za-z])")


def _bullets(text: str, *extra: str, keep=None) -> str:
    """Markdown bullet list: one bullet per sentence of `text` (only those `keep` accepts), then `extra` lines."""
    items = [x.strip().rstrip(".") for x in _SENTENCE_END.split(text or "") if x.strip()]
    if keep:
        items = [x for x in items if keep(x)]
    return "\n".join(f"- {x}" for x in [*items, *extra])


page_header("App sizing", "Application hardware sizing & Azure PostgreSQL target planner")
dataset_manager_panel()

if not st.session_state.datasets:
    st.info(
        "Paste the paths to your ARM Service Now, BA_AS_SERVER, and CMDB_CI_SERVER files above and click "
        "**Load files**. You can also drop files, or click **Sample data** to preview application sizing right away.",
        title="Getting started",
        icon=":material/lightbulb:",
    )
    st.stop()

ss = st.session_state
# Widgets of steps that are not on screen lose their state in Streamlit, so re-save them each run.
for _k in list(ss.keys()):
    if _k.startswith(WIZ_KEEP):
        ss[_k] = ss[_k]

datasets_version = ss.get("datasets_version", 0)
if ss.get("_sizing_ds_ver") != datasets_version:
    ss["_sizing_ds_ver"] = datasets_version
    ss["sizing_app_pick"] = ss.get("active_app_num", "")
    ss["wiz_step"] = 1

step = int(ss.get("wiz_step", 1))
if step not in (1, 2):
    step = 1
    ss["wiz_step"] = 1

cached_apps = ss.get("_cached_available_apps")
if cached_apps is None or cached_apps[0] != datasets_version:
    cached_apps = (datasets_version, extract_app_numbers(ss.datasets))
    ss["_cached_available_apps"] = cached_apps
available_apps = cached_apps[1]
selected_app_num = (ss.get("sizing_app_pick") or ss.get("active_app_num") or "").strip()

# Reserve breadcrumb slot at top so `reachable` reflects any Step 1 selection made below
crumb_slot = st.empty()

app_info = {}
servers_df = pd.DataFrame()
rollup = {}

if step == 1:
    with st.container(border=True):
        picked = st.selectbox(
            "Application",
            options=[""] + available_apps,
            accept_new_options=True,
            key="sizing_app_pick",
            format_func=lambda x: "Search or type an application number (e.g. APP0001)..." if x == "" else x,
            help="Select a detected application or type an application number and press Enter.",
        )
        selected_app_num = (picked or "").strip()
        ss.active_app_num = selected_app_num

        if selected_app_num:
            lookup_key = (datasets_version, selected_app_num)
            cached = ss.get("application_lookup_result")
            if cached is None or cached["key"] != lookup_key:
                app_info, servers_df, rollup = lookup_application(selected_app_num, ss.datasets)
                ss["application_lookup_result"] = {
                    "key": lookup_key,
                    "app_info": app_info,
                    "servers_df": servers_df,
                    "rollup": rollup,
                }
            result = ss["application_lookup_result"]
            app_info, servers_df, rollup = result["app_info"], result["servers_df"], result["rollup"]

            app_name = app_info.get("Name", "Name Not Specified in Catalog")
            env = app_info.get("Environment", "Unknown")
            crit = app_info.get("Business criticality", "Unknown")
            owner = app_info.get("IT Application owner", app_info.get("Business owner", "Not Listed"))
            status = app_info.get("Install Status", "Unknown")
            arch = app_info.get("Architecture type", "N/A")

            st.subheader(f"{selected_app_num}: {app_name}")
            col_m1, col_m2, col_m3, col_m4, col_m5 = st.columns(5)
            col_m1.markdown(f"**Environment**\n\n`{env}`")
            col_m2.markdown(f"**Criticality**\n\n`{crit}`")
            col_m3.markdown(f"**Owner**\n\n{owner}")
            col_m4.markdown(f"**Status**\n\n`{status}`")
            col_m5.markdown(f"**Architecture**\n\n`{arch}`")
else:
    if selected_app_num:
        lookup_key = (datasets_version, selected_app_num)
        cached = ss.get("application_lookup_result")
        if cached is None or cached["key"] != lookup_key:
            app_info, servers_df, rollup = lookup_application(selected_app_num, ss.datasets)
            ss["application_lookup_result"] = {
                "key": lookup_key,
                "app_info": app_info,
                "servers_df": servers_df,
                "rollup": rollup,
            }
        result = ss["application_lookup_result"]
        app_info, servers_df, rollup = result["app_info"], result["servers_df"], result["rollup"]

# Render breadcrumb now that we know whether an application with servers is selected
can_reach_step2 = bool(selected_app_num and not servers_df.empty)
with crumb_slot:
    went = breadcrumb(WIZ_STEPS, step, 2 if can_reach_step2 else 1, key="wiz_crumbs")
    if went and went != step:
        ss["wiz_step"] = went
        st.rerun()

if not selected_app_num:
    if step != 1:
        ss["wiz_step"] = 1
        st.rerun()
    st.info(
        "Select or type an application number above to collect configuration details, select mapped servers, "
        "and generate your Azure PostgreSQL recommendation.",
        icon=":material/lightbulb:",
    )
    st.stop()

if servers_df.empty:
    if step != 1:
        ss["wiz_step"] = 1
        st.rerun()
    st.warning(
        f"No servers found mapped to {selected_app_num} in BA-AS-A-SERVER. Ensure the BA-AS-A-SERVER dataset is loaded.",
        icon=":material/warning:",
    )
    st.stop()

app_name = app_info.get("Name", "Name Not Specified in Catalog")
env = app_info.get("Environment", "Unknown")
crit = app_info.get("Business criticality", "Unknown")

k = selected_app_num
fq = servers_df["Server FQDN"].fillna("")
server_domains = fq.map(extract_domain_from_fqdn)
domain_list = sorted(set(server_domains))
auto_prod = (env.lower() == "production") or (crit.lower() in ["critical", "high"])
env_key, dom_key = f"cfg_env_{k}", f"cfg_domain_{k}"
if isinstance(ss.get(env_key), str):
    ss[env_key] = ss[env_key] == "Production"
ss.setdefault(env_key, auto_prod)
if ss.get(dom_key) not in domain_list:
    ss[dom_key] = domain_list[0]

chosen_domain = ss[dom_key]
domain_df = servers_df[server_domains == chosen_domain].reset_index(drop=True)
domain_fqdns = domain_df["Server FQDN"].fillna("").tolist()
sel_key = f"cfg_servers_{k}_{chosen_domain}"
ss.setdefault(sel_key, domain_fqdns)
ss.setdefault(f"memprof_{k}", "Auto")

# ---------------- STEP 1: COLLECT DETAILS ----------------
if step == 1:
    with st.container(border=True):
        st.subheader("Configuration & servers")
        if len(domain_list) <= 4:
            st.segmented_control(
                "Domain",
                options=domain_list,
                key=dom_key,
                required=True,
                help=f"{len(domain_list)} domain(s) found. Sizing uses the selected servers of this domain only.",
            )
        else:
            st.selectbox(
                "Domain",
                options=domain_list,
                key=dom_key,
                help=f"{len(domain_list)} domain(s) found. Sizing uses the selected servers of this domain only.",
            )

        chosen_domain = ss[dom_key]
        domain_df = servers_df[server_domains == chosen_domain].reset_index(drop=True)
        domain_fqdns = domain_df["Server FQDN"].fillna("").tolist()
        sel_key = f"cfg_servers_{k}_{chosen_domain}"
        ss.setdefault(sel_key, domain_fqdns)

        st.markdown(f"##### Servers in `{chosen_domain}`")
        editor_df = domain_df.copy()
        editor_df.insert(0, "Use", editor_df["Server FQDN"].fillna("").isin(ss[sel_key]))
        edited = st.data_editor(
            editor_df,
            hide_index=True,
            height=min(80 + 35 * len(editor_df), 360),
            disabled=[c for c in editor_df.columns if c != "Use"],
            key=f"srv_editor_{k}_{chosen_domain}",
            column_config={
                "Use": st.column_config.CheckboxColumn("Use", help="Include this server in the sizing", width="small")
            },
            alt="Servers of the chosen domain with a checkbox to include each one in the sizing",
        )
        ss[sel_key] = edited.loc[edited["Use"], "Server FQDN"].fillna("").tolist()
        st.caption(
            f"**{len(ss[sel_key])}** of **{len(domain_df)}** servers selected "
            f"({len(servers_df)} mapped to the application in total)"
        )

    filtered_servers_df = domain_df[domain_df["Server FQDN"].fillna("").isin(ss[sel_key])]
    if filtered_servers_df.empty:
        st.warning("No server selected. Tick at least one server in the table above to continue.", icon=":material/warning:")

    workload_measurements_expander(k)

    with st.container(horizontal=True, horizontal_alignment="right"):
        if st.button(
            "Recommend target",
            type="primary",
            icon=":material/arrow_forward:",
            icon_position="right",
            key="wiz_next",
            disabled=filtered_servers_df.empty,
        ):
            ss["wiz_step"] = 2
            st.rerun()
    st.stop()

# ---------------- STEP 2: RECOMMENDATION ----------------
filtered_servers_df = domain_df[domain_df["Server FQDN"].fillna("").isin(ss[sel_key])]
if filtered_servers_df.empty:
    ss["wiz_step"] = 1
    st.rerun()

source_engine = "IBM Db2"

peak_cpu, working_set = ss.get(f"peak_cpu_{k}"), ss.get(f"ws_{k}")
mem_profile = ss.get(f"memprof_{k}") or "Auto"
growth, peak_iops = ss.get(f"growth_{k}") or None, ss.get(f"iops_{k}")
n_inst, pool_sz, other_conn = ss.get(f"inst_{k}"), ss.get(f"pool_{k}"), ss.get(f"otherconn_{k}")

client_conns = int(n_inst * pool_sz + (other_conn or 0)) if n_inst and pool_sz else None
n_given = sum(v is not None for v in [peak_cpu, working_set, growth, peak_iops, client_conns]) + (mem_profile != "Auto")
adv_args = dict(
    peak_cpu_pct=peak_cpu,
    working_set_gb=working_set,
    memory_profile=mem_profile,
    growth_gb_per_month=growth,
    peak_iops=peak_iops,
    client_connections=client_conns,
)

# Scope summary bar
with st.container(border=True):
    with st.container(horizontal=True, vertical_alignment="center"):
        with st.container(width="stretch"):
            st.markdown(f"**{selected_app_num}: {app_name}**")
            scope_caption = st.empty()
        if st.button("Back to details", icon=":material/arrow_back:", key="wiz_prev_top", width="content"):
            ss["wiz_step"] = 1
            st.rerun()

# Sizing rollup & recommendation
filt_vcpus = float(filtered_servers_df["vCPUs"].sum())
filt_ram = float(filtered_servers_df["RAM (GB)"].sum())
filt_disk = float(filtered_servers_df["Allocated Disk (GB)"].sum())
if filt_disk <= 0:
    filt_disk = float(filtered_servers_df["In-Use Disk (GB)"].sum())

with st.container(border=True):
    head, actions = st.columns([3, 4], vertical_alignment="center")
    with actions:
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="right"):
            is_prod_workload = st.toggle(
                "Production workload (adds HA)",
                key=env_key,
                help="Switch on to get a high-availability (zone-redundant) setup.",
            )
            dl_slot = st.empty()

    ha_enabled = is_prod_workload
    ha_option = "Zone-Redundant HA (Dual-Zone Standby)" if is_prod_workload else "Standalone (Single Zone)"
    scope_caption.caption(
        f"Environment: **{'Production' if is_prod_workload else 'Non-production'}** · Domain: `{chosen_domain}` · "
        f"**{len(filtered_servers_df)}** of {len(domain_df)} server(s) selected"
    )

    options = recommend_options(
        vcpus=filt_vcpus,
        ram_gb=filt_ram,
        disk_gb=filt_disk,
        source_engine=source_engine,
        is_production=is_prod_workload,
        ha_override=ha_enabled,
        **adv_args,
    )
    azure_rec = options["balanced"]["rec"]
    baseline_rec = recommend_azure_postgresql(
        vcpus=filt_vcpus,
        ram_gb=filt_ram,
        disk_gb=filt_disk,
        source_engine=source_engine,
        is_production=is_prod_workload,
        ha_override=ha_enabled,
    )

    sku_meta = azure_rec["recommended_sku"]
    why = azure_rec["reasoning"]

    with head:
        st.markdown(f"#### Recommended target SKU: `{sku_meta['sku']}`")
        with st.container(horizontal=True, vertical_alignment="center"):
            badge_color = "violet" if "Memory" in sku_meta["tier"] else "blue"
            st.badge(sku_meta["tier"], color=badge_color)
            st.badge(
                "Zone-Redundant HA" if azure_rec["ha_enabled"] else "Standalone",
                icon=":material/shield:" if azure_rec["ha_enabled"] else ":material/dns:",
                color="green" if azure_rec["ha_enabled"] else "gray",
            )
            st.caption(f"Family: `{sku_meta['family']}`")

    region_, model_ = pricing_controls("app_sizing")
    shown_options = options if peak_cpu else {"balanced": options["balanced"]}
    _, cost = render_recommendation_cards(shown_options, region_, model_)
    cost_info = {"monthly": cost["monthly"], "region": region_, "model": model_} if cost else None

    with dl_slot.container(horizontal=True, width="content"):
        st.download_button(
            label="Excel (.xlsx)",
            icon=":material/table_view:",
            data=lambda: generate_app_excel_bytes(
                app_info,
                filtered_servers_df,
                rollup,
                azure_rec=azure_rec,
                cost_info=cost_info,
                options=shown_options,
                option_costs={
                    k_: (cost_for(v["rec"], region_, model_, warn=False) or {}).get("monthly")
                    for k_, v in shown_options.items()
                },
                region=region_,
                price_model=model_,
            ),
            file_name=f"{selected_app_num}_azure_sizing_report.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key=f"dl_xlsx_{selected_app_num}",
        )
        st.download_button(
            label="Brief (.md)",
            icon=":material/description:",
            data=lambda: generate_azure_markdown_report(app_info, filtered_servers_df, azure_rec, cost_info=cost_info).encode("utf-8"),
            file_name=f"{selected_app_num}_azure_sizing_brief.md",
            mime="text/markdown",
            key=f"dl_md_{selected_app_num}",
        )

    vm_cap = why["storage_sizing"].get("vm_iops_cap")
    st.caption(PRICING_CAPTION)
    if peak_cpu:
        st.caption("Same sizing at three CPU targets. Conservative leaves the most headroom, Lean the least.")
    else:
        st.caption("Sized 1:1 to allocated source cores. Enter **Peak CPU %** in Step 1 (CPU tab) to compare "
                   "Conservative, Balanced, and Lean options.")

    if cost:
        with st.expander("Cost breakdown", icon=":material/payments:"):
            st.markdown(
                f"- Compute: **{money(cost['compute'])}**\n"
                f"- Storage: **{money(cost['storage'])}**\n"
                f"- Extra IOPS: **{money(cost['iops'])}**\n"
                f"- Per month, {ha_option.split(' (')[0].lower()}"
            )
            for n_ in cost["notes"]:
                st.caption(n_)
            st.caption(PRICING_CAPTION)

    st.progress(n_given / 6, text=f"Sizing uses {n_given} of 6 measured inputs. The rest are default estimates.")

    if n_given:
        b, a = baseline_rec, azure_rec
        if b["recommended_sku"]["sku"] != a["recommended_sku"]["sku"]:
            st.info(
                f"Your inputs moved the SKU from `{b['recommended_sku']['sku']}` to `{a['recommended_sku']['sku']}`.",
                icon=":material/compare_arrows:",
            )
        else:
            st.caption(
                f"Your inputs kept the SKU at `{a['recommended_sku']['sku']}`. "
                f"Storage ({b['target_storage_gib']:,} to {a['target_storage_gib']:,} GiB) and IOPS notes may still differ."
            )

    if azure_rec.get("extra_iops_to_buy"):
        st.caption(
            f":material/shopping_cart: Buy about **{azure_rec['extra_iops_to_buy']:,} extra IOPS** on Premium SSD v2 "
            "(billed separately) to cover peak + 30%."
        )
    if azure_rec.get("connections"):
        cn = azure_rec["connections"]
        (st.warning if cn["pct"] > 80 else st.success)(cn["message"], icon=":material/cable:")
    if azure_rec.get("capacity_warning"):
        st.error(azure_rec["capacity_warning"], icon=":material/error:")
    if not vm_cap:
        st.caption("VM IOPS cap for this SKU is not in our data, so effective IOPS may be lower.")
    if sku_meta["tier"] == "Burstable":
        st.warning(
            "Dev/test only. Burstable is not supported for production. Stop the server off-hours.",
            icon=":material/warning:",
        )

# Optional per-server breakdown when multiple servers are selected
if len(filtered_servers_df) > 1:
    with st.expander(f"Per-server Azure target breakdown ({len(filtered_servers_df)} servers)", icon=":material/dns:"):
        indiv_rows = []
        for _, srow in filtered_servers_df.iterrows():
            s_fqdn = srow["Server FQDN"]
            s_cpu = float(srow["vCPUs"])
            s_ram = float(srow["RAM (GB)"])
            s_disk = (
                float(srow["Allocated Disk (GB)"])
                if float(srow["Allocated Disk (GB)"]) > 0
                else float(srow["In-Use Disk (GB)"])
            )
            s_rec = recommend_azure_postgresql(
                vcpus=s_cpu,
                ram_gb=s_ram,
                disk_gb=s_disk,
                source_engine=source_engine,
                is_production=is_prod_workload,
                ha_override=ha_enabled,
                peak_cpu_pct=peak_cpu,
                working_set_gb=working_set,
                memory_profile=mem_profile,
            )
            s_sku = s_rec["recommended_sku"]
            indiv_rows.append(
                {
                    "Server FQDN": s_fqdn,
                    "Source Cores": int(s_cpu),
                    "Source RAM (GB)": s_ram,
                    "Source Disk (GB)": s_disk,
                    "Azure SKU": s_sku["sku"],
                    "Azure Tier": s_sku["tier"],
                    "SKU Specs": f"{s_sku['vcpus']} vCPU / {s_sku['memory_gib']} GiB RAM",
                    "Target Storage (GiB)": f"{s_rec['target_storage_gib']:,}",
                    "HA Mode": "Zone-Redundant" if s_rec["ha_enabled"] else "Standalone",
                }
            )
        st.dataframe(
            pd.DataFrame(indiv_rows),
            height=220,
            hide_index=True,
            alt="Per-server Azure PostgreSQL target SKU breakdown",
        )

if st.button("Back to details", icon=":material/arrow_back:", key="wiz_prev"):
    ss["wiz_step"] = 1
    st.rerun()
