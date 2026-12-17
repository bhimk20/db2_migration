"""App sizing page: two-step breadcrumb workflow (Collect details -> Recommendation)."""

import re

import pandas as pd
import streamlit as st

from app_pages.azure_auth_ui import render_azure_signin_banner
from app_pages.dataset_ui import dataset_manager_panel
from app_pages.db2_connection import page_header
from app_pages.pricing_ui import (
    PRICING_CAPTION,
    catalog_source_badge,
    cost_for,
    get_regional_catalog,
    money,
    pricing_controls,
    render_recommendation_cards,
    workload_measurements_expander,
)
from core.app_lookup import (
    extract_app_numbers,
    generate_app_excel_bytes,
    lookup_application,
    summarize_source_cpu_profile,
)
from core.azure_catalog import (
    TARGET_ORACLE_PAAS,
    TARGET_ORACLE_VM,
    TARGET_POSTGRESQL,
    TARGET_SQL_MI,
    available_cpu_options,
)
from core.azure_recommender import (
    extract_domain_from_fqdn,
    generate_azure_markdown_report,
)
from core.target_recommender import TARGETS, recommend_cpu_profile, recommend_target, recommend_target_options
from core.wizard_ui import breadcrumb

WIZ_STEPS = ["Collect details", "Recommendation"]
SQL_MI_TIERS = ["General Purpose", "Business Critical"]
SQL_MI_LICENSE_MODES = ["Pay-as-you-go", "Azure Hybrid Benefit", "Hybrid failover rights"]
# Widget keys (prefixes) that must survive while their step is not on screen
WIZ_KEEP = (
    "sizing_app_pick",
    "cfg_target_",
    "cfg_sqlmi_tier_",
    "cfg_sqlmi_lic_",
    "cfg_ahb_",
    "cfg_byol_",
    "cfg_env_",
    "cfg_ha_",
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


page_header("App sizing", "Application hardware sizing & multi-target Azure planner (PostgreSQL, SQL MI, Oracle)")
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
    render_azure_signin_banner(key_prefix="step1")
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
        "Select or type an application number above to select mapped servers and compare recommendations across "
        "Azure PostgreSQL, SQL Managed Instance, and Oracle.",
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
env_key, ha_key, dom_key = f"cfg_env_{k}", f"cfg_ha_{k}", f"cfg_domain_{k}"
target_key = f"cfg_target_{k}"
sqlmi_tier_key, ahb_key, sqlmi_lic_key, byol_key = (
    f"cfg_sqlmi_tier_{k}",
    f"cfg_ahb_{k}",
    f"cfg_sqlmi_lic_{k}",
    f"cfg_byol_{k}",
)
if isinstance(ss.get(env_key), str):
    ss[env_key] = ss[env_key] == "Production"
ss.setdefault(env_key, auto_prod)
ss.setdefault(ha_key, bool(ss[env_key]))
ss.setdefault(target_key, TARGET_POSTGRESQL)
ss.setdefault(sqlmi_tier_key, "General Purpose")
if ss.get(sqlmi_tier_key) not in SQL_MI_TIERS:
    ss[sqlmi_tier_key] = "General Purpose"
if sqlmi_lic_key not in ss:
    ss[sqlmi_lic_key] = "Azure Hybrid Benefit" if ss.get(ahb_key) else "Pay-as-you-go"
elif ss.get(sqlmi_lic_key) not in SQL_MI_LICENSE_MODES:
    ss[sqlmi_lic_key] = "Pay-as-you-go"
ss[ahb_key] = ss[sqlmi_lic_key] != "Pay-as-you-go"
ss.setdefault(byol_key, False)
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
            "Compare Azure targets",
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

chosen_target = ss.get(target_key, TARGET_POSTGRESQL)
target_meta = TARGETS[chosen_target]
sqlmi_tier = ss.get(sqlmi_tier_key, "General Purpose")
if sqlmi_tier not in SQL_MI_TIERS:
    sqlmi_tier = "General Purpose"
sql_license_mode = ss.get(sqlmi_lic_key, "Pay-as-you-go")
if sql_license_mode not in SQL_MI_LICENSE_MODES:
    sql_license_mode = "Pay-as-you-go"
use_ahb = sql_license_mode != "Pay-as-you-go"
ss[ahb_key] = use_ahb
use_byol = bool(ss.get(byol_key, False))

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
    sql_mi_tier=sqlmi_tier,
    ahb=use_ahb,
    sql_license_mode=sql_license_mode,
    oracle_byol=use_byol,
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
source_cpu_profile = summarize_source_cpu_profile(filtered_servers_df)

# ---------------- ALL-SERVICES COMPARISON CARD ----------------
with st.container(border=True):
    cmp_h, cmp_ha = st.columns([3, 3], vertical_alignment="center")
    with cmp_h:
        st.markdown("#### Compare Azure database services")
        st.caption("Recommendations for every supported Azure database service. Compare options below and select one to customize or export.")
    with cmp_ha:
        with st.container(horizontal=True, horizontal_alignment="right"):
            is_prod_workload = st.toggle(
                "Production workload",
                key=env_key,
                help="Controls production vs. dev/test compute tiers (e.g. General Purpose vs. Burstable on PostgreSQL).",
            )
            ha_enabled = st.toggle(
                "Zone-redundant HA",
                key=ha_key,
                help="Switch off to size as single-zone / locally redundant without zone-redundant standby charges.",
            )

    ha_option = "Zone-Redundant HA (Dual-Zone Standby)" if ha_enabled else "Standalone (Single Zone)"
    region_, model_ = pricing_controls("app_sizing")

    all_catalogs = {}
    all_targets_summary = []
    cmp_cols = st.columns(len(TARGETS))
    for col, (tid, tmeta) in zip(cmp_cols, TARGETS.items()):
        t_cat, t_src = get_regional_catalog(tid, region_)
        all_catalogs[tid] = (t_cat, t_src)
        t_arch = ss.get(f"cfg_cpu_arch_{k}_{tid}", "Auto")
        t_gen = ss.get(f"cfg_series_gen_{k}_{tid}", "Auto")
        t_rec = recommend_target(
            tid,
            catalog=t_cat,
            cpu_arch=t_arch,
            series_gen=t_gen,
            source_cpu_profile=source_cpu_profile,
            vcpus=filt_vcpus,
            ram_gb=filt_ram,
            disk_gb=filt_disk,
            source_engine=source_engine,
            is_production=is_prod_workload,
            ha_override=ha_enabled,
            **adv_args,
        )
        t_sku = t_rec["recommended_sku"]
        t_cost = cost_for(
            t_rec,
            region_,
            model_,
            warn=False,
            target=tid,
            ahb=use_ahb,
            oracle_byol=use_byol,
            sql_license_mode=sql_license_mode,
        )
        t_alloc_ram = (t_rec.get("reasoning", {}).get("compute_sizing") or {}).get("sku_ram_gib", t_sku["memory_gib"])
        t_ha = (t_rec["reasoning"].get("high_availability") or {}).get("mode", "")
        all_targets_summary.append({
            "Target Resource": tmeta["full_name"],
            "Recommended SKU": t_sku["sku"],
            "Tier": t_sku["tier"],
            "CPU Architecture": t_sku.get("cpu_arch", ""),
            "Series": t_sku.get("series_gen", ""),
            "Processor": t_sku.get("processor", ""),
            "Compute": f"{t_sku['vcpus']} {tmeta['vcpu_unit']}",
            "RAM (GiB)": t_alloc_ram,
            "Storage (GiB)": t_rec["target_storage_gib"],
            "Effective IOPS": t_rec["effective_iops"],
            "HA Mode": t_ha,
            "Monthly cost (CAD)": round(t_cost["monthly"], 2) if t_cost else None,
        })

        is_selected = tid == chosen_target
        with col, st.container(border=True, height="stretch"):
            with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
                st.markdown(f"**{tmeta['icon']} {tmeta['label']}**")
                if is_selected:
                    st.badge("Selected", color="green")
            st.metric(
                "Est. monthly (CAD)",
                f"~{money(t_cost['monthly'])}" if t_cost else "Unavailable",
                f"{t_sku.get('cpu_arch', '')} · {t_sku.get('series_gen', '')}",
                delta_color="off",
                delta_arrow="off",
            )
            st.markdown(f":material/dns: **`{t_sku['sku']}`**")
            st.caption(
                f"{t_sku['tier']}\n\n"
                f"**{t_sku['vcpus']}** {tmeta['vcpu_unit']} · **{t_alloc_ram:.0f} GiB** RAM · **{t_rec['target_storage_gib']:,} GiB**"
            )
            if st.button(
                "Selected" if is_selected else "Select",
                type="primary" if is_selected else "secondary",
                icon=":material/check:" if is_selected else ":material/arrow_forward:",
                key=f"pick_target_{k}_{tid}",
                disabled=is_selected,
                width="stretch",
            ):
                ss[target_key] = tid
                st.rerun()

scope_caption.caption(
    f"Selected: **{target_meta['full_name']}** · Environment: **{'Production' if is_prod_workload else 'Non-production'}** · "
    f"Domain: `{chosen_domain}` · **{len(filtered_servers_df)}** of {len(domain_df)} server(s) selected"
)

# ---------------- SELECTED TARGET DEEP-DIVE ----------------
with st.container(border=True):
    head, actions = st.columns([4, 2], vertical_alignment="center")
    with actions:
        dl_slot = st.empty()

    # Target-specific controls for the selected service
    if chosen_target == TARGET_SQL_MI:
        c_t1, c_t2 = st.columns([2, 3], vertical_alignment="bottom")
        c_t1.segmented_control(
            "SQL MI service tier",
            options=SQL_MI_TIERS,
            key=sqlmi_tier_key,
            required=True,
            help="General Purpose (Next-gen) uses remote storage with an IOPS slider; Business Critical uses local NVMe SSD (4,000 IOPS/vCore included).",
        )
        c_t2.segmented_control(
            "SQL Server license",
            options=SQL_MI_LICENSE_MODES,
            key=sqlmi_lic_key,
            required=True,
            help="Pay-as-you-go includes SQL Server licensing; Azure Hybrid Benefit and Hybrid failover rights exclude the SQL Server license cost.",
        )
        sqlmi_tier = ss.get(sqlmi_tier_key, "General Purpose")
        sql_license_mode = ss.get(sqlmi_lic_key, "Pay-as-you-go")
        use_ahb = sql_license_mode != "Pay-as-you-go"
        ss[ahb_key] = use_ahb
        adv_args["sql_mi_tier"] = sqlmi_tier
        adv_args["ahb"] = use_ahb
        adv_args["sql_license_mode"] = sql_license_mode
    elif chosen_target == TARGET_ORACLE_PAAS:
        st.toggle(
            "Bring Your Own License (BYOL)",
            key=byol_key,
            help="Apply Oracle BYOL ECPU pricing instead of License Included.",
        )
        use_byol = bool(ss.get(byol_key, False))
        adv_args["oracle_byol"] = use_byol
    elif chosen_target == TARGET_ORACLE_VM:
        st.caption("Prefers constrained-core Azure VMs (e.g. `E16-4ds_v5`, `E32-8bds_v5`) to keep RAM/IOPS high while minimizing Oracle processor license count.")

    catalog, cat_source = all_catalogs[chosen_target]
    cat_label, cat_color, cat_icon = catalog_source_badge(cat_source)
    auto_cpu = recommend_cpu_profile(
        target=chosen_target,
        catalog=catalog,
        vcpus=filt_vcpus,
        ram_gb=filt_ram,
        disk_gb=filt_disk,
        is_production=is_prod_workload,
        peak_cpu_pct=peak_cpu,
        working_set_gb=working_set,
        growth_gb_per_month=growth,
        peak_iops=peak_iops,
        sql_mi_tier=sqlmi_tier,
        source_cpu_profile=source_cpu_profile,
    )

    avail_archs, avail_gens = available_cpu_options(catalog)
    arch_opts = ["Auto"] + avail_archs
    gen_opts = ["Auto"] + avail_gens
    arch_key = f"cfg_cpu_arch_{k}_{chosen_target}"
    gen_key = f"cfg_series_gen_{k}_{chosen_target}"
    if ss.get(arch_key) not in arch_opts:
        ss[arch_key] = "Auto"
    if ss.get(gen_key) not in gen_opts:
        ss[gen_key] = "Auto"

    c_arch, c_gen = st.columns(2)
    cpu_arch = c_arch.selectbox(
        "CPU architecture",
        options=arch_opts,
        format_func=lambda v: f"Auto (Recommended: {auto_cpu['recommended_arch']})" if v == "Auto" else v,
        key=arch_key,
        help="Auto recommends the best CPU architecture for this workload and region; pick another option to override.",
    )
    series_gen = c_gen.selectbox(
        "Series / generation",
        options=gen_opts,
        format_func=lambda v: f"Auto (Recommended: {auto_cpu['recommended_series']})" if v == "Auto" else v,
        key=gen_key,
        help="Auto recommends the best hardware series/generation for this workload and region; pick another option to override.",
    )

    options = recommend_target_options(
        chosen_target,
        catalog=catalog,
        cpu_arch=cpu_arch,
        series_gen=series_gen,
        source_cpu_profile=source_cpu_profile,
        vcpus=filt_vcpus,
        ram_gb=filt_ram,
        disk_gb=filt_disk,
        source_engine=source_engine,
        is_production=is_prod_workload,
        ha_override=ha_enabled,
        **adv_args,
    )
    azure_rec = options["balanced"]["rec"]
    baseline_rec = recommend_target(
        chosen_target,
        catalog=catalog,
        cpu_arch=cpu_arch,
        series_gen=series_gen,
        source_cpu_profile=source_cpu_profile,
        vcpus=filt_vcpus,
        ram_gb=filt_ram,
        disk_gb=filt_disk,
        source_engine=source_engine,
        is_production=is_prod_workload,
        ha_override=ha_enabled,
        sql_mi_tier=sqlmi_tier,
        ahb=use_ahb,
        sql_license_mode=sql_license_mode,
        oracle_byol=use_byol,
    )

    sku_meta = azure_rec["recommended_sku"]
    why = azure_rec["reasoning"]
    ha_mode_label = (why.get("high_availability") or {}).get("mode") or (
        "Zone-Redundant HA" if azure_rec["ha_enabled"] else "Standalone"
    )

    with head:
        st.markdown(f"#### {target_meta['label']}: `{sku_meta['sku']}`")
        with st.container(horizontal=True, vertical_alignment="center"):
            badge_color = "violet" if "Memory" in sku_meta["tier"] or "Critical" in sku_meta["tier"] else "blue"
            st.badge(sku_meta["tier"], color=badge_color)
            st.badge(
                ha_mode_label,
                icon=":material/shield:" if azure_rec["ha_enabled"] else ":material/dns:",
                color="green" if azure_rec["ha_enabled"] else "gray",
            )
            st.badge(cat_label, icon=cat_icon, color=cat_color)
            arch_txt = f" · CPU: `{sku_meta['cpu_arch']}`" if sku_meta.get("cpu_arch") else ""
            gen_txt = f" · Series: `{sku_meta['series_gen']}`" if sku_meta.get("series_gen") else ""
            st.caption(f"Family: `{sku_meta['family']}`{arch_txt}{gen_txt}")

    if azure_rec.get("cpu_pref_note"):
        st.info(azure_rec["cpu_pref_note"], icon=":material/info:")

    shown_options = options if peak_cpu else {"balanced": options["balanced"]}
    _, cost = render_recommendation_cards(
        shown_options,
        region_,
        model_,
        target=chosen_target,
        ahb=use_ahb,
        oracle_byol=use_byol,
        sql_license_mode=sql_license_mode,
    )
    cost_info = {"monthly": cost["monthly"], "region": region_, "model": model_} if cost else None

    cpu_rec = azure_rec.get("cpu_recommendation")
    if cpu_rec:
        with st.container(border=True):
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(":material/memory: **Processor & core recommendation**")
                st.badge(f"{cpu_rec['selected_arch']} · {cpu_rec['selected_series']}", color="blue")
                if cpu_rec.get("overridden"):
                    st.badge(
                        f"Overridden (recommended: {cpu_rec['recommended_arch']} · {cpu_rec['recommended_series']})",
                        color="orange",
                    )
            st.markdown(f"**{cpu_rec['processor']}** — {cpu_rec['cores_summary']}")
            st.caption(cpu_rec["rationale"])
            if cpu_rec.get("source_note"):
                st.caption(f":material/info: {cpu_rec['source_note']}")

    with dl_slot.container(horizontal=True, horizontal_alignment="right"):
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
                    k_: (
                        cost_for(
                            v["rec"],
                            region_,
                            model_,
                            warn=False,
                            target=chosen_target,
                            ahb=use_ahb,
                            oracle_byol=use_byol,
                            sql_license_mode=sql_license_mode,
                        )
                        or {}
                    ).get("monthly")
                    for k_, v in shown_options.items()
                },
                region=region_,
                price_model=model_,
                target_label=target_meta["full_name"],
                catalog_source=cat_label,
                all_targets_summary=all_targets_summary,
            ),
            file_name=f"{selected_app_num}_{chosen_target}_sizing_report.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key=f"dl_xlsx_{selected_app_num}",
        )
        st.download_button(
            label="Brief (.md)",
            icon=":material/description:",
            data=lambda: generate_azure_markdown_report(
                app_info,
                filtered_servers_df,
                azure_rec,
                cost_info=cost_info,
                target_label=target_meta["full_name"],
                catalog_source=cat_label,
            ).encode("utf-8"),
            file_name=f"{selected_app_num}_{chosen_target}_sizing_brief.md",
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
        sto_label = "Next-gen General Purpose" if chosen_target == TARGET_SQL_MI else "Premium SSD v2"
        st.caption(
            f":material/shopping_cart: Buy about **{azure_rec['extra_iops_to_buy']:,} extra IOPS** on {sto_label} "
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
            s_rec = recommend_target(
                chosen_target,
                catalog=catalog,
                cpu_arch=cpu_arch,
                series_gen=series_gen,
                source_cpu_profile=source_cpu_profile,
                vcpus=s_cpu,
                ram_gb=s_ram,
                disk_gb=s_disk,
                source_engine=source_engine,
                is_production=is_prod_workload,
                ha_override=ha_enabled,
                peak_cpu_pct=peak_cpu,
                working_set_gb=working_set,
                memory_profile=mem_profile,
                sql_mi_tier=sqlmi_tier,
                ahb=use_ahb,
                sql_license_mode=sql_license_mode,
                oracle_byol=use_byol,
            )
            s_sku = s_rec["recommended_sku"]
            s_alloc_ram = (s_rec.get("reasoning", {}).get("compute_sizing") or {}).get("sku_ram_gib", s_sku["memory_gib"])
            indiv_rows.append(
                {
                    "Server FQDN": s_fqdn,
                    "Source Cores": int(s_cpu),
                    "Source RAM (GB)": s_ram,
                    "Source Disk (GB)": s_disk,
                    "Target SKU": s_sku["sku"],
                    "Tier": s_sku["tier"],
                    "SKU Specs": f"{s_sku['vcpus']} {target_meta['vcpu_unit']} / {s_alloc_ram:g} GiB RAM",
                    "Target Storage (GiB)": f"{s_rec['target_storage_gib']:,}",
                    "HA Mode": (s_rec["reasoning"]["high_availability"]["mode"]),
                }
            )
        st.dataframe(
            pd.DataFrame(indiv_rows),
            height=220,
            hide_index=True,
            alt=f"Per-server {target_meta['label']} target SKU breakdown",
        )

if st.button("Back to details", icon=":material/arrow_back:", key="wiz_prev"):
    ss["wiz_step"] = 1
    st.rerun()
