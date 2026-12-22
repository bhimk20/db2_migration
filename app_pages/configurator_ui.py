"""Azure Portal-style Compute + storage configurator (left) & live monthly cost card (right).

Helper module (not a registered Streamlit page) shared by Step 2 of App sizing.
Pre-populates all sliders and controls with the auto-recommended baseline, lets the user
tune vCores, memory (where flexible), storage, IOPS, and license options, and recalculates
live CAD costs on the right in real time.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

import streamlit as st

from app_pages.pricing_ui import cost_for
from core.azure_catalog import (
    TARGET_ORACLE_PAAS,
    TARGET_ORACLE_VM,
    TARGET_POSTGRESQL,
    TARGET_SQL_DB,
    TARGET_SQL_MI,
    filter_catalog_by_cpu_pref,
)
from core.azure_pricing import MODELS_REV


def _cad2(value: float) -> str:
    return f"CA${value:,.2f}"


def _cost_row(label: str, amount: str, sub: str = "", bold: bool = False) -> None:
    """Renders a clean left-label / right-amount row using native horizontal containers."""
    with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        left_txt = f"**{label}**" if bold else label
        st.markdown(left_txt)
        right_txt = f"**{amount}**" if bold else amount
        st.markdown(right_txt)
    if sub:
        st.caption(sub)


def _oracle_paas_storage_steps(max_sto: int) -> List[int]:
    """Valid Oracle Autonomous Serverless storage steps: 20..1024 GiB, then 1 TB steps."""
    steps = [20, 32, 64, 128, 256, 512, 768, 1024]
    tb = 2048
    cap = min(max_sto, 65536)
    while tb <= cap:
        steps.append(tb)
        tb += 1024
    return steps


def _nearest(val: int, choices: List[int]) -> int:
    return min(choices, key=lambda c: abs(c - val))


def render_compute_storage_configurator(
    *,
    target_id: str,
    target_meta: Dict[str, str],
    catalog: List[Dict[str, Any]],
    recommended_rec: Dict[str, Any],
    region: str,
    model: str,
    ha_enabled: bool,
    key_prefix: str,
    cpu_arch: str,
    series_gen: str,
    sql_license_mode: str = "Pay-as-you-go",
    use_ahb: bool = False,
    use_byol: bool = False,
    left_col: Any = None,
    right_col: Any = None,
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], bool]:
    """Renders the 2-column Compute + storage configurator and live CAD cost card.

    Returns `(configured_rec, configured_cost, is_customized)`.
    """
    ss = st.session_state
    rec_sku = recommended_rec["recommended_sku"]
    rec_tier = rec_sku["tier"]
    rec_vcores = int(rec_sku["vcpus"])
    rec_ram = float((recommended_rec.get("reasoning", {}).get("compute_sizing") or {}).get("sku_ram_gib", rec_sku["memory_gib"]))
    rec_sto = int(recommended_rec["target_storage_gib"])
    rec_iops = int(recommended_rec.get("effective_iops") or 0)

    # Filter catalog to the active CPU arch / series & tier so slider ticks match Azure Portal
    eff_arch = cpu_arch if cpu_arch != "Auto" else rec_sku.get("cpu_arch", "Auto")
    eff_gen = series_gen if series_gen != "Auto" else rec_sku.get("series_gen", "Auto")
    pool, _ = filter_catalog_by_cpu_pref(catalog, cpu_arch=eff_arch, series_gen=eff_gen)
    tier_pool = [s for s in pool if s["tier"] == rec_tier] or pool or [rec_sku]

    # Build vCore -> SKU map (preferring the recommended SKU's family if multiple match same vCore)
    rec_family = rec_sku.get("family", "")
    sku_by_vcore: Dict[int, Dict[str, Any]] = {}
    for s in sorted(tier_pool, key=lambda x: (0 if x.get("family") == rec_family else 1, x["vcpus"], x["memory_gib"])):
        vc = int(s["vcpus"])
        if vc not in sku_by_vcore:
            sku_by_vcore[vc] = s
    if rec_vcores not in sku_by_vcore:
        sku_by_vcore[rec_vcores] = rec_sku
    vcore_ticks = sorted(sku_by_vcore.keys())

    # Session keys scoped to target + tier + series so switching context resets cleanly
    sig = f"{key_prefix}_{target_id}_{rec_tier}_{eff_arch}_{eff_gen}"
    vc_key = f"cfg_vc_{sig}"
    mem_key = f"cfg_mem_{sig}"
    sto_key = f"cfg_sto_{sig}"
    iops_key = f"cfg_iops_{sig}"
    bkp_key = f"cfg_bkp_{key_prefix}_{target_id}"

    # Initialize defaults from recommended_rec
    if vc_key not in ss or ss[vc_key] not in vcore_ticks:
        ss[vc_key] = _nearest(rec_vcores, vcore_ticks)

    if left_col is None or right_col is None:
        left_col, right_col = st.columns([1.85, 1.15], gap="large", vertical_alignment="top")

    with left_col, st.container(border=True, key="cfg_compute_storage_card"):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.markdown("##### :blue[:material/tune:] Compute + storage")
            reset_slot = st.empty()

        # 1. vCores / ECPUs selector
        unit = target_meta["vcpu_unit"]
        if len(vcore_ticks) > 1:
            sel_vcores = int(
                st.select_slider(
                    unit,
                    options=vcore_ticks,
                    key=vc_key,
                    help=f"Recommended: {rec_vcores} {unit}. Adjust to explore larger or smaller compute SKUs.",
                )
            )
        else:
            sel_vcores = vcore_ticks[0]
            st.markdown(f"**{unit}:** `{sel_vcores}`")

        sel_sku = sku_by_vcore[sel_vcores]
        sel_meta = sel_sku.get("meta") or {}
        is_flex_mem = bool(target_id == TARGET_SQL_MI and sel_meta.get("flexible_memory"))

        # 2. Memory in GB
        base_ram = float(sel_sku["memory_gib"])
        if is_flex_mem:
            min_mem = int(round(sel_vcores * 7.0))
            max_mem = int(round(sel_meta.get("ram_max_gib") or (sel_vcores * 12.0)))
            default_mem = max(min_mem, min(max_mem, int(round(rec_ram if sel_vcores == rec_vcores else base_ram))))
            if mem_key not in ss or not (min_mem <= int(ss[mem_key]) <= max_mem):
                ss[mem_key] = default_mem
            sel_ram = float(
                st.slider(
                    "Memory in GB",
                    min_value=min_mem,
                    max_value=max_mem,
                    step=1,
                    key=mem_key,
                    help="SQL MI Premium-series supports flexible memory from 7 to 12 GB per vCore.",
                )
            )
            extra_mem_gib = max(0.0, sel_ram - (sel_vcores * 7.0))
        else:
            sel_ram = base_ram
            extra_mem_gib = 0.0
            ratio = (sel_ram / sel_vcores) if sel_vcores else 0.0
            st.caption(
                f":material/memory: **Memory:** `{sel_ram:g} GiB` ({ratio:.1f} GiB/{unit.rstrip('s')}) — "
                "memory scales automatically with compute on this hardware generation."
            )

        # 3. Storage in GB
        max_sto = int(sel_sku.get("max_storage_gib") or 32768)
        if target_id == TARGET_ORACLE_PAAS:
            sto_steps = _oracle_paas_storage_steps(max_sto)
            if rec_sto not in sto_steps and 20 <= rec_sto <= max_sto:
                sto_steps = sorted(set(sto_steps + [rec_sto]))
            if sto_key not in ss or ss[sto_key] not in sto_steps:
                ss[sto_key] = _nearest(rec_sto, sto_steps)
            sel_sto = int(
                st.select_slider(
                    "Storage in GB",
                    options=sto_steps,
                    key=sto_key,
                    help="Oracle Autonomous Serverless uses 1 GiB steps below 1 TB and 1 TB steps at 1 TB+.",
                )
            )
        else:
            min_sto = 32
            sto_step = 32 if target_id == TARGET_SQL_MI else 32
            slider_max = max(min_sto + sto_step, min(max_sto, max(32768, rec_sto + 4096)))
            default_sto = max(min_sto, min(slider_max, ((rec_sto + sto_step - 1) // sto_step) * sto_step))
            if sto_key not in ss or not (min_sto <= int(ss[sto_key]) <= slider_max):
                ss[sto_key] = default_sto
            sel_sto = int(
                st.slider(
                    "Storage in GB",
                    min_value=min_sto,
                    max_value=slider_max,
                    step=sto_step,
                    key=sto_key,
                    help=f"Recommended: {rec_sto:,} GiB (max for {sel_sku['sku']}: {max_sto:,} GiB).",
                )
            )

        # 4. IOPS slider (only for targets/tiers that expose configurable IOPS in Azure Portal)
        has_iops_slider = bool(sel_meta.get("has_iops_slider")) or (
            target_id == TARGET_POSTGRESQL and sel_sku["tier"] != "Burstable"
        ) or (target_id == TARGET_ORACLE_VM)

        if target_id == TARGET_SQL_MI and sel_sku["tier"] == "General Purpose":
            included_iops = max(300, 3 * sel_sto)
            max_iops = min(80000, sel_vcores * 1600)
            min_iops = min(included_iops, max_iops)
            if min_iops < max_iops:
                default_iops = max(min_iops, min(max_iops, rec_iops if sel_vcores == rec_vcores and sel_sto == rec_sto else included_iops))
                if iops_key not in ss or not (min_iops <= int(ss[iops_key]) <= max_iops):
                    ss[iops_key] = default_iops
                sel_iops = int(
                    st.slider(
                        "IOPS",
                        min_value=min_iops,
                        max_value=max_iops,
                        step=100 if (max_iops - min_iops) >= 100 else 1,
                        key=iops_key,
                        help=f"Next-gen General Purpose includes {included_iops:,} free IOPS (3/GB). Max for {sel_vcores} vCores: {max_iops:,}.",
                    )
                )
            else:
                sel_iops = max_iops
                st.caption(f":material/speed: **IOPS:** `{sel_iops:,}` (max for {sel_vcores} vCores)")
            extra_iops = max(0, sel_iops - included_iops)
        elif has_iops_slider:
            included_iops = 3000
            max_iops = int(sel_sku.get("max_iops") or 80000)
            min_iops = min(3000, max_iops)
            if min_iops < max_iops:
                default_iops = max(min_iops, min(max_iops, rec_iops if sel_vcores == rec_vcores else 3000))
                if iops_key not in ss or not (min_iops <= int(ss[iops_key]) <= max_iops):
                    ss[iops_key] = default_iops
                sel_iops = int(
                    st.slider(
                        "IOPS",
                        min_value=min_iops,
                        max_value=max_iops,
                        step=500 if (max_iops - min_iops) >= 500 else 100,
                        key=iops_key,
                        help=f"Premium SSD v2 includes 3,000 free IOPS. Max for {sel_sku['sku']}: {max_iops:,}.",
                    )
                )
            else:
                sel_iops = max_iops
                st.caption(f":material/speed: **IOPS:** `{sel_iops:,}`")
            extra_iops = max(0, sel_iops - included_iops)
        else:
            sel_iops = int(sel_sku.get("max_iops") or rec_iops)
            extra_iops = 0
            st.caption(
                f":material/speed: **IOPS:** `{sel_iops:,}` included automatically with `{sel_sku['tier']}` "
                "(no separate IOPS slider)."
            )

        # 5. Backup storage redundancy info (for SQL MI / SQL DB — matches Azure Portal screenshot)
        if target_id in (TARGET_SQL_MI, TARGET_SQL_DB):
            ss.setdefault(bkp_key, "Geo-redundant backup storage")
            bkp_red = st.radio(
                "Backup storage redundancy (informational)",
                options=["Geo-redundant backup storage", "Locally-redundant backup storage"],
                key=bkp_key,
                horizontal=True,
                help="PITR backup storage up to 100% of provisioned data storage is included free on Azure SQL.",
            )
            if bkp_red.startswith("Geo-redundant"):
                st.caption(
                    f":material/info: PITR backup up to `{sel_sto:,} GiB` is included free. "
                    "Geo-redundant backups replicate to the paired Azure region (Canada East ↔ Canada Central)."
                )

    # Build configured recommendation dict (deep copy of recommended_rec with user overrides applied)
    is_customized = (
        sel_vcores != rec_vcores
        or sel_sto != rec_sto
        or abs(sel_ram - rec_ram) >= 0.5
        or (has_iops_slider and sel_iops != rec_iops)
    )
    if is_customized:
        configured_rec = copy.deepcopy(recommended_rec)
        configured_rec["recommended_sku"] = dict(sel_sku)
        configured_rec["target_storage_gib"] = sel_sto
        configured_rec["effective_iops"] = sel_iops
        configured_rec["extra_iops_to_buy"] = extra_iops
        configured_rec["extra_memory_gib"] = extra_mem_gib
        cs = configured_rec.setdefault("reasoning", {}).setdefault("compute_sizing", {})
        cs["sku_vcpus"] = sel_vcores
        cs["sku_ram_gib"] = sel_ram
        cs["extra_memory_gib"] = extra_mem_gib
        ss_why = configured_rec.setdefault("reasoning", {}).setdefault("storage_sizing", {})
        ss_why["target_storage_gib"] = sel_sto
        ss_why["effective_iops"] = sel_iops
    else:
        configured_rec = recommended_rec

    with reset_slot:
        if is_customized:
            with st.container(horizontal=True, vertical_alignment="center"):
                st.badge("Customized", color="orange")
                if st.button("Reset", icon=":material/restart_alt:", key=f"rst_{sig}", width="content"):
                    for k_ in (vc_key, mem_key, sto_key, iops_key):
                        ss.pop(k_, None)
                    st.rerun()
        else:
            st.badge("Recommended", color="green")

    # Calculate live CAD cost for the configured resource
    cfg_cost = cost_for(
        configured_rec,
        region,
        model,
        warn=True,
        target=target_id,
        ahb=use_ahb,
        oracle_byol=use_byol,
        sql_license_mode=sql_license_mode,
    )

    # ---------------- RIGHT COLUMN: ESTIMATED COSTS PER MONTH (CAD) ----------------
    with right_col, st.container(border=True, key="cost_summary_card"):
        st.markdown("##### :blue[:material/payments:] Estimated costs per month")
        model_label = MODELS_REV.get(model, "Pay-as-you-go")
        with st.container(horizontal=True, vertical_alignment="center"):
            st.badge(region, icon=":material/public:", color="blue")
            st.badge(model_label, color="gray")
            st.badge("CAD", color="green")

        if not cfg_cost:
            st.warning("Live pricing unavailable for this configuration.")
            return configured_rec, None, is_customized

        det = cfg_cost.get("details") or {}
        st.space("small")

        # Compute section
        comp_display = float(cfg_cost.get("compute_only", cfg_cost["compute"]))
        _cost_row("Compute", _cad2(comp_display), bold=True)
        unit_rate = det.get("compute_unit_rate")
        if unit_rate:
            unit_lbl = "vCore" if "vCore" in unit else ("ECPU" if "ECPU" in unit else "VM")
            _cost_row(
                f"Cost per {unit_lbl} (CAD)",
                _cad2(float(unit_rate)),
                sub=f"{sel_sku['tier']} · {sel_sku.get('series_gen') or sel_sku.get('family', '')}",
            )
        _cost_row(f"{unit} selected", f"{sel_vcores:,}", sub="Provisioned")
        if float(det.get("zr_compute") or 0) > 0:
            _cost_row("Zone-redundant HA uplift", _cad2(float(det["zr_compute"])))
        if float(det.get("extra_mem_cost") or 0) > 0:
            _cost_row("Flexible memory uplift", _cad2(float(det["extra_mem_cost"])), sub=f"+{extra_mem_gib:g} GiB above 7 GiB/vCore")

        # SQL Server License section (for SQL DB & SQL MI)
        if target_id in (TARGET_SQL_MI, TARGET_SQL_DB):
            st.space("small")
            lic_amt = float(cfg_cost.get("license", 0.0))
            _cost_row("SQL Server license", _cad2(lic_amt), sub=sql_license_mode, bold=True)

        st.space("small")

        # Storage section
        _cost_row("Storage", _cad2(float(cfg_cost["storage"])), bold=True)
        sto_rate = det.get("storage_unit_rate")
        if sto_rate:
            _cost_row("Cost per GB (CAD)", _cad2(float(sto_rate)))
        _cost_row("Max storage selected (GiB)", f"{sel_sto:,}")

        # IOPS section
        if has_iops_slider or float(cfg_cost.get("iops") or 0) > 0:
            st.space("small")
            _cost_row("IOPS", _cad2(float(cfg_cost.get("iops") or 0.0)), bold=True)
            iops_rate = det.get("iops_unit_rate")
            if iops_rate:
                _cost_row("Cost per IOPS (CAD)", _cad2(float(iops_rate)))
            _cost_row("IOPS selected", f"{sel_iops:,}", sub=f"Extra paid IOPS: {extra_iops:,}")

        # Discounts & included credits section (matches Azure Portal Discount block)
        free_sto_cr = float(det.get("free_storage_credit") or 0.0)
        free_iops_cr = float(det.get("free_iops_credit") or 0.0)
        ahb_sav = float(det.get("ahb_savings") or 0.0)
        res_sav = float(det.get("reserved_savings") or 0.0)
        total_disc = free_sto_cr + free_iops_cr + ahb_sav + res_sav
        if total_disc > 0 or target_id in (TARGET_SQL_MI, TARGET_SQL_DB):
            st.space("small")
            _cost_row("Discounts & included", f":green[{_cad2(total_disc)}]", bold=True)
            if free_sto_cr > 0:
                _cost_row(f"{int(det.get('free_storage_gb', 32))} GB storage included", _cad2(free_sto_cr))
            if free_iops_cr > 0:
                _cost_row(f"{int(det.get('free_iops', 0)):,} IOPS included", _cad2(free_iops_cr))
            if target_id in (TARGET_SQL_MI, TARGET_SQL_DB):
                _cost_row("Azure Hybrid Benefit", _cad2(ahb_sav))
            elif target_id == TARGET_ORACLE_PAAS and ahb_sav > 0:
                _cost_row("Oracle BYOL savings", _cad2(ahb_sav))
            if res_sav > 0:
                _cost_row(f"{model_label} savings", _cad2(res_sav))

        st.space("small")
        with st.container(border=True, key="cost_total_box"):
            _cost_row("Estimated total", f":blue[{_cad2(float(cfg_cost['monthly']))} / mo]", bold=True)
            st.caption(f"Estimated annual: **{_cad2(float(cfg_cost['annual']))}** / year")
        st.caption(
            "Live CAD estimate from Azure Retail Prices & Oracle Pricelist APIs. "
            "Backup storage, egress, and taxes are excluded."
        )

    return configured_rec, cfg_cost, is_customized
