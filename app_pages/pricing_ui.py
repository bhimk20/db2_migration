"""
Shared pricing widgets for the Home and DB2 assessment pages (helper module, not a registered page).
Region and purchase model live in session state, so both pages show the same choice. Currency is CAD.
"""

from typing import Any, Dict, List, Optional, Tuple

import streamlit as st

from core.azure_catalog import TARGET_POSTGRESQL, load_catalog
from core.azure_pricing import (
    CURRENCY,
    MODELS,
    REGIONS,
    PricingError,
    estimate_target_cost,
    load_target_prices,
)
from core.target_recommender import TARGETS

REGION_KEY, MODEL_KEY = "price_region", "price_model"


@st.cache_data(show_spinner="Reading Azure prices...", ttl=3600)
def _prices(target: str, region: str) -> Dict[str, Any]:
    return load_target_prices(target, region)


@st.cache_data(show_spinner="Loading regional resource catalog...", ttl=3600)
def _cached_public_catalog(target: str, region: str, cache_bust: int = 0) -> Tuple[List[Dict[str, Any]], str]:
    return load_catalog(target, region, auth_state=None)


def get_regional_catalog(target: str, region: str) -> Tuple[List[Dict[str, Any]], str]:
    """Loads regional SKUs using in-app Azure auth (if signed in) or cached public pricing APIs."""
    ss = st.session_state
    auth_state = ss.get("azure_auth")
    cache_bust = int(ss.get("catalog_cache_bust", 0))
    if auth_state and auth_state.get("subscription_id"):
        arm_cache = ss.setdefault("_arm_catalog_cache", {})
        ckey = (target, region, auth_state["subscription_id"], cache_bust)
        if ckey not in arm_cache:
            arm_cache[ckey] = load_catalog(target, region, auth_state=auth_state)
        return arm_cache[ckey]
    return _cached_public_catalog(target, region, cache_bust)


def catalog_source_badge(source: str) -> Tuple[str, str, str]:
    """Returns (label, color, icon) for a catalog source."""
    if source == "arm":
        return "Live ARM catalog", "green", ":material/verified:"
    if source == "retail_api":
        return "Public API catalog", "blue", ":material/public:"
    return "Offline fallback catalog", "orange", ":material/cloud_off:"


def pricing_controls(key: str) -> Tuple[str, str]:
    """Region picker + purchase model. Returns (region, model key 'payg' | '1y' | '3y').
    The choice is kept in plain session keys (widget state is dropped when a page is left), so App sizing and the
    assessment page show the same values. `key` makes the widget ids unique per page."""
    ss = st.session_state
    c1, c2 = st.columns([2, 3])
    region = c1.selectbox("Azure region", REGIONS, index=REGIONS.index(ss.get(REGION_KEY, REGIONS[0])),
                          key=f"{key}_region", help=f"Prices come live from the Azure Retail Prices API in {CURRENCY}.")
    model = c2.segmented_control("Pricing", list(MODELS), default=ss.get(MODEL_KEY, "Pay-as-you-go"),
                                 key=f"{key}_model", required=True,
                                 help="Reserved = commit to 1 or 3 years for a lower rate. Burstable has no reservations.")
    ss[REGION_KEY], ss[MODEL_KEY] = region, model
    return region, MODELS[model]


def cost_for(
    rec: Dict[str, Any],
    region: str,
    model: str,
    warn: bool = True,
    target: str = TARGET_POSTGRESQL,
    ahb: bool = False,
    oracle_byol: bool = False,
    sql_license_mode: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Cost estimate of one recommendation, or None (with a warning) when prices cannot be read."""
    try:
        return estimate_target_cost(
            target,
            rec,
            _prices(target, region),
            model=model,
            egress_gb=0.0,
            ahb=ahb,
            oracle_byol=oracle_byol,
            sql_license_mode=sql_license_mode,
        )
    except PricingError as exc:
        if warn:
            st.warning(f"No cost estimate: {exc}", icon=":material/payments:")
        return None


def money(value: float) -> str:
    return f"CA${value:,.0f}"


PRICING_CAPTION = ("All costs are shown in CAD (estimate, not a quote). Counts compute, storage, paid extra IOPS "
                   "and the HA standby. Backup storage is not included yet.")


def workload_measurements_expander(
    key_prefix: Any,
    placeholders: Optional[Dict[str, str]] = None,
    persist_state: Optional[str] = None,
) -> Dict[str, Any]:
    """Shared 'Advanced workload measurements (optional)' expander used by App sizing and DB2 assessment."""
    ss = st.session_state
    ss.setdefault(f"memprof_{key_prefix}", "Auto")
    ph = placeholders or {}
    extra: Dict[str, Any] = {"persist_state": persist_state} if persist_state else {}

    with st.expander("Advanced workload measurements (optional)", icon=":material/tune:"):
        st.caption(
            "Leave a field blank to use the default or sampled value. Each number you add overrides the estimate "
            "with a measurement from your own workload."
        )
        t_cpu, t_mem, t_sto, t_conn = st.tabs(["CPU", "Memory", "Storage and IOPS", "Connections"])
        with t_cpu:
            st.number_input(
                "Peak CPU utilization of the source (%)",
                min_value=1.0,
                max_value=100.0,
                value=None,
                step=5.0,
                placeholder=ph.get("peak_cpu_pct", "Unknown"),
                key=f"peak_cpu_{key_prefix}",
                help="Busiest-hour CPU on the source servers. vCores = source cores x peak% / 65% target, so a server that peaks at 30% needs far fewer Azure cores than it has today.",
                **extra,
            )
            st.caption("Blank: use sampled peak CPU (if available) or size from allocated source cores 1:1.")
        with t_mem:
            st.number_input(
                "Hot working set (GB)",
                min_value=1.0,
                value=None,
                step=1.0,
                placeholder=ph.get("working_set_gb", "Unknown"),
                key=f"ws_{key_prefix}",
                help="Tables and indexes touched in a normal hour. RAM target = 1.5 x this.",
                **extra,
            )
            st.segmented_control(
                "Memory profile",
                ["Auto", "General Purpose", "Memory Optimized"],
                required=True,
                key=f"memprof_{key_prefix}",
                help="Auto picks E-series only when it reaches the RAM target with fewer vCores. General Purpose = 4 GiB/vCore. Memory Optimized = 8 GiB/vCore.",
                **extra,
            )
            st.caption("Blank working set: size from source RAM (x1.25, or 1:1 when the headroom would jump a SKU).")
        with t_sto:
            s1, s2 = st.columns(2)
            s1.number_input(
                "Data growth per month (GB)",
                min_value=0.0,
                value=None,
                step=1.0,
                placeholder=ph.get("growth_gb_per_month", "Unknown"),
                key=f"growth_{key_prefix}",
                help="Storage is sized for 12 months of growth, then +30% for MVCC/WAL/bloat. Storage can never shrink.",
                **extra,
            )
            s2.number_input(
                "Peak IOPS observed",
                min_value=1,
                value=None,
                step=500,
                placeholder=ph.get("peak_iops", "Unknown"),
                key=f"iops_{key_prefix}",
                help="Busiest-hour disk IOPS on the source. Provisioned at peak + 30%. May raise the VM size (VM caps) or add paid SSD v2 IOPS.",
                **extra,
            )
            st.caption("Effective IOPS = the lower of the disk's IOPS and the VM's cap. Learn how in Research & guide, Storage lesson.")
        with t_conn:
            c1, c2, c3 = st.columns(3)
            c1.number_input("App instances", min_value=1, value=None, step=1, placeholder="Unknown", key=f"inst_{key_prefix}", **extra)
            c2.number_input(
                "Pool size each",
                min_value=1,
                value=None,
                step=1,
                placeholder="Unknown",
                key=f"pool_{key_prefix}",
                help="Keep app pools small: 5 to 20.",
                **extra,
            )
            c3.number_input("Workers + admin tools", min_value=0, value=None, step=1, placeholder="0", key=f"otherconn_{key_prefix}", **extra)
            st.caption("Total client connections = instances x pool + others. Checked against the server's max_connections.")

    peak_cpu = ss.get(f"peak_cpu_{key_prefix}")
    working_set = ss.get(f"ws_{key_prefix}")
    mem_profile = ss.get(f"memprof_{key_prefix}") or "Auto"
    growth = ss.get(f"growth_{key_prefix}") or None
    peak_iops = ss.get(f"iops_{key_prefix}")
    n_inst = ss.get(f"inst_{key_prefix}")
    pool_sz = ss.get(f"pool_{key_prefix}")
    other_conn = ss.get(f"otherconn_{key_prefix}")
    client_conns = int(n_inst * pool_sz + (other_conn or 0)) if n_inst and pool_sz else None

    return {
        "peak_cpu_pct": peak_cpu,
        "working_set_gb": working_set,
        "memory_profile": mem_profile,
        "growth_gb_per_month": growth,
        "peak_iops": peak_iops,
        "client_connections": client_conns,
    }

OPTION_META = {
    "conservative": ("Most headroom", "green", ":green[:material/shield:]"),
    "balanced": ("Default", "blue", ":blue[:material/verified:]"),
    "lean": ("Least headroom", "orange", ":orange[:material/bolt:]"),
}
CARD_ACCENT_CSS = """
<style>
.st-key-rec_card_conservative {
    border-top: 4px solid #16a34a;
    background: rgba(22, 163, 74, 0.04);
}
.st-key-rec_card_balanced {
    border-color: rgba(37, 99, 235, 0.35);
    border-top: 4px solid #2563eb;
    background: rgba(37, 99, 235, 0.05);
}
.st-key-rec_card_lean {
    border-top: 4px solid #ea580c;
    background: rgba(234, 88, 12, 0.04);
}
</style>
"""


def render_recommendation_cards(
    options: Dict[str, Dict[str, Any]],
    region: str,
    price_model: str,
    key_prefix: str = "rec_card",
    target: str = TARGET_POSTGRESQL,
    ahb: bool = False,
    oracle_byol: bool = False,
    sql_license_mode: Optional[str] = None,
) -> Tuple[Dict[str, Optional[Dict[str, Any]]], Optional[Dict[str, Any]]]:
    """Render the 3 colored recommendation cards (Conservative, Balanced, Lean) and return (costs, balanced_cost)."""
    costs = {
        name: cost_for(
            item["rec"],
            region,
            price_model,
            warn=name == "balanced",
            target=target,
            ahb=ahb,
            oracle_byol=oracle_byol,
            sql_license_mode=sql_license_mode,
        )
        for name, item in options.items()
    }
    balanced_cost = costs.get("balanced")
    vcpu_unit = TARGETS.get(target, {}).get("vcpu_unit", "vCores")

    st.html(CARD_ACCENT_CSS)
    cards = st.columns(len(options))
    for col, (name, item) in zip(cards, options.items()):
        o = item["rec"]
        s = o["recommended_sku"]
        badge_text, badge_color, tier_icon = OPTION_META.get(name, ("Option", "gray", ":material/tune:"))
        c_ = costs.get(name)
        with col, st.container(border=True, height="stretch", key=f"{key_prefix}_{name}"):
            with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
                st.markdown(f"#### {tier_icon} {name.title()}")
                st.badge(badge_text, color=badge_color)
            st.caption(f"{s['tier']} · Target peak CPU {item['target_cpu_utilization']:.0%}")

            if c_:
                if name == "balanced" or not balanced_cost:
                    cost_delta, delta_color = "Recommended baseline", "off"
                else:
                    diff = c_["monthly"] - balanced_cost["monthly"]
                    if abs(diff) < 1:
                        cost_delta, delta_color = "Same cost as Balanced", "off"
                    else:
                        sign = "+" if diff > 0 else "-"
                        cost_delta, delta_color = f"{sign}{money(abs(diff))}/mo vs Balanced", "inverse"
                st.metric(
                    "Estimated monthly (CAD)",
                    f"~{money(c_['monthly'])}",
                    cost_delta,
                    delta_color=delta_color,
                    delta_arrow="off",
                )
            else:
                st.metric(
                    "Estimated monthly (CAD)",
                    "Unavailable",
                    "Pricing unavailable",
                    delta_color="off",
                    delta_arrow="off",
                )

            st.markdown(f":material/dns: **`{s['sku']}`**")
            spec_l, spec_r = st.columns(2)
            with spec_l, st.container(gap=None):
                st.caption(vcpu_unit)
                st.markdown(f"**{s['vcpus']}**")
                st.space("small")
                st.caption("Storage")
                st.markdown(f"**{o['target_storage_gib']:,} GiB**")
            with spec_r, st.container(gap=None):
                st.caption("Memory")
                alloc_ram = (o.get("reasoning", {}).get("compute_sizing") or {}).get("sku_ram_gib", s["memory_gib"])
                extra_mem = float(o.get("extra_memory_gib") or 0.0)
                if extra_mem > 0:
                    st.markdown(f"**{alloc_ram:g} GiB** (+{extra_mem:g} flex)")
                else:
                    st.markdown(f"**{s['memory_gib']} GiB**")
                st.space("small")
                st.caption("Effective IOPS")
                if o.get("has_iops_slider") is False:
                    st.markdown(f"**{o['effective_iops']:,.0f} (included)**")
                else:
                    st.markdown(f"**{o['effective_iops']:,.0f}**")
            if o.get("capacity_warning"):
                st.warning(o["capacity_warning"], icon=":material/warning:")
    return costs, balanced_cost
