"""
Multi-target Azure sizing recommender.

Dispatches sizing to:
- Azure Database for PostgreSQL Flexible Server (delegates to core.azure_recommender)
- Azure SQL Managed Instance (General Purpose / Business Critical; Gen5 / Premium / Memory-Optimized)
- Oracle Database@Azure (Autonomous Database Serverless ECPUs / Exadata shapes)
- Oracle on Azure VMs (IaaS, preferring constrained-core VMs to minimize Oracle processor licenses)

Every recommender returns the same recommendation dictionary shape so the UI cards,
cost breakdown, per-server table, and Excel/Markdown exports work uniformly across targets.
"""

import math
from typing import Any, Dict, List, Optional

from core.azure_catalog import (
    TARGET_ORACLE_PAAS,
    TARGET_ORACLE_VM,
    TARGET_POSTGRESQL,
    TARGET_SQL_DB,
    TARGET_SQL_MI,
    available_cpu_options,
    enrich_catalog_cpu_meta,
    filter_catalog_by_cpu_pref,
)
from core.azure_recommender import (
    CPU_CORE_RATIO,
    MEMORY_HEADROOM_FACTOR,
    SIZING_OPTIONS,
    STORAGE_MVCC_OVERHEAD_FACTOR,
    TARGET_CPU_UTILIZATION,
    WORKING_SET_RAM_FACTOR,
    free_storage_iops,
    recommend_azure_postgresql,
)

TARGETS: Dict[str, Dict[str, str]] = {
    TARGET_POSTGRESQL: {
        "label": "Azure PostgreSQL",
        "full_name": "Azure Database for PostgreSQL Flexible Server",
        "vcpu_unit": "vCores",
        "icon": ":material/database:",
    },
    TARGET_SQL_DB: {
        "label": "Azure SQL Database",
        "full_name": "Azure SQL Database (PaaS)",
        "vcpu_unit": "vCores",
        "icon": ":material/table_chart:",
    },
    TARGET_SQL_MI: {
        "label": "Azure SQL MI",
        "full_name": "Azure SQL Managed Instance",
        "vcpu_unit": "vCores",
        "icon": ":material/storage:",
    },
    TARGET_ORACLE_PAAS: {
        "label": "Oracle Database@Azure",
        "full_name": "Oracle Database@Azure (Autonomous / Exadata)",
        "vcpu_unit": "ECPUs",
        "icon": ":material/cloud_sync:",
    },
    TARGET_ORACLE_VM: {
        "label": "Oracle on Azure VMs",
        "full_name": "Oracle Database on Azure Virtual Machines",
        "vcpu_unit": "Active vCPUs",
        "icon": ":material/dns:",
    },
}


def _compute_targets(
    vcpus: float,
    ram_gb: float,
    disk_gb: float,
    min_vcpus: int,
    min_ram: float,
    peak_cpu_pct: Optional[float],
    working_set_gb: Optional[float],
    growth_gb_per_month: Optional[float],
    target_cpu_utilization: float,
    storage_step_gib: int = 1,
    min_storage_gib: int = 32,
) -> Dict[str, Any]:
    if peak_cpu_pct and peak_cpu_pct > 0 and vcpus > 0:
        target_vcpus = max(min_vcpus, int(math.ceil(vcpus * (peak_cpu_pct / 100.0) / target_cpu_utilization)))
        cpu_basis = f"peak CPU {peak_cpu_pct:.0f}% at {target_cpu_utilization:.0%} target utilization"
    else:
        target_vcpus = max(min_vcpus, int(math.ceil(vcpus * CPU_CORE_RATIO))) if vcpus > 0 else min_vcpus
        cpu_basis = f"allocated source cores ({CPU_CORE_RATIO:.0f}:1)"

    if working_set_gb and working_set_gb > 0:
        target_ram_gib = round(max(min_ram, working_set_gb * WORKING_SET_RAM_FACTOR), 1)
        ram_basis = f"hot working set {working_set_gb:.1f} GB x {WORKING_SET_RAM_FACTOR}"
        headroom_label = f"{WORKING_SET_RAM_FACTOR}x hot working set"
    else:
        target_ram_gib = round(max(min_ram, ram_gb * MEMORY_HEADROOM_FACTOR), 1) if ram_gb > 0 else min_ram
        ram_basis = f"source RAM x {MEMORY_HEADROOM_FACTOR}"
        headroom_label = f"{MEMORY_HEADROOM_FACTOR}x source RAM"

    growth_12m = (growth_gb_per_month or 0.0) * 12
    sized_disk = disk_gb + growth_12m
    raw_storage = max(min_storage_gib, int(math.ceil(sized_disk * STORAGE_MVCC_OVERHEAD_FACTOR))) if sized_disk > 0 else min_storage_gib
    if storage_step_gib > 1:
        target_storage_gib = int(math.ceil(raw_storage / storage_step_gib) * storage_step_gib)
    else:
        target_storage_gib = raw_storage

    return {
        "target_vcpus": target_vcpus,
        "cpu_basis": cpu_basis,
        "target_ram_gib": target_ram_gib,
        "ram_basis": ram_basis,
        "headroom_label": headroom_label,
        "growth_12m": growth_12m,
        "target_storage_gib": target_storage_gib,
    }


def _catalog_bounds(skus: List[Dict[str, Any]], default_vcpus: int = 1, default_ram: float = 2.0):
    """Derives minimum vCPUs and RAM directly from the fetched regional catalog."""
    if not skus:
        return default_vcpus, default_ram
    min_vc = min((int(s["vcpus"]) for s in skus if s.get("vcpus")), default=default_vcpus)
    min_rm = min((float(s["memory_gib"]) for s in skus if s.get("memory_gib")), default=default_ram)
    return min_vc, min_rm


def _sql_mi_max_memory(sku: Dict[str, Any]) -> float:
    """Maximum configurable RAM (GiB) for a SQL MI SKU (PremiumSeries supports 7-12 GB/vCore)."""
    meta = sku.get("meta") or {}
    if meta.get("flexible_memory") or meta.get("hardware_family") == "PremiumSeries":
        return float(meta.get("ram_max_gib") or meta.get("max_memory_gib") or round(sku["vcpus"] * 12.0, 1))
    return float(sku["memory_gib"])


def _recommend_sql_mi(
    vcpus: float,
    ram_gb: float,
    disk_gb: float,
    catalog: List[Dict[str, Any]],
    is_production: bool = True,
    ha_override: Optional[bool] = None,
    peak_cpu_pct: Optional[float] = None,
    working_set_gb: Optional[float] = None,
    growth_gb_per_month: Optional[float] = None,
    peak_iops: Optional[float] = None,
    target_cpu_utilization: float = TARGET_CPU_UTILIZATION,
    sql_mi_tier: str = "General Purpose",
    ahb: bool = False,
    sql_license_mode: Optional[str] = None,
    **_,
) -> Dict[str, Any]:
    """Sizes Azure SQL Managed Instance from the live/fallback SQL MI catalog."""
    min_vc, min_rm = _catalog_bounds(catalog)
    t = _compute_targets(
        vcpus, ram_gb, disk_gb,
        min_vcpus=min_vc, min_ram=min_rm,
        peak_cpu_pct=peak_cpu_pct, working_set_gb=working_set_gb,
        growth_gb_per_month=growth_gb_per_month,
        target_cpu_utilization=target_cpu_utilization,
        storage_step_gib=32, min_storage_gib=32,
    )
    iops_need = int(math.ceil(peak_iops * 1.3)) if peak_iops and peak_iops > 0 else None

    if sql_mi_tier in ("General Purpose", "Business Critical"):
        preferred_tier = sql_mi_tier
    elif sql_mi_tier == "Auto" and iops_need and iops_need > 20000:
        preferred_tier = "Business Critical"
    else:
        preferred_tier = "General Purpose"

    tier_skus = [s for s in catalog if s["tier"] == preferred_tier] or list(catalog)
    # Pick the candidate with the fewest vCPUs that meets vCPUs, RAM (including PremiumSeries flexible memory), and IOPS
    candidates = [
        s for s in tier_skus
        if s["vcpus"] >= t["target_vcpus"]
        and _sql_mi_max_memory(s) >= t["target_ram_gib"]
        and (not iops_need or (s.get("max_iops") or 10**9) >= iops_need)
    ]
    if not candidates:
        candidates = [
            s for s in tier_skus
            if s["vcpus"] >= t["target_vcpus"] and _sql_mi_max_memory(s) >= t["target_ram_gib"]
        ]
    if candidates:
        candidates.sort(key=lambda s: (s["vcpus"], s["memory_gib"]))
        recommended_sku = candidates[0]
    else:
        tier_skus.sort(key=lambda s: (s["vcpus"], s["memory_gib"]))
        recommended_sku = tier_skus[-1]

    sku_meta = recommended_sku.get("meta") or {}
    is_flex_mem = bool(sku_meta.get("flexible_memory")) or sku_meta.get("hardware_family") == "PremiumSeries"
    max_mem = _sql_mi_max_memory(recommended_sku)
    base_flex_mem = recommended_sku["vcpus"] * 7.0
    if is_flex_mem and t["target_ram_gib"] > base_flex_mem:
        allocated_ram_gib = round(min(max_mem, t["target_ram_gib"]), 1)
        extra_memory_gib = max(0.0, round(allocated_ram_gib - base_flex_mem, 1))
    else:
        allocated_ram_gib = float(recommended_sku["memory_gib"])
        extra_memory_gib = 0.0

    fits = recommended_sku["vcpus"] >= t["target_vcpus"] and max_mem >= t["target_ram_gib"]
    capacity_warning = None if fits else (
        f"Needs {t['target_vcpus']} vCores and {t['target_ram_gib']:.0f} GiB RAM, exceeding the largest "
        f"{preferred_tier} SKU ({recommended_sku['sku']}: {recommended_sku['vcpus']} vCores, {max_mem:.0f} GiB)."
    )

    requested_ha = ha_override if ha_override is not None else is_production
    zone_redundant_supported = recommended_sku.get("zone_redundant", True)
    zr_downgraded = bool(requested_ha and not zone_redundant_supported)
    ha_enabled = False if zr_downgraded else requested_ha

    sku_max_iops = int(recommended_sku.get("max_iops") or (
        recommended_sku["vcpus"] * 4000 if recommended_sku["tier"] == "Business Critical"
        else min(80000, recommended_sku["vcpus"] * 1600)
    ))
    if recommended_sku["tier"] == "General Purpose":
        has_iops_slider = True
        arm_min_iops = max(300, int(sku_meta.get("min_iops") or 300))
        included_iops = min(sku_max_iops, max(arm_min_iops, 3 * t["target_storage_gib"]))
        if iops_need and iops_need > included_iops:
            effective_iops = min(sku_max_iops, iops_need)
            extra_iops = max(0, effective_iops - included_iops)
        else:
            effective_iops = included_iops
            extra_iops = 0
        iops_note = (
            f"Next-gen GP includes {included_iops:,} free IOPS (3/GB, min 300) up to {sku_max_iops:,} max "
            f"(1,600 IOPS/vCore)."
            + (f" Provisioned +{extra_iops:,} extra paid IOPS for peak + 30%." if extra_iops else "")
        )
    else:
        has_iops_slider = False
        included_iops = sku_max_iops
        effective_iops = sku_max_iops
        extra_iops = 0
        iops_note = f"Local NVMe SSD (4,000 IOPS/vCore included; up to {sku_max_iops:,} IOPS; no IOPS slider)."

    if ha_enabled:
        ha_mode = "Zone-Redundant HA"
        ha_just = "Zone-redundant HA spreads replicas across availability zones."
    elif zr_downgraded:
        ha_mode = "Locally Redundant (Built-in HA)"
        ha_just = "Zone redundancy is not supported in this region. SQL MI includes built-in local HA."
    else:
        ha_mode = "Locally Redundant (Built-in HA)"
        ha_just = "SQL MI includes built-in local HA; zone redundancy is off."

    effective_license_mode = sql_license_mode or ("Azure Hybrid Benefit" if ahb else "Pay-as-you-go")
    if effective_license_mode == "Hybrid failover rights":
        lic_note = "Hybrid failover rights enabled (SQL Server license excluded)."
    elif effective_license_mode == "Azure Hybrid Benefit" or ahb:
        lic_note = "Azure Hybrid Benefit enabled (SQL Server license excluded)."
    else:
        lic_note = "Pay-as-you-go license-included pricing."

    if extra_memory_gib > 0:
        compute_just = (
            f"Sized to {recommended_sku['sku']} ({recommended_sku['vcpus']} vCores, {allocated_ram_gib:.1f} GiB RAM = "
            f"{base_flex_mem:.0f} GiB included + {extra_memory_gib:.1f} GiB flexible memory) "
            f"from {t['cpu_basis']} and {t['ram_basis']}."
        )
    else:
        compute_just = (
            f"Sized to {recommended_sku['sku']} ({recommended_sku['vcpus']} vCores, {allocated_ram_gib:.0f} GiB RAM) "
            f"from {t['cpu_basis']} and {t['ram_basis']}."
        )

    return {
        "target": TARGET_SQL_MI,
        "recommended_sku": recommended_sku,
        "source_vcpus": vcpus,
        "source_ram_gb": ram_gb,
        "source_disk_gb": disk_gb,
        "target_vcpus": t["target_vcpus"],
        "target_ram_gib": t["target_ram_gib"],
        "target_storage_gib": t["target_storage_gib"],
        "ha_enabled": ha_enabled,
        "preferred_tier": preferred_tier,
        "capacity_warning": capacity_warning,
        "extra_iops_to_buy": extra_iops,
        "extra_memory_gib": extra_memory_gib,
        "has_iops_slider": has_iops_slider,
        "iops_needed": iops_need,
        "connections": None,
        "effective_iops": effective_iops,
        "inputs": {
            "peak_cpu_pct": peak_cpu_pct or None,
            "working_set_gb": working_set_gb or None,
            "growth_gb_per_month": growth_gb_per_month or None,
            "peak_iops": peak_iops or None,
            "is_production": is_production,
            "target_cpu_utilization": target_cpu_utilization,
            "sql_mi_tier": sql_mi_tier,
            "ahb": ahb,
            "sql_license_mode": effective_license_mode,
        },
        "reasoning": {
            "tier_selection": {
                "tier": recommended_sku["tier"],
                "family": recommended_sku["family"],
                "justification": f"Selected {recommended_sku['tier']} ({recommended_sku['family']}). {lic_note}",
            },
            "compute_sizing": {
                "source_vcpus": vcpus,
                "target_vcpus": t["target_vcpus"],
                "sku_vcpus": recommended_sku["vcpus"],
                "source_ram_gb": ram_gb,
                "target_ram_gib": t["target_ram_gib"],
                "sku_ram_gib": allocated_ram_gib,
                "extra_memory_gib": extra_memory_gib,
                "headroom_label": t["headroom_label"],
                "justification": compute_just,
            },
            "storage_sizing": {
                "source_disk_gb": disk_gb,
                "target_storage_gib": t["target_storage_gib"],
                "overhead_factor": "30%",
                "baseline_iops": effective_iops,
                "free_iops": included_iops,
                "vm_iops_cap": sku_max_iops,
                "effective_iops": effective_iops,
                "iops_justification": iops_note,
                "justification": f"Sized to {t['target_storage_gib']:,} GiB in 32 GiB increments (+30% headroom for tempdb/growth).",
            },
            "high_availability": {
                "enabled": ha_enabled,
                "mode": ha_mode,
                "justification": ha_just,
            },
        },
    }


def _recommend_sql_db(
    vcpus: float,
    ram_gb: float,
    disk_gb: float,
    catalog: List[Dict[str, Any]],
    is_production: bool = True,
    ha_override: Optional[bool] = None,
    peak_cpu_pct: Optional[float] = None,
    working_set_gb: Optional[float] = None,
    growth_gb_per_month: Optional[float] = None,
    peak_iops: Optional[float] = None,
    target_cpu_utilization: float = TARGET_CPU_UTILIZATION,
    sql_db_tier: str = "General Purpose",
    ahb: bool = False,
    sql_license_mode: Optional[str] = None,
    **_,
) -> Dict[str, Any]:
    """Sizes Azure SQL Database (PaaS vCore: General Purpose, Hyperscale, or Business Critical)."""
    min_vc, min_rm = _catalog_bounds(catalog)
    t = _compute_targets(
        vcpus, ram_gb, disk_gb,
        min_vcpus=min_vc, min_ram=min_rm,
        peak_cpu_pct=peak_cpu_pct, working_set_gb=working_set_gb,
        growth_gb_per_month=growth_gb_per_month,
        target_cpu_utilization=target_cpu_utilization,
        storage_step_gib=1, min_storage_gib=32,
    )
    iops_need = int(math.ceil(peak_iops * 1.3)) if peak_iops and peak_iops > 0 else None

    if sql_db_tier in ("General Purpose", "Hyperscale", "Business Critical"):
        preferred_tier = sql_db_tier
    else:
        preferred_tier = "Hyperscale" if t["target_storage_gib"] > 4096 else "General Purpose"

    # GP & BC cap at 4 TB (4,096 GiB); promote to Hyperscale automatically if needed & available
    if preferred_tier != "Hyperscale" and t["target_storage_gib"] > 4096:
        if any(s["tier"] == "Hyperscale" for s in catalog):
            preferred_tier = "Hyperscale"

    pool = [s for s in catalog if s["tier"] == preferred_tier] or catalog

    def _fits(s: Dict[str, Any]) -> bool:
        if s["vcpus"] < t["target_vcpus"] or s["memory_gib"] < t["target_ram_gib"]:
            return False
        if iops_need and (s.get("max_iops") or 10**9) < iops_need:
            return False
        if (s.get("max_storage_gib") or 10**9) < t["target_storage_gib"]:
            return False
        return True

    candidates = sorted((s for s in pool if _fits(s)), key=lambda s: (s["vcpus"], s["memory_gib"]))
    if candidates:
        recommended_sku = candidates[0]
        capacity_warning = None
    else:
        any_fit = sorted((s for s in catalog if _fits(s)), key=lambda s: (s["vcpus"], s["memory_gib"]))
        if any_fit:
            recommended_sku = any_fit[0]
            capacity_warning = None
        else:
            recommended_sku = sorted(pool, key=lambda s: (s["vcpus"], s["memory_gib"]))[-1]
            capacity_warning = (
                f"Target ({t['target_vcpus']} vCores / {t['target_ram_gib']:.0f} GiB RAM / {t['target_storage_gib']:,} GiB) "
                f"exceeds largest {preferred_tier} SQL Database SKU ({recommended_sku['sku']}); consider Hyperscale or sharding."
            )

    ha_enabled = ha_override if ha_override is not None else is_production
    if ha_enabled:
        if recommended_sku["tier"] == "Hyperscale":
            ha_mode = "Zone-Redundant HA (1 HA Replica)"
        elif recommended_sku["tier"] == "Business Critical":
            ha_mode = "Zone-Redundant Always On"
        else:
            ha_mode = "Zone-Redundant HA (ZRS)"
    else:
        ha_mode = "Locally Redundant (Built-in HA)"

    effective_iops = int(recommended_sku.get("max_iops") or (recommended_sku["vcpus"] * 640))
    effective_license_mode = sql_license_mode or ("Azure Hybrid Benefit" if ahb else "Pay-as-you-go")
    lic_note = (
        f"License mode: {effective_license_mode} (SQL Server license cost excluded)."
        if ahb or effective_license_mode != "Pay-as-you-go"
        else "SQL Server license included (Pay-as-you-go)."
    )

    return {
        "target": TARGET_SQL_DB,
        "recommended_sku": recommended_sku,
        "source_vcpus": vcpus,
        "source_ram_gb": ram_gb,
        "source_disk_gb": disk_gb,
        "target_vcpus": t["target_vcpus"],
        "target_ram_gib": t["target_ram_gib"],
        "target_storage_gib": t["target_storage_gib"],
        "ha_enabled": ha_enabled,
        "preferred_tier": recommended_sku["tier"],
        "capacity_warning": capacity_warning,
        "extra_iops_to_buy": 0,
        "has_iops_slider": False,
        "iops_needed": iops_need,
        "connections": None,
        "effective_iops": effective_iops,
        "inputs": {
            "peak_cpu_pct": peak_cpu_pct or None,
            "working_set_gb": working_set_gb or None,
            "growth_gb_per_month": growth_gb_per_month or None,
            "peak_iops": peak_iops or None,
            "is_production": is_production,
            "target_cpu_utilization": target_cpu_utilization,
            "sql_db_tier": recommended_sku["tier"],
            "ahb": ahb,
            "sql_license_mode": effective_license_mode,
        },
        "reasoning": {
            "tier_selection": {
                "tier": recommended_sku["tier"],
                "family": recommended_sku["family"],
                "justification": f"Selected Azure SQL Database {recommended_sku['tier']} ({recommended_sku['family']}). {lic_note}",
            },
            "compute_sizing": {
                "source_vcpus": vcpus,
                "target_vcpus": t["target_vcpus"],
                "sku_vcpus": recommended_sku["vcpus"],
                "source_ram_gb": ram_gb,
                "target_ram_gib": t["target_ram_gib"],
                "sku_ram_gib": recommended_sku["memory_gib"],
                "headroom_label": t["headroom_label"],
                "justification": (
                    f"{recommended_sku['sku']} provides {recommended_sku['vcpus']} vCores and "
                    f"{recommended_sku['memory_gib']:.1f} GiB RAM for {t['headroom_label']} sizing."
                ),
            },
            "storage_sizing": {
                "source_disk_gb": disk_gb,
                "target_storage_gib": t["target_storage_gib"],
                "overhead_factor": "30%",
                "baseline_iops": effective_iops,
                "free_iops": effective_iops,
                "vm_iops_cap": effective_iops,
                "effective_iops": effective_iops,
                "iops_justification": f"Azure SQL Database {recommended_sku['tier']} automatically scales IOPS with vCores (up to {effective_iops:,} IOPS).",
                "justification": f"Sized to {t['target_storage_gib']:,} GiB (+30% headroom for growth and log/temp overhead).",
            },
            "high_availability": {
                "enabled": ha_enabled,
                "mode": ha_mode,
                "justification": f"{ha_mode} configured for {'production' if is_production else 'non-production'} workload.",
            },
        },
    }


def _recommend_oracle_paas(
    vcpus: float,
    ram_gb: float,
    disk_gb: float,
    catalog: List[Dict[str, Any]],
    is_production: bool = True,
    ha_override: Optional[bool] = None,
    peak_cpu_pct: Optional[float] = None,
    working_set_gb: Optional[float] = None,
    growth_gb_per_month: Optional[float] = None,
    peak_iops: Optional[float] = None,
    target_cpu_utilization: float = TARGET_CPU_UTILIZATION,
    oracle_byol: bool = False,
    **_,
) -> Dict[str, Any]:
    """Sizes Oracle Database@Azure (Autonomous Database Serverless ECPUs by default, Exadata for huge footprints)."""
    min_vc, min_rm = _catalog_bounds(catalog)
    t = _compute_targets(
        vcpus, ram_gb, disk_gb,
        min_vcpus=min_vc, min_ram=min_rm,
        peak_cpu_pct=peak_cpu_pct, working_set_gb=working_set_gb,
        growth_gb_per_month=growth_gb_per_month,
        target_cpu_utilization=target_cpu_utilization,
        storage_step_gib=1, min_storage_gib=20,  # ATP starts at 20 GiB (1 GiB steps < 1 TB; 1 TB steps >= 1 TB)
    )
    if t["target_storage_gib"] >= 1024:
        t["target_storage_gib"] = int(math.ceil(t["target_storage_gib"] / 1024) * 1024)
    # Autonomous Serverless: 1 ECPU ≈ 1 vCPU thread (~2 GiB RAM/ECPU); supports up to 512 ECPUs
    ecpu_for_ram = int(math.ceil(t["target_ram_gib"] / 2.0))
    target_ecpus = max(t["target_vcpus"], min(512, ecpu_for_ram))
    iops_need = int(math.ceil(peak_iops * 1.3)) if peak_iops and peak_iops > 0 else None

    adb_skus = sorted(
        (s for s in catalog if (s.get("meta") or {}).get("deployment") == "autonomous_serverless"),
        key=lambda s: s["vcpus"],
    )
    exadata_skus = sorted(
        (s for s in catalog if (s.get("meta") or {}).get("deployment") != "autonomous_serverless"),
        key=lambda s: (s["vcpus"], s["memory_gib"]),
    )

    recommended_sku = next(
        (s for s in adb_skus if s["vcpus"] >= target_ecpus and (not iops_need or (s.get("max_iops") or 10**9) >= iops_need)),
        None,
    )
    if recommended_sku is None and exadata_skus:
        recommended_sku = exadata_skus[0]
    if recommended_sku is None:
        recommended_sku = (adb_skus or catalog)[-1]

    fits = recommended_sku["vcpus"] >= t["target_vcpus"]
    capacity_warning = None if fits else (
        f"Workload requires ~{target_ecpus} ECPUs, exceeding the largest Autonomous Serverless step; consider Exadata Database Service."
    )
    ha_enabled = ha_override if ha_override is not None else is_production
    effective_iops = int(recommended_sku.get("max_iops") or 50000)
    ha_mode = "Autonomous Data Guard (Cross-AZ)" if ha_enabled else "Built-in Local HA"

    return {
        "target": TARGET_ORACLE_PAAS,
        "recommended_sku": recommended_sku,
        "source_vcpus": vcpus,
        "source_ram_gb": ram_gb,
        "source_disk_gb": disk_gb,
        "target_vcpus": target_ecpus,
        "target_ram_gib": t["target_ram_gib"],
        "target_storage_gib": t["target_storage_gib"],
        "ha_enabled": ha_enabled,
        "preferred_tier": recommended_sku["tier"],
        "capacity_warning": capacity_warning,
        "extra_iops_to_buy": 0,
        "has_iops_slider": False,
        "iops_needed": iops_need,
        "connections": None,
        "effective_iops": effective_iops,
        "inputs": {
            "peak_cpu_pct": peak_cpu_pct or None,
            "working_set_gb": working_set_gb or None,
            "growth_gb_per_month": growth_gb_per_month or None,
            "peak_iops": peak_iops or None,
            "is_production": is_production,
            "target_cpu_utilization": target_cpu_utilization,
            "oracle_byol": oracle_byol,
        },
        "reasoning": {
            "tier_selection": {
                "tier": recommended_sku["tier"],
                "family": recommended_sku["family"],
                "justification": (
                    f"{recommended_sku['tier']} on Oracle Database@Azure. "
                    + ("BYOL license model selected." if oracle_byol else "License-included pricing.")
                ),
            },
            "compute_sizing": {
                "source_vcpus": vcpus,
                "target_vcpus": target_ecpus,
                "sku_vcpus": recommended_sku["vcpus"],
                "source_ram_gb": ram_gb,
                "target_ram_gib": t["target_ram_gib"],
                "sku_ram_gib": recommended_sku["memory_gib"],
                "headroom_label": t["headroom_label"],
                "justification": f"Allocated {recommended_sku['vcpus']} ECPUs ({recommended_sku['memory_gib']:.0f} GiB RAM) from {t['cpu_basis']} and {t['ram_basis']}.",
            },
            "storage_sizing": {
                "source_disk_gb": disk_gb,
                "target_storage_gib": t["target_storage_gib"],
                "overhead_factor": "30%",
                "baseline_iops": effective_iops,
                "free_iops": effective_iops,
                "vm_iops_cap": effective_iops,
                "effective_iops": effective_iops,
                "iops_justification": f"IOPS scale automatically with ECPU on Exadata RDMA storage (up to ~{effective_iops:,} IOPS; no IOPS slider).",
                "justification": (
                    f"Sized to {t['target_storage_gib']:,} GiB (ATP 20 GiB–1 TB in 1 GiB increments, +30% FRA/redo headroom)."
                    if t["target_storage_gib"] < 1024
                    else f"Sized to {t['target_storage_gib']:,} GiB (1 TB increments above 1 TB, +30% FRA/redo headroom)."
                ),
            },
            "high_availability": {
                "enabled": ha_enabled,
                "mode": ha_mode,
                "justification": "Autonomous Data Guard adds a standby database (2x compute & storage)." if ha_enabled else "Single-region built-in Exadata storage redundancy.",
            },
        },
    }


def _recommend_oracle_vm(
    vcpus: float,
    ram_gb: float,
    disk_gb: float,
    catalog: List[Dict[str, Any]],
    is_production: bool = True,
    ha_override: Optional[bool] = None,
    peak_cpu_pct: Optional[float] = None,
    working_set_gb: Optional[float] = None,
    growth_gb_per_month: Optional[float] = None,
    peak_iops: Optional[float] = None,
    target_cpu_utilization: float = TARGET_CPU_UTILIZATION,
    **_,
) -> Dict[str, Any]:
    """
    Sizes Oracle Database on Azure VMs (IaaS).
    Minimizes active vCPUs first (preferring constrained-core VMs like E16-4ds_v5 / E32-8bds_v5)
    so Oracle processor licensing stays as low as possible while meeting RAM and IOPS targets.
    """
    min_vc, min_rm = _catalog_bounds(catalog)
    t = _compute_targets(
        vcpus, ram_gb, disk_gb,
        min_vcpus=min_vc, min_ram=min_rm,
        peak_cpu_pct=peak_cpu_pct, working_set_gb=working_set_gb,
        growth_gb_per_month=growth_gb_per_month,
        target_cpu_utilization=target_cpu_utilization,
        storage_step_gib=1, min_storage_gib=64,
    )
    iops_need = int(math.ceil(peak_iops * 1.3)) if peak_iops and peak_iops > 0 else None

    def _sort_key(s: Dict[str, Any]):
        # Minimize active vCPUs (Oracle license driver), then total VM size, then RAM
        total_vc = (s.get("meta") or {}).get("total_vcpus", s["vcpus"])
        return (s["vcpus"], total_vc, s["memory_gib"], s["sku"])

    candidates = [
        s for s in catalog
        if s["vcpus"] >= t["target_vcpus"]
        and s["memory_gib"] >= t["target_ram_gib"]
        and (not iops_need or (s.get("max_iops") or 10**9) >= iops_need)
    ]
    if not candidates:
        candidates = [s for s in catalog if s["vcpus"] >= t["target_vcpus"] and s["memory_gib"] >= t["target_ram_gib"]]
    if candidates:
        candidates.sort(key=_sort_key)
        recommended_sku = candidates[0]
    else:
        ordered = sorted(catalog, key=_sort_key)
        recommended_sku = ordered[-1]

    fits = recommended_sku["vcpus"] >= t["target_vcpus"] and recommended_sku["memory_gib"] >= t["target_ram_gib"]
    capacity_warning = None if fits else (
        f"Needs {t['target_vcpus']} vCPUs and {t['target_ram_gib']:.0f} GiB RAM, exceeding the largest catalog VM ({recommended_sku['sku']})."
    )
    free_iops = free_storage_iops(t["target_storage_gib"])
    extra_iops = max(0, min(iops_need, 80000, 500 * t["target_storage_gib"]) - free_iops) if iops_need and iops_need > free_iops else 0
    disk_iops = free_iops + extra_iops
    vm_cap = recommended_sku.get("max_iops")
    effective_iops = min(disk_iops, vm_cap) if vm_cap else disk_iops
    ha_enabled = ha_override if ha_override is not None else is_production
    ha_mode = "Oracle Data Guard (2 VMs)" if ha_enabled else "Single VM"
    constrained = bool((recommended_sku.get("meta") or {}).get("constrained_core"))
    oracle_procs = max(1, int(math.ceil(recommended_sku["vcpus"] / 2.0)))

    return {
        "target": TARGET_ORACLE_VM,
        "recommended_sku": recommended_sku,
        "source_vcpus": vcpus,
        "source_ram_gb": ram_gb,
        "source_disk_gb": disk_gb,
        "target_vcpus": t["target_vcpus"],
        "target_ram_gib": t["target_ram_gib"],
        "target_storage_gib": t["target_storage_gib"],
        "ha_enabled": ha_enabled,
        "preferred_tier": recommended_sku["tier"],
        "capacity_warning": capacity_warning,
        "extra_iops_to_buy": extra_iops,
        "has_iops_slider": True,
        "iops_needed": iops_need,
        "connections": None,
        "effective_iops": effective_iops,
        "inputs": {
            "peak_cpu_pct": peak_cpu_pct or None,
            "working_set_gb": working_set_gb or None,
            "growth_gb_per_month": growth_gb_per_month or None,
            "peak_iops": peak_iops or None,
            "is_production": is_production,
            "target_cpu_utilization": target_cpu_utilization,
        },
        "reasoning": {
            "tier_selection": {
                "tier": recommended_sku["tier"],
                "family": recommended_sku["family"],
                "justification": (
                    f"Selected {recommended_sku['sku']} ({recommended_sku['vcpus']} active vCPUs ≈ {oracle_procs} Oracle processor license(s) per VM). "
                    + ("Constrained-core SKU keeps RAM and IOPS high while reducing Oracle core licensing." if constrained else "Standard VM core ratio fits compute and RAM.")
                ),
            },
            "compute_sizing": {
                "source_vcpus": vcpus,
                "target_vcpus": t["target_vcpus"],
                "sku_vcpus": recommended_sku["vcpus"],
                "source_ram_gb": ram_gb,
                "target_ram_gib": t["target_ram_gib"],
                "sku_ram_gib": recommended_sku["memory_gib"],
                "headroom_label": t["headroom_label"],
                "justification": f"Provisioned {recommended_sku['sku']} ({recommended_sku['vcpus']} active vCPUs, {recommended_sku['memory_gib']:.0f} GiB RAM) from {t['cpu_basis']} and {t['ram_basis']}.",
            },
            "storage_sizing": {
                "source_disk_gb": disk_gb,
                "target_storage_gib": t["target_storage_gib"],
                "overhead_factor": "30%",
                "baseline_iops": disk_iops,
                "free_iops": free_iops,
                "vm_iops_cap": vm_cap,
                "effective_iops": effective_iops,
                "iops_justification": f"Premium SSD v2 provides {disk_iops:,} IOPS; VM cap is {vm_cap:,} IOPS." if vm_cap else f"Premium SSD v2 provides {disk_iops:,} IOPS.",
                "justification": f"Sized to {t['target_storage_gib']:,} GiB on Premium SSD v2 (+30% headroom for FRA/redo logs).",
            },
            "high_availability": {
                "enabled": ha_enabled,
                "mode": ha_mode,
                "justification": "Oracle Data Guard runs a standby VM in another availability zone (2x compute & storage)." if ha_enabled else "Single VM with no standby.",
            },
        },
    }


def _cores_summary(target: str, sku: Dict[str, Any]) -> str:
    vcpus = int(sku.get("vcpus") or 0)
    mem = float(sku.get("memory_gib") or 0)
    ratio = (mem / vcpus) if vcpus > 0 else 0.0
    meta = sku.get("meta") or {}
    if target == TARGET_ORACLE_VM and meta.get("constrained_core"):
        total = int(meta.get("total_vcpus") or vcpus)
        procs = max(1, int(math.ceil(vcpus / 2.0)))
        return f"{vcpus} active vCPUs (constrained from {total} · ~{procs} Oracle processor license(s)) · {mem:.0f} GiB RAM"
    if target == TARGET_ORACLE_VM:
        procs = max(1, int(math.ceil(vcpus / 2.0)))
        return f"{vcpus} vCPUs (~{procs} Oracle processor license(s)) · {mem:.0f} GiB RAM ({ratio:.1f} GiB/vCPU)"
    if target == TARGET_ORACLE_PAAS:
        return f"{vcpus} ECPUs · {mem:.0f} GiB RAM"
    return f"{vcpus} vCores · {mem:.0f} GiB RAM ({ratio:.1f} GiB/vCore)"


def recommend_cpu_profile(
    target: str,
    catalog: List[Dict[str, Any]],
    vcpus: float,
    ram_gb: float,
    disk_gb: float = 0.0,
    is_production: bool = True,
    peak_cpu_pct: Optional[float] = None,
    working_set_gb: Optional[float] = None,
    growth_gb_per_month: Optional[float] = None,
    peak_iops: Optional[float] = None,
    sql_mi_tier: str = "General Purpose",
    source_cpu_profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Recommends the best (cpu_arch, series_gen) from the regional `catalog` based on
    workload shape, IOPS, RAM:vCPU ratio, and optional source server hardware signals.
    """
    enriched = enrich_catalog_cpu_meta(catalog)
    archs, gens = available_cpu_options(enriched)
    pool = (
        [s for s in enriched if s.get("tier") != "Burstable"]
        if (target == TARGET_POSTGRESQL and is_production)
        else enriched
    ) or enriched
    min_vc, min_rm = _catalog_bounds(pool)
    t = _compute_targets(
        vcpus, ram_gb, disk_gb,
        min_vcpus=min_vc, min_ram=min_rm,
        peak_cpu_pct=peak_cpu_pct, working_set_gb=working_set_gb,
        growth_gb_per_month=growth_gb_per_month,
        target_cpu_utilization=TARGET_CPU_UTILIZATION,
    )
    ram_ratio = t["target_ram_gib"] / max(1, t["target_vcpus"])
    iops_need = int(math.ceil(peak_iops * 1.3)) if peak_iops and peak_iops > 0 else 0

    src = source_cpu_profile or {}
    platform = src.get("detected_platform", "Unknown")
    source_note = None
    if platform == "IBM Power / AIX":
        source_note = (
            "Source runs on IBM Power / AIX — POWER cores deliver higher single-thread throughput than x86 vCPUs; "
            "favor newer-generation Intel/AMD cores and validate latency under load."
        )
    elif int(src.get("physical_count") or 0) > 0:
        source_note = (
            "Source includes physical server(s) — confirm peak CPU % so dedicated physical cores are not over-provisioned 1:1 on cloud vCPUs."
        )

    def _has(arch: Optional[str] = None, gen: Optional[str] = None) -> bool:
        return any(
            (not arch or s["cpu_arch"] == arch) and (not gen or s["series_gen"] == gen)
            for s in enriched
        )

    rec_arch = archs[0] if archs else "Intel"
    rec_gen = gens[0] if gens else "v5"
    rationale = "Selected from available regional SKUs."

    if target == TARGET_POSTGRESQL:
        if not is_production and _has(gen="B-Series"):
            rec_arch = next((s["cpu_arch"] for s in enriched if s["series_gen"] == "B-Series"), "Intel")
            rec_gen = "B-Series"
            rationale = "Non-production workload: Burstable (B-Series, Premium SSD v1) minimizes dev/test compute cost."
        elif (iops_need > 6400 or platform == "IBM Power / AIX") and (_has("Intel", "v6") or _has("AMD", "v6")):
            if _has("Intel", "v6"):
                rec_arch, rec_gen = "Intel", "v6"
            else:
                rec_arch, rec_gen = "AMD", "v6"
            rationale = (
                f"{rec_arch} v6 offers higher per-vCore VM IOPS ceilings and newer single-thread performance "
                "for high-IOPS or POWER-migrated workloads (Premium SSD v2: 3,000 free IOPS, 125 MB/s free throughput)."
            )
        elif _has("AMD", "v5"):
            rec_arch, rec_gen = "AMD", "v5"
            rationale = (
                "AMD v5 (EPYC Milan) is the Azure Portal production baseline with Zone-Redundant HA "
                "and Premium SSD v2 (3,000 free IOPS, 125 MB/s free throughput)."
            )
        elif _has("Intel", "v5"):
            rec_arch, rec_gen = "Intel", "v5"
            rationale = (
                "Intel v5 (Ice Lake) is a GA production baseline with Zone-Redundant HA "
                "and Premium SSD v2 (3,000 free IOPS, 125 MB/s free throughput)."
            )
        elif gens:
            rec_gen = next((g for g in gens if g != "B-Series"), gens[0])
            rec_arch = next((s["cpu_arch"] for s in enriched if s["series_gen"] == rec_gen), rec_arch)
            rationale = f"Selected {rec_arch} {rec_gen} from the available regional PostgreSQL catalog."

    elif target == TARGET_SQL_DB:
        rec_arch = "Intel"
        if t["target_storage_gib"] > 4096 and _has("Intel", "Premium-series"):
            rec_gen = "Premium-series"
            rationale = "Storage exceeds 4 TB (General Purpose cap): Hyperscale Premium-series (Intel Ice Lake) supports up to 100 TB."
        elif _has("Intel", "Gen5"):
            rec_gen = "Gen5"
            rationale = (
                f"Gen5 (Intel Broadwell, 5.1 GiB/vCore) covers {t['target_vcpus']} vCores and "
                f"{t['target_ram_gib']:.0f} GiB RAM across General Purpose, Hyperscale, and Business Critical."
            )
        else:
            rec_gen = gens[0] if gens else "Gen5"
            rationale = f"Selected {rec_gen} from available regional Azure SQL Database hardware families."

    elif target == TARGET_SQL_MI:
        rec_arch = "Intel"
        tier_filter = (
            sql_mi_tier if sql_mi_tier in ("General Purpose", "Business Critical")
            else ("Business Critical" if sql_mi_tier == "Auto" and iops_need > 20000 else "General Purpose")
        )
        tier_pool = [s for s in enriched if s["tier"] == tier_filter] or enriched

        def _fit_series(series_name: str) -> Optional[Dict[str, Any]]:
            matches = sorted(
                (
                    s for s in tier_pool
                    if s["series_gen"] == series_name
                    and s["vcpus"] >= t["target_vcpus"]
                    and _sql_mi_max_memory(s) >= t["target_ram_gib"]
                    and (not iops_need or (s.get("max_iops") or 10**9) >= iops_need)
                    and (s.get("max_storage_gib") or 10**9) >= t["target_storage_gib"]
                ),
                key=lambda s: (s["vcpus"], s["memory_gib"]),
            )
            return matches[0] if matches else None

        fit_gen5 = _fit_series("Gen5")
        fit_prem = _fit_series("Premium-series")
        fit_mo = _fit_series("Premium-series Memory-optimized")
        base_vc = fit_gen5["vcpus"] if fit_gen5 else 10**9
        prem_vc = fit_prem["vcpus"] if fit_prem else 10**9

        if fit_mo and fit_mo["vcpus"] < min(base_vc, prem_vc):
            rec_gen = "Premium-series Memory-optimized"
            rationale = (
                f"Catalog fit: Memory-optimized satisfies {t['target_ram_gib']:.0f} GiB RAM in {fit_mo['vcpus']} vCores "
                f"(fewer vCores than Gen5/Premium-series)."
            )
        elif fit_prem and (
            fit_prem["vcpus"] < base_vc
            or fit_gen5 is None
            or iops_need > 15000
            or platform == "IBM Power / AIX"
        ):
            rec_gen = "Premium-series"
            rationale = (
                f"Catalog fit: Premium-series satisfies compute, memory, IOPS, and storage in {fit_prem['vcpus']} vCores "
                "on newer Intel Ice Lake hardware."
            )
        elif fit_gen5:
            rec_gen = "Gen5"
            rationale = (
                f"Catalog fit: Gen5 satisfies {t['target_vcpus']} vCores and {t['target_ram_gib']:.0f} GiB RAM "
                f"in {fit_gen5['vcpus']} vCores ({fit_gen5['memory_gib']:.0f} GiB) at the lowest baseline cost."
            )
        else:
            rec_gen = gens[0] if gens else "Gen5"
            rationale = f"Selected {rec_gen} from available regional SQL MI hardware families."

    elif target == TARGET_ORACLE_VM:
        ebds = [s for s in enriched if "bds" in s["sku"].lower()]
        constrained_intel = [s for s in enriched if s["cpu_arch"] == "Intel" and (s.get("meta") or {}).get("constrained_core")]
        if iops_need > 20000 and ebds:
            rec_arch, rec_gen = ebds[0]["cpu_arch"], ebds[0]["series_gen"]
            rationale = "High IOPS Oracle workload: Intel Ebdsv5 constrained-core VMs maximize remote storage IOPS while minimizing Oracle processor licenses."
        elif ram_ratio > 4.0 and constrained_intel:
            rec_arch, rec_gen = "Intel", constrained_intel[0]["series_gen"]
            rationale = f"Memory-heavy Oracle workload ({ram_ratio:.1f} GiB/vCPU): Intel constrained-core VMs meet RAM without paying for unused Oracle core licenses."
        elif _has("AMD", "v5") and platform != "IBM Power / AIX":
            rec_arch, rec_gen = "AMD", "v5"
            rationale = "Balanced CPU/RAM Oracle VM footprint: AMD EPYC (v5) delivers strong price-performance when constrained-core licensing is not needed."
        elif _has("Intel", "v5"):
            rec_arch, rec_gen = "Intel", "v5"
            rationale = "Intel v5 (Ice Lake) provides predictable compute and storage throughput for Oracle on Azure VMs."

    elif target == TARGET_ORACLE_PAAS:
        ecpu_need = max(t["target_vcpus"], int(math.ceil(t["target_ram_gib"] / 2.0)))
        if ecpu_need <= 512 and iops_need <= 100000 and _has("Managed", "Autonomous Serverless"):
            rec_arch, rec_gen = "Managed", "Autonomous Serverless"
            rationale = "Workload fits within Autonomous Database Serverless (≤512 ECPUs) for elastic ECPU scaling on managed Exadata."
        elif _has("AMD", "Exadata X11M"):
            rec_arch, rec_gen = "AMD", "Exadata X11M"
            rationale = "Large or ultra-high-IOPS Oracle estate: Exadata X11M (AMD EPYC) offers the latest generation throughput and scale."
        elif _has("Intel", "Exadata X9M"):
            rec_arch, rec_gen = "Intel", "Exadata X9M"
            rationale = "Large or ultra-high-IOPS Oracle estate: Exadata X9M (Intel Xeon) provides dedicated Exadata capacity."

    return {
        "recommended_arch": rec_arch,
        "recommended_series": rec_gen,
        "rationale": rationale,
        "source_note": source_note,
    }


def recommend_target(
    target: str,
    catalog: Optional[List[Dict[str, Any]]] = None,
    cpu_arch: str = "Auto",
    series_gen: str = "Auto",
    source_cpu_profile: Optional[Dict[str, Any]] = None,
    **kwargs,
) -> Dict[str, Any]:
    """Dispatches sizing to the requested Azure target, applying auto or manual CPU arch & series preferences."""
    fallback_note = None
    if not catalog:
        from core.azure_catalog import _fallback_catalog
        catalog = _fallback_catalog(target)
    catalog = enrich_catalog_cpu_meta(catalog)

    auto_cpu = recommend_cpu_profile(
        target=target,
        catalog=catalog,
        vcpus=kwargs["vcpus"],
        ram_gb=kwargs["ram_gb"],
        disk_gb=kwargs.get("disk_gb", 0.0),
        is_production=kwargs.get("is_production", True),
        peak_cpu_pct=kwargs.get("peak_cpu_pct"),
        working_set_gb=kwargs.get("working_set_gb"),
        growth_gb_per_month=kwargs.get("growth_gb_per_month"),
        peak_iops=kwargs.get("peak_iops"),
        sql_mi_tier=kwargs.get("sql_mi_tier", "General Purpose"),
        source_cpu_profile=source_cpu_profile,
    )

    eff_arch = auto_cpu["recommended_arch"] if (not cpu_arch or cpu_arch == "Auto") else cpu_arch
    eff_gen = auto_cpu["recommended_series"] if (not series_gen or series_gen == "Auto") else series_gen
    overridden = (
        (cpu_arch not in ("", "Auto") and cpu_arch != auto_cpu["recommended_arch"])
        or (series_gen not in ("", "Auto") and series_gen != auto_cpu["recommended_series"])
    )

    filtered_catalog, filter_note = filter_catalog_by_cpu_pref(catalog, cpu_arch=eff_arch, series_gen=eff_gen)
    # Only surface a fallback note when the user manually requested a filter that wasn't available
    if overridden and filter_note:
        fallback_note = filter_note

    if target == TARGET_POSTGRESQL:
        rec = recommend_azure_postgresql(
            vcpus=kwargs["vcpus"],
            ram_gb=kwargs["ram_gb"],
            disk_gb=kwargs["disk_gb"],
            source_engine=kwargs.get("source_engine", "IBM Db2"),
            is_production=kwargs.get("is_production", True),
            ha_override=kwargs.get("ha_override"),
            peak_cpu_pct=kwargs.get("peak_cpu_pct"),
            working_set_gb=kwargs.get("working_set_gb"),
            memory_profile=kwargs.get("memory_profile", "Auto"),
            growth_gb_per_month=kwargs.get("growth_gb_per_month"),
            peak_iops=kwargs.get("peak_iops"),
            client_connections=kwargs.get("client_connections"),
            target_cpu_utilization=kwargs.get("target_cpu_utilization", TARGET_CPU_UTILIZATION),
            catalog=filtered_catalog,
        )
        rec["target"] = TARGET_POSTGRESQL
        pg_tier = rec["recommended_sku"].get("tier", "")
        is_burstable = pg_tier == "Burstable"
        rec["storage_type"] = "Premium SSD (v1)" if is_burstable else "Premium SSD v2"
        rec["has_iops_slider"] = not is_burstable
        sto_why = (rec.get("reasoning") or {}).get("storage_sizing")
        if sto_why is not None:
            sto_why["storage_type"] = rec["storage_type"]
            if is_burstable:
                sto_why["iops_justification"] = (
                    f"Burstable uses Premium SSD (v1) (not Premium SSD v2), delivering up to "
                    f"{rec['effective_iops']:,} effective IOPS."
                )
                sto_why["justification"] = sto_why.get("justification", "").replace(
                    "Premium SSD v2", "Premium SSD (v1)"
                )
            elif "125 MB/s" not in sto_why.get("iops_justification", ""):
                sto_why["iops_justification"] = (
                    sto_why.get("iops_justification", "")
                    + " Premium SSD v2 includes 3,000 free IOPS and 125 MB/s free throughput."
                )
    elif target == TARGET_SQL_DB:
        rec = _recommend_sql_db(catalog=filtered_catalog, **kwargs)
    elif target == TARGET_SQL_MI:
        rec = _recommend_sql_mi(catalog=filtered_catalog, **kwargs)
    elif target == TARGET_ORACLE_PAAS:
        rec = _recommend_oracle_paas(catalog=filtered_catalog, **kwargs)
    elif target == TARGET_ORACLE_VM:
        rec = _recommend_oracle_vm(catalog=filtered_catalog, **kwargs)
    else:
        raise ValueError(f"Unsupported target: {target!r}")

    sku = rec["recommended_sku"]
    rec["cpu_pref_note"] = fallback_note
    rec["cpu_recommendation"] = {
        "recommended_arch": auto_cpu["recommended_arch"],
        "recommended_series": auto_cpu["recommended_series"],
        "selected_arch": sku.get("cpu_arch", eff_arch),
        "selected_series": sku.get("series_gen", eff_gen),
        "processor": sku.get("processor", ""),
        "cores_summary": _cores_summary(target, sku),
        "rationale": auto_cpu["rationale"],
        "source_note": auto_cpu["source_note"],
        "overridden": overridden,
    }
    return rec


def recommend_target_options(
    target: str,
    catalog: Optional[List[Dict[str, Any]]] = None,
    **kwargs,
) -> Dict[str, Dict[str, Any]]:
    """Runs recommend_target once per SIZING_OPTIONS entry (conservative, balanced, lean)."""
    options: Dict[str, Dict[str, Any]] = {}
    for label, utilization in SIZING_OPTIONS:
        rec = recommend_target(target, catalog=catalog, target_cpu_utilization=utilization, **kwargs)
        options[label] = {"target_cpu_utilization": utilization, "rec": rec}
    return options
