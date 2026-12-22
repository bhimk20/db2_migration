"""
Dynamic regional SKU catalog for Azure migration targets.

Resolution order per (target, region):
1. Azure ARM Capabilities / Resource SKUs API (when signed in via core.azure_auth) — authoritative per-region
   vCPUs, RAM, max IOPS, storage limits, and zone-redundant HA support.
2. Public Pricing API discovery (Azure Retail Prices API / Oracle Public Pricelist API) — zero-login fallback
   that discovers which tiers, families, and SKUs are offered in the selected region.
3. Minimal built-in fallback — ensures the app still works offline on first run.

Results are cached on disk under ~/.db2_migration/catalog/ for 24 hours.
"""

import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from core.azure_auth import ARM_BASE_URL, AzureAuthError, arm_get_json, get_valid_token
from core.path_manager import APP_DIR

TARGET_POSTGRESQL = "postgresql"
TARGET_SQL_DB = "sql_db"
TARGET_SQL_MI = "sql_mi"
TARGET_ORACLE_PAAS = "oracle_db_azure"
TARGET_ORACLE_VM = "oracle_vm"

CATALOG_CACHE_DIR = APP_DIR / "catalog"
CATALOG_CACHE_TTL_S = 24 * 3600

NON_AZ_REGIONS = {"canadaeast"}

# ---------------- THIN FAMILY / RATIO SPECS (used when public pricing APIs omit hardware fields) ----------------

_PG_VCORE_STEPS = (2, 4, 8, 16, 32, 48, 64, 96, 128, 192)
_PG_BURSTABLE_SPECS: Dict[str, Tuple[int, float, int]] = {
    "b1ms": (1, 2.0, 640),
    "b2s": (2, 4.0, 1280),
    "b2ms": (2, 8.0, 1920),
    "b4ms": (4, 16.0, 2880),
    "b8ms": (8, 32.0, 4320),
    "b12ms": (12, 48.0, 4320),
    "b16ms": (16, 64.0, 4320),
    "b20ms": (20, 80.0, 4320),
}
_PG_VM_IOPS_KNOWN: Dict[str, int] = {
    "Standard_D2ds_v5": 3750, "Standard_D4ds_v5": 6400, "Standard_D8ds_v5": 12800,
    "Standard_D16ds_v5": 25600, "Standard_D32ds_v5": 51200,
    "Standard_D64ds_v5": 80000, "Standard_D96ds_v5": 80000,
    "Standard_E2ds_v5": 3200, "Standard_E64ds_v5": 80000,
}

# Azure SQL Database (PaaS Single Database / Elastic Pool vCore) hardware families
_SQL_DB_FAMILIES: Dict[str, Dict[str, Any]] = {
    "Gen5": {
        "label": "Standard-series (Gen5)",
        "ram_per_vcore": 5.1,
        "vcores": (2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 24, 32, 40, 80),
        "tiers": ("General Purpose", "Hyperscale", "Business Critical"),
        "sku_fam": "Gen5",
    },
    "PremiumSeries": {
        "label": "Premium-series",
        "ram_per_vcore": 7.0,
        "vcores": (2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 24, 32, 40, 64, 80, 96, 128),
        "tiers": ("Hyperscale",),
        "sku_fam": "PRMS",
    },
    "PremiumSeriesMemoryOptimized": {
        "label": "Premium-series Memory-optimized",
        "ram_per_vcore": 13.6,
        "vcores": (2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 24, 32, 40, 64, 80, 96, 128),
        "tiers": ("Hyperscale",),
        "sku_fam": "MOPRMS",
    },
}


def _build_sql_db_skus(
    region: str,
    source: str,
    available_pairs: Optional[set] = None,
) -> List[Dict[str, Any]]:
    region_has_az = region.lower() not in NON_AZ_REGIONS if region else True
    tier_codes = {"General Purpose": "GP", "Hyperscale": "HS", "Business Critical": "BC"}
    skus: List[Dict[str, Any]] = []
    for fam_code, fam_spec in _SQL_DB_FAMILIES.items():
        for tier in fam_spec["tiers"]:
            if available_pairs is not None and (tier, fam_code) not in available_pairs:
                continue
            tcode = tier_codes[tier]
            max_sto = 102400 if tier == "Hyperscale" else 4096
            for vc in fam_spec["vcores"]:
                if tier == "Business Critical":
                    max_iops = min(204800, vc * 4000)
                elif tier == "Hyperscale":
                    max_iops = min(204800, vc * 2560)
                else:
                    max_iops = min(20000, vc * 640)
                skus.append({
                    "target": TARGET_SQL_DB,
                    "sku": f"{tcode}_{fam_spec['sku_fam']}_{vc}",
                    "tier": tier,
                    "family": fam_spec["label"],
                    "vcpus": vc,
                    "memory_gib": round(vc * fam_spec["ram_per_vcore"], 1),
                    "max_iops": max_iops,
                    "max_storage_gib": max_sto,
                    "ha_supported": True,
                    "zone_redundant": region_has_az,
                    "source": source,
                    "meta": {"hardware_family": fam_code, "has_iops_slider": False},
                })
    return skus


def _build_sql_db_from_retail(region: str) -> List[Dict[str, Any]]:
    from core.azure_pricing import fetch_sql_db_prices, parse_sql_db_prices

    parsed = parse_sql_db_prices(fetch_sql_db_prices(region))
    pairs = set((parsed.get("compute") or {}).keys())
    if not pairs:
        return []
    return _build_sql_db_skus(region, "retail_api", available_pairs=pairs)


# SQL MI hardware family ratios (RAM GiB per vCore, max storage GiB GP/BC, vCore steps)
_SQL_MI_FAMILIES: Dict[str, Dict[str, Any]] = {
    "Gen5": {
        "label": "Standard-series (Gen5)",
        "ram_per_vcore": 5.1,
        "vcores": (4, 8, 16, 24, 32, 40, 64, 80),
        "max_storage_gp": 32768,
        "max_storage_bc": 4096,
        "iops_per_vcore_bc": 4000,
    },
    "PremiumSeries": {
        "label": "Premium-series",
        "ram_per_vcore": 7.0,
        "ram_max_per_vcore": 12.0,
        "vcores": (4, 6, 8, 10, 12, 16, 20, 24, 32, 40, 48, 56, 64, 80, 96, 128),
        "max_storage_gp": 32768,
        "max_storage_bc": 16384,
        "iops_per_vcore_bc": 4000,
    },
    "PremiumSeriesMemoryOptimized": {
        "label": "Premium-series Memory-optimized",
        "ram_per_vcore": 13.6,
        "vcores": (4, 6, 8, 10, 12, 16, 20, 24, 32, 40, 48, 56, 64, 80, 96, 128),
        "max_storage_gp": 32768,
        "max_storage_bc": 16384,
        "iops_per_vcore_bc": 4000,
    },
}


def _sql_mi_max_storage(fam_code: str, tier: str, vcores: int) -> int:
    """Returns exact Azure Portal max storage (GiB) for SQL MI by hardware family, tier, and vCore count."""
    if tier == "Business Critical":
        if fam_code == "Gen5":
            return 1024 if vcores <= 16 else 4096
        return 2048 if vcores <= 8 else 16384
    if vcores <= 4:
        return 2048
    if vcores <= 8:
        return 8192
    return 32768


# Database-suitable Azure VM regex for Oracle on Azure VMs (includes constrained-core e.g. Standard_E16-4ds_v5)
_ORACLE_VM_RE = re.compile(
    r"^Standard_(?P<series>[DE])(?P<total>\d+)(?:-(?P<active>\d+))?(?P<subfam>b?d?a?s)_v(?P<ver>[56])$"
)

# Exact Microsoft Learn uncached disk IOPS ceilings by total parent vCPUs
_ORACLE_VM_IOPS_EBDSV5: Dict[int, int] = {4: 20000, 8: 40000, 16: 70000, 32: 140000, 64: 230000}
_ORACLE_VM_IOPS_STANDARD_V5: Dict[int, int] = {4: 6400, 8: 12800, 16: 25600, 32: 51200, 64: 80000}

# Autonomous Database Serverless ECPU steps (Oracle Database@Azure)
_ORACLE_ADB_ECPU_STEPS = (2, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384, 512)
_ORACLE_EXADATA_SHAPES = (
    # (sku, tier, family, min_ecpus, max_ecpus, ram_gib, max_storage_gib, max_iops)
    ("Exadata.X9M.Quarter", "Exadata Database Service", "Exadata X9M", 8, 252, 2780.0, 163840, 200000),
    ("Exadata.X11M.Quarter", "Exadata Database Service", "Exadata X11M", 8, 380, 2780.0, 163840, 300000),
)


def _cache_path(target: str, region: str, source: str) -> Any:
    safe_region = re.sub(r"[^a-z0-9_-]", "", region.lower())
    return CATALOG_CACHE_DIR / f"{target}_{safe_region}_{source}.json"


def _read_cache(path: Any, allow_stale: bool = False) -> Optional[List[Dict[str, Any]]]:
    if not path.exists():
        return None
    if not allow_stale and time.time() - path.stat().st_mtime >= CATALOG_CACHE_TTL_S:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) and data else None
    except Exception:
        return None


def _write_cache(path: Any, items: List[Dict[str, Any]]) -> None:
    try:
        CATALOG_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(items), encoding="utf-8")
    except Exception:
        pass


def clear_catalog_cache() -> int:
    """Deletes cached catalog JSON files. Returns count removed."""
    removed = 0
    if CATALOG_CACHE_DIR.exists():
        for f in CATALOG_CACHE_DIR.glob("*.json"):
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
    return removed


# ---------------- ARM CAPABILITIES PARSERS ----------------

def parse_arm_postgresql_capabilities(payload: Dict[str, Any], region: str = "") -> List[Dict[str, Any]]:
    """Parses Microsoft.DBforPostgreSQL/locations/{region}/capabilities into normalized SKU entries."""
    skus: List[Dict[str, Any]] = []
    seen = set()
    region_has_az = region.lower() not in NON_AZ_REGIONS if region else True
    values = payload.get("value") if isinstance(payload, dict) else []
    for cap in values or []:
        zone_redundant_region = bool(cap.get("zoneRedundantHaSupported", True)) and region_has_az
        editions = cap.get("supportedServerEditions") or cap.get("supportedFlexibleServerEditions") or []
        for ed in editions:
            raw_tier = ed.get("name", "")
            tier = (
                "Burstable" if "burstable" in raw_tier.lower()
                else "Memory Optimized" if "memory" in raw_tier.lower()
                else "General Purpose"
            )
            edition_skus = ed.get("supportedServerSkus") or []
            for s in edition_skus:
                name = s.get("name", "")
                vcores = int(s.get("vCores") or 0)
                if not name or vcores <= 0 or (tier, name) in seen:
                    continue
                seen.add((tier, name))
                mem_per_vcore_mb = float(s.get("supportedMemoryPerVcoreMb") or 0)
                if mem_per_vcore_mb > 0:
                    mem_gib = round(vcores * mem_per_vcore_mb / 1024.0, 1)
                else:
                    mem_gib = float(vcores * (8 if tier == "Memory Optimized" else 4))
                max_iops = s.get("supportedIops")
                family = _pg_family_label(name, tier)
                ha_ok = tier != "Burstable"
                skus.append({
                    "target": TARGET_POSTGRESQL,
                    "sku": name,
                    "tier": tier,
                    "family": family,
                    "vcpus": vcores,
                    "memory_gib": mem_gib,
                    "max_iops": int(max_iops) if max_iops else _PG_VM_IOPS_KNOWN.get(name),
                    "max_storage_gib": 65536,
                    "ha_supported": ha_ok,
                    "zone_redundant": ha_ok and zone_redundant_region,
                    "source": "arm",
                    "meta": {"storage_type": "Premium SSD" if tier == "Burstable" else "Premium SSD v2"},
                })
    skus.sort(key=lambda x: (x["tier"], x["vcpus"], x["memory_gib"], x["sku"]))
    return skus


def _pg_family_label(sku: str, tier: str) -> str:
    if tier == "Burstable":
        return "B-Series"
    m = re.match(r"^Standard_([DE])\d+(a?)d?s_v(\d+)$", sku)
    if m:
        return f"{m.group(1)}-Series v{m.group(3)}" + (" (AMD)" if m.group(2) else "")
    return tier


def parse_arm_sql_mi_capabilities(payload: Dict[str, Any], region: str = "") -> List[Dict[str, Any]]:
    """Parses Microsoft.Sql/locations/{region}/capabilities for Managed Instance editions & families."""
    skus: List[Dict[str, Any]] = []
    seen = set()
    region_has_az = region.lower() not in NON_AZ_REGIONS if region else True
    versions = payload.get("supportedManagedInstanceVersions") or []
    for ver in versions:
        for ed in ver.get("supportedEditions") or []:
            ed_name = ed.get("name", "")
            tier = "Business Critical" if "business" in ed_name.lower() else "General Purpose"
            for fam in ed.get("supportedFamilies") or []:
                fam_code = fam.get("name", "")
                fam_spec = _SQL_MI_FAMILIES.get(fam_code)
                if not fam_spec:
                    # Normalize common ARM aliases (e.g. G8IM -> PremiumSeries, G8IH -> PremiumSeriesMemoryOptimized)
                    low = fam_code.lower()
                    if "mem" in low or "g8ih" in low:
                        fam_code = "PremiumSeriesMemoryOptimized"
                    elif "prem" in low or "g8im" in low:
                        fam_code = "PremiumSeries"
                    else:
                        fam_code = "Gen5"
                    fam_spec = _SQL_MI_FAMILIES[fam_code]
                zr = bool(fam.get("zoneRedundant", True)) and region_has_az
                vcore_entries = fam.get("supportedVcoresValues") or []
                for vc in vcore_entries:
                    vcores = int(vc.get("value") or 0)
                    if vcores <= 0:
                        continue
                    tier_code = "BC" if tier == "Business Critical" else "GP"
                    sku_name = f"{tier_code}_{fam_code}_{vcores}"
                    if sku_name in seen:
                        continue
                    seen.add(sku_name)
                    # Extract exact ARM storage & IOPS limits from ManagedInstanceVcoresCapability when present
                    arm_max_sto = None
                    for sz in vc.get("supportedStorageSizes") or []:
                        mx = (sz.get("maxSize") or {}) if isinstance(sz, dict) else {}
                        val = mx.get("limit")
                        unit = str(mx.get("unit") or "").lower()
                        if val:
                            gb = int(val) // 1024 if "megabyte" in unit or unit == "mb" else int(val)
                            arm_max_sto = max(arm_max_sto or 0, gb)
                    max_sto = arm_max_sto or _sql_mi_max_storage(fam_code, tier, vcores)

                    arm_min_iops = None
                    arm_max_iops = None
                    s_iops = vc.get("supportedStorageIOps") or vc.get("supportedStorageIops")
                    if isinstance(s_iops, dict):
                        arm_min_iops = s_iops.get("minValue") or s_iops.get("min")
                        arm_max_iops = s_iops.get("maxValue") or s_iops.get("max")
                    elif isinstance(s_iops, list):
                        for entry in s_iops:
                            if isinstance(entry, dict):
                                lo = entry.get("minValue") or entry.get("min")
                                hi = entry.get("maxValue") or entry.get("max")
                                if lo is not None:
                                    arm_min_iops = min(arm_min_iops, int(lo)) if arm_min_iops is not None else int(lo)
                                if hi is not None:
                                    arm_max_iops = max(arm_max_iops or 0, int(hi))
                    if arm_max_iops is None and vc.get("includedStorageIOps"):
                        arm_max_iops = int(vc["includedStorageIOps"])

                    fallback_max_iops = vcores * fam_spec["iops_per_vcore_bc"] if tier == "Business Critical" else min(80000, vcores * 1600)
                    max_iops = int(arm_max_iops) if arm_max_iops else fallback_max_iops
                    meta_obj: Dict[str, Any] = {
                        "hardware_family": fam_code,
                        "has_iops_slider": tier == "General Purpose",
                        "flexible_memory": fam_code == "PremiumSeries",
                    }
                    if fam_code == "PremiumSeries":
                        meta_obj["ram_max_gib"] = round(vcores * fam_spec["ram_max_per_vcore"], 1)
                    if arm_min_iops is not None:
                        meta_obj["min_iops"] = int(arm_min_iops)
                    skus.append({
                        "target": TARGET_SQL_MI,
                        "sku": sku_name,
                        "tier": tier,
                        "family": fam_spec["label"],
                        "vcpus": vcores,
                        "memory_gib": round(vcores * fam_spec["ram_per_vcore"], 1),
                        "max_iops": max_iops,
                        "max_storage_gib": max_sto,
                        "ha_supported": True,
                        "zone_redundant": zr,
                        "source": "arm",
                        "meta": meta_obj,
                    })
    skus.sort(key=lambda x: (x["tier"], x["vcpus"], x["memory_gib"], x["sku"]))
    return skus


def parse_arm_compute_skus_for_oracle(payload: Dict[str, Any], region: str) -> List[Dict[str, Any]]:
    """Parses Microsoft.Compute/skus for database-suitable & constrained-core Azure VMs."""
    skus: List[Dict[str, Any]] = []
    seen = set()
    for item in payload.get("value") or []:
        if item.get("resourceType") != "virtualMachines":
            continue
        name = item.get("name", "")
        if not name or name in seen:
            continue
        m = _ORACLE_VM_RE.match(name)
        if not m:
            continue
        # Skip SKUs restricted across the whole location
        restrictions = item.get("restrictions") or []
        if any(r.get("type") == "Location" for r in restrictions):
            continue
        caps = {c["name"]: c["value"] for c in (item.get("capabilities") or []) if "name" in c}
        if caps.get("PremiumIO", "").lower() == "false":
            continue
        total_vcpus = int(float(caps.get("vCPUs") or m.group("total")))
        active_vcpus = int(float(caps.get("vCPUsAvailable") or m.group("active") or total_vcpus))
        mem_gib = float(caps.get("MemoryGB") or 0)
        if active_vcpus <= 0 or mem_gib <= 0:
            continue
        iops_raw = caps.get("UncachedDiskIOPS")
        max_iops = int(float(iops_raw)) if iops_raw else None
        is_constrained = active_vcpus < total_vcpus
        series = m.group("series")
        ver = m.group("ver")
        subfam = m.group("subfam")
        tier = "Memory Optimized (Constrained)" if is_constrained else (
            "Memory Optimized" if series == "E" else "General Purpose"
        )
        seen.add(name)
        skus.append({
            "target": TARGET_ORACLE_VM,
            "sku": name,
            "tier": tier,
            "family": f"{series}{subfam}_v{ver}",
            "vcpus": active_vcpus,
            "memory_gib": round(mem_gib, 1),
            "max_iops": max_iops,
            "max_storage_gib": 65536,
            "ha_supported": True,
            "zone_redundant": True,
            "source": "arm",
            "meta": {
                "total_vcpus": total_vcpus,
                "constrained_core": is_constrained,
                "oracle_vcpu_ratio": 2,  # 2 vCPUs = 1 Oracle Processor license (hyperthreaded)
            },
        })
    skus.sort(key=lambda x: (x["vcpus"], x["memory_gib"], x["sku"]))
    return skus


def parse_arm_oracle_db_shapes(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parses Oracle.Database/locations/{region}/dbSystemShapes and appends Autonomous Serverless ECPU steps."""
    skus = _oracle_adb_skus("arm")
    seen = {s["sku"] for s in skus}
    for item in payload.get("value") or []:
        props = item.get("properties") or {}
        name = item.get("name") or props.get("shapeName") or ""
        if not name or name in seen:
            continue
        seen.add(name)
        min_cores = int(props.get("minCoreCountPerNode") or props.get("minimumCoreCount") or 4)
        max_cores = int(props.get("availableCoreCount") or max(min_cores, 32))
        mem_gib = float(props.get("availableMemoryInGbs") or min_cores * 16)
        sto_tb = float(props.get("availableDataStorageInTbs") or 2)
        skus.append({
            "target": TARGET_ORACLE_PAAS,
            "sku": name,
            "tier": "Exadata Database Service" if "exadata" in name.lower() else "Base Database Service",
            "family": props.get("shapeFamily") or "Oracle Database@Azure",
            "vcpus": min_cores,
            "memory_gib": round(mem_gib, 1),
            "max_iops": 200000 if "exadata" in name.lower() else 50000,
            "max_storage_gib": int(sto_tb * 1024),
            "ha_supported": True,
            "zone_redundant": True,
            "source": "arm",
            "meta": {"max_cores": max_cores, "deployment": "exadata" if "exadata" in name.lower() else "base_db"},
        })
    return skus


def _fetch_arm_catalog(target: str, region: str, auth_state: Dict[str, Any]) -> List[Dict[str, Any]]:
    token = get_valid_token(auth_state)
    sub_id = (auth_state or {}).get("subscription_id", "")
    if not token or not sub_id:
        return []
    if target == TARGET_POSTGRESQL:
        url = f"{ARM_BASE_URL}/subscriptions/{sub_id}/providers/Microsoft.DBforPostgreSQL/locations/{region}/capabilities?api-version=2024-08-01"
        return parse_arm_postgresql_capabilities(arm_get_json(url, token), region=region)
    if target == TARGET_SQL_MI:
        url = f"{ARM_BASE_URL}/subscriptions/{sub_id}/providers/Microsoft.Sql/locations/{region}/capabilities?api-version=2025-01-01"
        return parse_arm_sql_mi_capabilities(arm_get_json(url, token), region=region)
    if target == TARGET_ORACLE_VM:
        url = (
            f"{ARM_BASE_URL}/subscriptions/{sub_id}/providers/Microsoft.Compute/skus"
            f"?api-version=2021-07-01&$filter=location%20eq%20'{region}'"
        )
        return parse_arm_compute_skus_for_oracle(arm_get_json(url, token), region)
    if target == TARGET_ORACLE_PAAS:
        url = f"{ARM_BASE_URL}/subscriptions/{sub_id}/providers/Oracle.Database/locations/{region}/dbSystemShapes?api-version=2025-03-01"
        return parse_arm_oracle_db_shapes(arm_get_json(url, token))
    return []


# ---------------- PUBLIC PRICING API CATALOG BUILDERS (zero-login fallback) ----------------

def _build_pg_from_retail(region: str) -> List[Dict[str, Any]]:
    from core.azure_pricing import fetch_prices, parse_prices

    parsed = parse_prices(fetch_prices(region))
    skus: List[Dict[str, Any]] = []
    region_has_az = region.lower() not in NON_AZ_REGIONS
    # Burstable SKUs actually priced in this region
    for b_key in sorted(parsed.get("burstable", {})):
        spec = _PG_BURSTABLE_SPECS.get(b_key)
        if not spec:
            continue
        vcpus, mem, iops = spec
        sku_name = "Standard_" + b_key[0].upper() + b_key[1:]
        skus.append({
            "target": TARGET_POSTGRESQL,
            "sku": sku_name,
            "tier": "Burstable",
            "family": "B-Series",
            "vcpus": vcpus,
            "memory_gib": mem,
            "max_iops": iops,
            "max_storage_gib": 32768,
            "ha_supported": False,
            "zone_redundant": False,
            "source": "retail_api",
            "meta": {"storage_type": "Premium SSD"},
        })
    # vCore families priced in this region (v5/v6 Intel & AMD, both d and non-d series)
    compute_fams = parsed.get("compute", {})
    for fam_key in sorted(compute_fams):
        m = re.match(r"^([DE])(a?)(d?)s?v(\d+)$", fam_key)
        if not m:
            continue
        series, amd, disk, ver = m.group(1), m.group(2), m.group(3), int(m.group(4))
        if ver < 5:
            continue  # Skip legacy v3/v4 when v5+ exists
        tier = "Memory Optimized" if series == "E" else "General Purpose"
        ram_per_vcore = 8.0 if series == "E" else 4.0
        fam_label = f"{series}-Series v{ver}" + (" (AMD)" if amd else "")
        for vc in _PG_VCORE_STEPS:
            # Intel v6 scales up to 192 vCores; AMD (v5/v6) and Intel v5 cap at 96 (E v5 caps at 64)
            if amd and vc > 96:
                continue
            if ver == 5 and (vc > 96 or (series == "E" and vc == 96)):
                continue
            sku_name = f"Standard_{series}{vc}{amd}{disk}s_v{ver}"
            skus.append({
                "target": TARGET_POSTGRESQL,
                "sku": sku_name,
                "tier": tier,
                "family": fam_label,
                "vcpus": vc,
                "memory_gib": round(vc * ram_per_vcore, 1),
                "max_iops": _PG_VM_IOPS_KNOWN.get(sku_name),
                "max_storage_gib": 65536,
                "ha_supported": True,
                "zone_redundant": region_has_az,
                "source": "retail_api",
                "meta": {"price_family": fam_key, "storage_type": "Premium SSD v2"},
            })
    return skus


def _build_sql_mi_from_retail(region: str) -> List[Dict[str, Any]]:
    from core.azure_pricing import fetch_prices, parse_sql_mi_prices

    parsed = parse_sql_mi_prices(fetch_prices(region, service="SQL Managed Instance"))
    skus: List[Dict[str, Any]] = []
    region_has_az = region.lower() not in NON_AZ_REGIONS
    for (tier, fam_code) in sorted(parsed.get("compute", {})):
        fam_spec = _SQL_MI_FAMILIES.get(fam_code)
        if not fam_spec:
            continue
        tier_code = "BC" if tier == "Business Critical" else "GP"
        for vc in fam_spec["vcores"]:
            max_iops = vc * fam_spec["iops_per_vcore_bc"] if tier == "Business Critical" else min(80000, vc * 1600)
            max_sto = _sql_mi_max_storage(fam_code, tier, vc)
            meta_obj: Dict[str, Any] = {
                "hardware_family": fam_code,
                "has_iops_slider": tier == "General Purpose",
                "flexible_memory": fam_code == "PremiumSeries",
            }
            if fam_code == "PremiumSeries":
                meta_obj["ram_max_gib"] = round(vc * fam_spec["ram_max_per_vcore"], 1)
            skus.append({
                "target": TARGET_SQL_MI,
                "sku": f"{tier_code}_{fam_code}_{vc}",
                "tier": tier,
                "family": fam_spec["label"],
                "vcpus": vc,
                "memory_gib": round(vc * fam_spec["ram_per_vcore"], 1),
                "max_iops": max_iops,
                "max_storage_gib": max_sto,
                "ha_supported": True,
                "zone_redundant": region_has_az,
                "source": "retail_api",
                "meta": meta_obj,
            })
    return skus


def _build_oracle_vm_from_retail(region: str) -> List[Dict[str, Any]]:
    from core.azure_pricing import fetch_oracle_vm_prices, parse_vm_prices

    parsed = parse_vm_prices(fetch_oracle_vm_prices(region))
    skus: List[Dict[str, Any]] = []
    for name in sorted(parsed.get("vms", {})):
        m = _ORACLE_VM_RE.match(name)
        if not m:
            continue
        series = m.group("series")
        total_vcpus = int(m.group("total"))
        active_vcpus = int(m.group("active") or total_vcpus)
        subfam = m.group("subfam")
        ver = m.group("ver")
        ram_per_total_vcore = 8.0 if series == "E" else 4.0
        mem_gib = round(total_vcpus * ram_per_total_vcore, 1)
        is_constrained = active_vcpus < total_vcpus
        # Exact Microsoft Learn uncached disk IOPS ceilings by parent VM vCPU count
        if "b" in subfam:
            max_iops = _ORACLE_VM_IOPS_EBDSV5.get(
                total_vcpus, min(230000, max(20000, total_vcpus * 4000))
            )
        else:
            max_iops = _ORACLE_VM_IOPS_STANDARD_V5.get(
                total_vcpus, min(80000, max(3200, total_vcpus * 1600))
            )
        tier = "Memory Optimized (Constrained)" if is_constrained else (
            "Memory Optimized" if series == "E" else "General Purpose"
        )
        skus.append({
            "target": TARGET_ORACLE_VM,
            "sku": name,
            "tier": tier,
            "family": f"{series}{subfam}_v{ver}",
            "vcpus": active_vcpus,
            "memory_gib": mem_gib,
            "max_iops": max_iops,
            "max_storage_gib": 65536,
            "ha_supported": True,
            "zone_redundant": True,
            "source": "retail_api",
            "meta": {
                "total_vcpus": total_vcpus,
                "constrained_core": is_constrained,
                "oracle_vcpu_ratio": 2,
            },
        })
    skus.sort(key=lambda x: (x["vcpus"], x["memory_gib"], x["sku"]))
    return skus


def _oracle_adb_skus(source: str) -> List[Dict[str, Any]]:
    skus: List[Dict[str, Any]] = []
    for ecpu in _ORACLE_ADB_ECPU_STEPS:
        # Autonomous Database Serverless allocates ~2 GiB RAM per ECPU (minimum 8 GiB)
        skus.append({
            "target": TARGET_ORACLE_PAAS,
            "sku": f"ADB-S_{ecpu}ECPU",
            "tier": "Autonomous Database Serverless",
            "family": "Oracle Database@Azure (ECPU)",
            "vcpus": ecpu,
            "memory_gib": float(max(8, ecpu * 2)),
            "max_iops": min(200000, ecpu * 2500),
            "max_storage_gib": 393216,  # up to 384 TB
            "ha_supported": True,
            "zone_redundant": True,
            "source": source,
            "meta": {"ecpus": ecpu, "deployment": "autonomous_serverless", "has_iops_slider": False},
        })
    return skus


def _build_oracle_paas_from_public() -> List[Dict[str, Any]]:
    from core.azure_pricing import fetch_oracle_public_prices

    # Touch the public Oracle Pricelist API to confirm live connectivity & warm cache
    fetch_oracle_public_prices()
    skus = _oracle_adb_skus("retail_api")
    for name, tier, family, min_e, max_e, ram, sto, iops in _ORACLE_EXADATA_SHAPES:
        skus.append({
            "target": TARGET_ORACLE_PAAS,
            "sku": name,
            "tier": tier,
            "family": family,
            "vcpus": min_e,
            "memory_gib": ram,
            "max_iops": iops,
            "max_storage_gib": sto,
            "ha_supported": True,
            "zone_redundant": True,
            "source": "retail_api",
            "meta": {"ecpus": min_e, "max_ecpus": max_e, "deployment": "exadata"},
        })
    return skus


# ---------------- BUILT-IN OFFLINE FALLBACKS ----------------

def _fallback_catalog(target: str, region: str = "") -> List[Dict[str, Any]]:
    region_has_az = region.lower() not in NON_AZ_REGIONS if region else True
    if target == TARGET_POSTGRESQL:
        from core.azure_recommender import SKU_CATALOG, VM_IOPS_CAP
        return [
            {
                "target": TARGET_POSTGRESQL,
                "sku": s["sku"],
                "tier": s["tier"],
                "family": s["family"],
                "vcpus": s["vcpus"],
                "memory_gib": float(s["memory_gib"]),
                "max_iops": VM_IOPS_CAP.get(s["sku"]),
                "max_storage_gib": 65536,
                "ha_supported": s["tier"] != "Burstable",
                "zone_redundant": s["tier"] != "Burstable" and region_has_az,
                "source": "fallback",
                "meta": {"storage_type": "Premium SSD" if s["tier"] == "Burstable" else "Premium SSD v2"},
            }
            for s in SKU_CATALOG
        ]
    if target == TARGET_SQL_DB:
        return _build_sql_db_skus(region, "fallback")
    if target == TARGET_SQL_MI:
        out: List[Dict[str, Any]] = []
        for tier, tcode in (("General Purpose", "GP"), ("Business Critical", "BC")):
            for fam_code, fam in _SQL_MI_FAMILIES.items():
                for vc in fam["vcores"]:
                    meta_obj: Dict[str, Any] = {
                        "hardware_family": fam_code,
                        "has_iops_slider": tier == "General Purpose",
                        "flexible_memory": fam_code == "PremiumSeries",
                    }
                    if fam_code == "PremiumSeries":
                        meta_obj["ram_max_gib"] = round(vc * fam["ram_max_per_vcore"], 1)
                    out.append({
                        "target": TARGET_SQL_MI,
                        "sku": f"{tcode}_{fam_code}_{vc}",
                        "tier": tier,
                        "family": fam["label"],
                        "vcpus": vc,
                        "memory_gib": round(vc * fam["ram_per_vcore"], 1),
                        "max_iops": vc * fam["iops_per_vcore_bc"] if tier == "Business Critical" else min(80000, vc * 1600),
                        "max_storage_gib": _sql_mi_max_storage(fam_code, tier, vc),
                        "ha_supported": True,
                        "zone_redundant": region_has_az,
                        "source": "fallback",
                        "meta": meta_obj,
                    })
        return out
    if target == TARGET_ORACLE_VM:
        defaults = [
            ("Standard_D4ds_v5", "General Purpose", "Dds_v5", 4, 4, 16.0, 6400),
            ("Standard_D8ds_v5", "General Purpose", "Dds_v5", 8, 8, 32.0, 12800),
            ("Standard_E4ds_v5", "Memory Optimized", "Eds_v5", 4, 4, 32.0, 6400),
            ("Standard_E8-4ds_v5", "Memory Optimized (Constrained)", "Eds_v5", 4, 8, 64.0, 12800),
            ("Standard_E8ds_v5", "Memory Optimized", "Eds_v5", 8, 8, 64.0, 12800),
            ("Standard_E16-4ds_v5", "Memory Optimized (Constrained)", "Eds_v5", 4, 16, 128.0, 25600),
            ("Standard_E16-8ds_v5", "Memory Optimized (Constrained)", "Eds_v5", 8, 16, 128.0, 25600),
            ("Standard_E16ds_v5", "Memory Optimized", "Eds_v5", 16, 16, 128.0, 25600),
            ("Standard_E32-8bds_v5", "Memory Optimized (Constrained)", "Ebds_v5", 8, 32, 256.0, 140000),
            ("Standard_E32-16bds_v5", "Memory Optimized (Constrained)", "Ebds_v5", 16, 32, 256.0, 140000),
            ("Standard_E32bds_v5", "Memory Optimized", "Ebds_v5", 32, 32, 256.0, 140000),
            ("Standard_E64-16bds_v5", "Memory Optimized (Constrained)", "Ebds_v5", 16, 64, 512.0, 230000),
            ("Standard_E64bds_v5", "Memory Optimized", "Ebds_v5", 64, 64, 512.0, 230000),
            ("Standard_M8ms", "Memory Optimized", "M-series", 8, 8, 218.75, 5000),
            ("Standard_M16ms", "Memory Optimized", "M-series", 16, 16, 437.5, 10000),
            ("Standard_M32ls", "Memory Optimized", "M-series", 32, 32, 512.0, 20000),
            ("Standard_M64ms", "Memory Optimized", "M-series", 64, 64, 1750.0, 40000),
        ]
        return [
            {
                "target": TARGET_ORACLE_VM,
                "sku": sku,
                "tier": tier,
                "family": fam,
                "vcpus": active,
                "memory_gib": mem,
                "max_iops": iops,
                "max_storage_gib": 65536,
                "ha_supported": True,
                "zone_redundant": True,
                "source": "fallback",
                "meta": {"total_vcpus": total, "constrained_core": active < total, "oracle_vcpu_ratio": 2},
            }
            for sku, tier, fam, active, total, mem, iops in defaults
        ]
    # TARGET_ORACLE_PAAS
    skus = _oracle_adb_skus("fallback")
    for name, tier, family, min_e, max_e, ram, sto, iops in _ORACLE_EXADATA_SHAPES:
        skus.append({
            "target": TARGET_ORACLE_PAAS,
            "sku": name,
            "tier": tier,
            "family": family,
            "vcpus": min_e,
            "memory_gib": ram,
            "max_iops": iops,
            "max_storage_gib": sto,
            "ha_supported": True,
            "zone_redundant": True,
            "source": "fallback",
            "meta": {"ecpus": min_e, "max_ecpus": max_e, "deployment": "exadata"},
        })
    return skus


# ---------------- CPU ARCHITECTURE & SERIES METADATA / FILTERING ----------------

_VM_GEN_RE = re.compile(r"_v(\d+)$", re.IGNORECASE)
_AMD_SKU_RE = re.compile(r"^Standard_(?:[DE]\d+(?:-\d+)?b?a|B\d+a)", re.IGNORECASE)


def infer_cpu_meta(item: Dict[str, Any]) -> Tuple[str, str]:
    """Infers (cpu_arch, series_gen) from a normalized SKU record."""
    target = item.get("target", TARGET_POSTGRESQL)
    sku = str(item.get("sku", ""))
    family = str(item.get("family", ""))
    meta = item.get("meta") or {}

    if target in (TARGET_SQL_MI, TARGET_SQL_DB):
        fam_code = meta.get("hardware_family", "")
        if fam_code == "PremiumSeriesMemoryOptimized" or "memory" in family.lower():
            return "Intel", "Premium-series Memory-optimized"
        if fam_code == "PremiumSeries" or "premium" in family.lower():
            return "Intel", "Premium-series"
        return "Intel", "Gen5"

    if target == TARGET_ORACLE_PAAS:
        dep = meta.get("deployment", "")
        if dep == "autonomous_serverless" or sku.startswith("ADB-"):
            return "Managed", "Autonomous Serverless"
        if "x11m" in sku.lower() or "x11m" in family.lower():
            return "AMD", "Exadata X11M"
        if "x9m" in sku.lower() or "x9m" in family.lower():
            return "Intel", "Exadata X9M"
        return "Managed", family or "Oracle Database@Azure"

    # PostgreSQL & Oracle on Azure VMs
    cpu_arch = "AMD" if (_AMD_SKU_RE.match(sku) or "amd" in family.lower()) else "Intel"
    m_gen = _VM_GEN_RE.search(sku)
    if m_gen:
        series_gen = f"v{m_gen.group(1)}"
    elif item.get("tier") == "Burstable" or sku.lower().startswith("standard_b"):
        series_gen = "B-Series"
    else:
        series_gen = family or "Standard"
    return cpu_arch, series_gen


def infer_processor_name(item: Dict[str, Any], cpu_arch: str, series_gen: str) -> str:
    """Maps a normalized SKU + (cpu_arch, series_gen) to its underlying Azure processor family."""
    target = item.get("target", TARGET_POSTGRESQL)
    sku = str(item.get("sku", ""))
    if target in (TARGET_SQL_MI, TARGET_SQL_DB):
        if series_gen == "Gen5":
            return "Intel Broadwell (Standard-series Gen5)"
        if series_gen == "Premium-series":
            return "Intel Ice Lake (Premium-series · 7–12 GB/vCore)" if target == TARGET_SQL_MI else "Intel Ice Lake (Premium-series)"
        return "Intel Ice Lake (Premium-series Memory-optimized)"
    if target == TARGET_ORACLE_PAAS:
        if series_gen == "Autonomous Serverless":
            return "Managed Exadata (ECPU)"
        if series_gen == "Exadata X11M":
            return "AMD EPYC 9J14 (Exadata X11M)"
        if series_gen == "Exadata X9M":
            return "Intel Xeon Platinum 8358 (Exadata X9M)"
        return "Oracle Exadata"
    if series_gen == "B-Series" or item.get("tier") == "Burstable":
        return "Intel Xeon / AMD EPYC (Shared Burstable)"
    if cpu_arch == "AMD":
        if series_gen == "v6":
            return "AMD EPYC 9004 (Genoa)"
        return "AMD EPYC 7763v (Milan)"
    # Intel v5 / v6
    if series_gen == "v6":
        return "Intel Xeon Emerald Rapids (5th Gen)"
    if "bds" in sku.lower():
        return "Intel Xeon Platinum 8370C (Ice Lake · High Storage IOPS)"
    return "Intel Xeon Platinum 8370C (Ice Lake)"


def enrich_catalog_cpu_meta(skus: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Ensures every SKU entry has fresh `cpu_arch`, `series_gen`, and `processor` metadata."""
    out: List[Dict[str, Any]] = []
    for s in skus:
        arch = s.get("cpu_arch")
        gen = s.get("series_gen")
        if not arch or not gen:
            arch, gen = infer_cpu_meta(s)
        copy = dict(s)
        copy["cpu_arch"] = arch
        copy["series_gen"] = gen
        copy["processor"] = infer_processor_name(copy, arch, gen)
        out.append(copy)
    return out


def available_cpu_options(skus: List[Dict[str, Any]]) -> Tuple[List[str], List[str]]:
    """Returns sorted unique (cpu_architectures, series_generations) available in `skus`."""
    enriched = enrich_catalog_cpu_meta(skus)
    archs = sorted({s["cpu_arch"] for s in enriched if s.get("cpu_arch")})
    # Sort versions newest-first for v6/v5/v4, alphabetical otherwise
    gens = sorted(
        {s["series_gen"] for s in enriched if s.get("series_gen")},
        key=lambda g: (0, -int(g[1:])) if re.fullmatch(r"v\d+", g) else (1, g),
    )
    return archs, gens


def filter_catalog_by_cpu_pref(
    skus: List[Dict[str, Any]],
    cpu_arch: str = "Auto",
    series_gen: str = "Auto",
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """
    Filters `skus` by preferred CPU architecture and/or series/generation.
    Returns `(filtered_skus, fallback_note)`. If the exact combination has no matches,
    relaxes to matching one constraint or returns the full catalog with an explanatory note.
    """
    enriched = enrich_catalog_cpu_meta(skus)
    want_arch = cpu_arch and cpu_arch != "Auto"
    want_gen = series_gen and series_gen != "Auto"
    if not want_arch and not want_gen:
        return enriched, None

    matched = [
        s for s in enriched
        if (not want_arch or s["cpu_arch"] == cpu_arch)
        and (not want_gen or s["series_gen"] == series_gen)
    ]
    if matched:
        return matched, None

    # Relax: try matching series_gen alone, then cpu_arch alone
    if want_gen:
        gen_only = [s for s in enriched if s["series_gen"] == series_gen]
        if gen_only:
            return gen_only, f"No {cpu_arch} SKUs found in series '{series_gen}' for this region; showing all '{series_gen}' SKUs."
    if want_arch:
        arch_only = [s for s in enriched if s["cpu_arch"] == cpu_arch]
        if arch_only:
            return arch_only, f"No {cpu_arch} SKUs found in series '{series_gen}' for this region; showing all {cpu_arch} SKUs."

    prefs = " / ".join(p for p in (cpu_arch if want_arch else "", series_gen if want_gen else "") if p)
    return enriched, f"Preferred CPU/series ({prefs}) is not available in this region; using all regional SKUs."


# ---------------- PUBLIC ENTRYPOINT ----------------

def load_catalog(
    target: str,
    region: str,
    auth_state: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
) -> Tuple[List[Dict[str, Any]], str]:
    """
    Loads the regional SKU catalog for `target`.
    Returns `(skus, source)` where `source` is 'arm', 'retail_api', or 'fallback'.
    """
    # 1. Authenticated ARM Capabilities API (when signed in)
    if auth_state and auth_state.get("subscription_id"):
        arm_cache = _cache_path(target, region, "arm")
        if not force_refresh:
            cached = _read_cache(arm_cache)
            if cached:
                return enrich_catalog_cpu_meta(cached), "arm"
        try:
            skus = enrich_catalog_cpu_meta(_fetch_arm_catalog(target, region, auth_state))
            if skus:
                _write_cache(arm_cache, skus)
                return skus, "arm"
        except (AzureAuthError, OSError, ValueError):
            stale = _read_cache(arm_cache, allow_stale=True)
            if stale:
                return enrich_catalog_cpu_meta(stale), "arm"

    # 2. Public Pricing API discovery (zero-login fallback)
    pub_cache = _cache_path(target, region, "retail_api")
    if not force_refresh:
        cached = _read_cache(pub_cache)
        if cached:
            return enrich_catalog_cpu_meta(cached), "retail_api"
    try:
        if target == TARGET_POSTGRESQL:
            skus = _build_pg_from_retail(region)
        elif target == TARGET_SQL_DB:
            skus = _build_sql_db_from_retail(region)
        elif target == TARGET_SQL_MI:
            skus = _build_sql_mi_from_retail(region)
        elif target == TARGET_ORACLE_VM:
            skus = _build_oracle_vm_from_retail(region)
        elif target == TARGET_ORACLE_PAAS:
            skus = _build_oracle_paas_from_public()
        else:
            skus = []
        skus = enrich_catalog_cpu_meta(skus)
        if skus:
            _write_cache(pub_cache, skus)
            return skus, "retail_api"
    except Exception:
        stale = _read_cache(pub_cache, allow_stale=True)
        if stale:
            return enrich_catalog_cpu_meta(stale), "retail_api"

    # 3. Built-in offline fallback
    return enrich_catalog_cpu_meta(_fallback_catalog(target, region=region)), "fallback"
