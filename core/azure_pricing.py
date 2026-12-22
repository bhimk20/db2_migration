"""
Azure Database for PostgreSQL Flexible Server pricing from the public Azure Retail Prices API
(https://prices.azure.com/api/retail/prices, no sign-in). No Streamlit.

`fetch_prices` downloads one region's rates (cached on disk for 24 h, stale copy used when offline),
`parse_prices` reduces them to the few meters the recommender needs, `estimate_cost` prices one
`recommend_azure_postgresql` result.

Priced: compute, Premium SSD v2 storage, paid extra IOPS, zone-redundant HA (standby billed like the primary),
internet egress (tiered, first 100 GB/month free).
Not priced: backup storage (planned), throughput above the free level. Hybrid Benefit does not apply to PostgreSQL.
"""

import json
import re
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from core.path_manager import APP_DIR

API_URL = "https://prices.azure.com/api/retail/prices"
ORACLE_PRICELIST_URL = "https://apexapps.oracle.com/pls/apex/cetools/api/v1/products/"
SERVICE = "Azure Database for PostgreSQL"
SERVICE_SQL_DB = "SQL Database"
SERVICE_SQL_MI = "SQL Managed Instance"
SERVICE_VM = "Virtual Machines"
SERVICE_STORAGE = "Storage"
BANDWIDTH = "Bandwidth"
CURRENCY = "CAD"
CACHE_DIR = APP_DIR / "pricing"
CACHE_TTL_S = 24 * 3600
HOURS_PER_MONTH = 730

MODELS = {"Pay-as-you-go": "payg", "1-year reserved": "1y", "3-year reserved": "3y"}
_TERM_MONTHS = {"1y": 12, "3y": 36}
_TERM_NAME = {"1 Year": "1y", "3 Years": "3y"}

REGIONS = ["canadacentral", "canadaeast", "eastus", "eastus2", "centralus", "westus2", "westus3",
           "northeurope", "westeurope", "uksouth", "francecentral", "germanywestcentral",
           "australiaeast", "japaneast", "southeastasia", "centralindia", "brazilsouth"]

_COMPUTE_ARM = re.compile(r"Flexible_Server_(?:General_Purpose|Memory_Optimized)_([A-Za-z0-9]+?)_?Series_Compute(?:_(?:1_)?vCore)?$")
_SKU_FAMILY = re.compile(r"^Standard_([DE])\d+(a?)(d?)s_v(\d+)$")


class PricingError(RuntimeError):
    pass


def family_key(sku: str) -> str:
    """Price-table key of a SKU: 'Ddsv5' / 'Dadsv5' / 'Dsv6' / 'Dasv6' / 'Edsv5' for vCore-priced series, 'b2ms' for Burstable."""
    m = _SKU_FAMILY.match(sku)
    if m:
        return f"{m.group(1)}{m.group(2)}{m.group(3)}sv{m.group(4)}"
    return sku.replace("Standard_", "").lower()


def _get(url: str) -> Dict[str, Any]:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "db2-migration-sizing"})
    with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 - fixed https endpoint
        return json.load(resp)


def fetch_prices(region: str, currency: str = CURRENCY, service: str = SERVICE) -> List[Dict[str, Any]]:
    """Raw price items of one service in one region. Disk cache of 24 h; on network failure a stale cache is used."""
    if not re.fullmatch(r"[a-z0-9]+", region):
        raise PricingError(f"Invalid region: {region!r}")
    suffix = "" if service == SERVICE else f"_{service.lower()}"
    path = CACHE_DIR / f"{region}_{currency}{suffix}.json"
    if path.exists() and time.time() - path.stat().st_mtime < CACHE_TTL_S:
        return json.loads(path.read_text(encoding="utf-8"))
    flt = f"serviceName eq '{service}' and armRegionName eq '{region}'"
    url = f"{API_URL}?" + urllib.parse.urlencode({"currencyCode": f"'{currency}'", "$filter": flt},
                                                 quote_via=urllib.parse.quote)
    items: List[Dict[str, Any]] = []
    try:
        for _ in range(20):   # page guard
            page = _get(url)
            items += page.get("Items", [])
            url = page.get("NextPageLink") or ""
            if not url:
                break
    except (OSError, ValueError) as exc:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        raise PricingError(f"Could not reach the Azure price list: {exc}") from exc
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items), encoding="utf-8")
    return items


def parse_prices(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """{'compute': {family: {'payg'|'1y'|'3y': rate}}, 'burstable': {sku: hourly}, 'storage_gib': x, 'iops': x}.
    Compute rates are per vCore-hour (pay-as-you-go) or the whole-term price per vCore (reserved)."""
    out: Dict[str, Any] = {"compute": {}, "burstable": {}, "storage_gib": None, "iops": None, "egress": []}
    for it in items:
        price, product, meter = float(it.get("retailPrice") or 0), it.get("productName", ""), it.get("meterName", "")
        kind = it.get("type")
        m = _COMPUTE_ARM.search(it.get("armSkuName", ""))
        if (kind == "Consumption" and product.startswith("Bandwidth - Routing Preference: Internet")
                and meter == "Standard Data Transfer Out"):
            out["egress"].append((float(it.get("tierMinimumUnits") or 0), price))
        elif m and it.get("skuName") in ("vCore", "1 vCore"):
            term = "payg" if kind == "Consumption" else _TERM_NAME.get(it.get("reservationTerm", ""))
            if term and price > 0:
                out["compute"].setdefault(m.group(1), {})[term] = price
        elif kind == "Consumption" and "Burstable BS Series Compute" in product and "Flexible" in product:
            name = meter.replace(" vCore", "").strip().lower()
            if name.startswith("b") and price > 0:
                out["burstable"][name] = price
        elif kind == "Consumption" and "Flex Server Storage" in product:
            if meter.startswith("Premium SSD v2 Storage"):
                out["storage_gib"] = price
            elif meter.startswith("Premium SSD v2 IOPS"):
                out["iops"] = price
    out["egress"].sort()
    return out


def egress_cost(gb: float, tiers: List[tuple]) -> float:
    """Monthly internet egress cost. tiers = [(tier start GB, price per GB)] ascending; the first tier is free."""
    total = 0.0
    for i, (start, price) in enumerate(tiers):
        end = tiers[i + 1][0] if i + 1 < len(tiers) else float("inf")
        if gb > start:
            total += (min(gb, end) - start) * price
    return total


def estimate_cost(rec: Dict[str, Any], prices: Dict[str, Any], model: str = "payg", egress_gb: float = 0.0) -> Dict[str, Any]:
    """Monthly / annual cost of one recommendation. `model` is 'payg', '1y' or '3y'.
    `egress_gb` = outbound internet data per month. Falls back to pay-as-you-go (with a note) where the region has no such reservation. Raises PricingError
    when the region has no rate for the SKU."""
    sku = rec["recommended_sku"]
    key, vcores = family_key(sku["sku"]), sku["vcpus"]
    notes: List[str] = []
    if key in prices["burstable"]:
        payg_hr, used = prices["burstable"][key], "payg"
        if model != "payg":
            notes.append("Burstable has no reservations: priced pay-as-you-go.")
        compute = payg_compute = payg_hr * HOURS_PER_MONTH
    else:
        rates = prices["compute"].get(key)
        if not rates or "payg" not in rates:
            raise PricingError(f"No price for {sku['sku']} in this region")
        used = model if model in rates else "payg"
        if used != model:
            notes.append(f"No {MODELS_REV[model]} price for {sku['sku']} here: priced pay-as-you-go.")
        compute = vcores * (rates["payg"] * HOURS_PER_MONTH if used == "payg" else rates[used] / _TERM_MONTHS[used])
        payg_compute = vcores * rates["payg"] * HOURS_PER_MONTH
    if prices["storage_gib"] is None:
        raise PricingError("No storage price in this region")
    storage = rec["target_storage_gib"] * prices["storage_gib"]
    iops = (rec.get("extra_iops_to_buy") or 0) * (prices["iops"] or 0)
    ha = 2 if rec.get("ha_enabled") else 1
    egress = egress_cost(egress_gb, prices.get("egress") or []) if egress_gb > 0 else 0.0
    monthly = (compute + storage + iops) * ha + egress
    payg_monthly = (payg_compute + storage + iops) * ha + egress
    if ha == 2:
        notes.append("Zone-redundant HA: compute, storage and IOPS are billed twice (primary + standby).")
    return {"model": used, "compute": compute * ha, "storage": storage * ha, "iops": iops * ha, "egress": egress, "ha_multiplier": ha,
            "monthly": monthly, "annual": monthly * 12, "payg_monthly": payg_monthly,
            "savings_pct": (1 - monthly / payg_monthly) * 100 if payg_monthly else 0.0, "notes": notes}


MODELS_REV = {v: k for k, v in MODELS.items()}


def load_prices(region: str) -> Dict[str, Any]:
    """Parsed prices of one region (fetch_prices + parse_prices)."""
    return parse_prices(fetch_prices(region))


# ---------------- MULTI-TARGET PRICING (SQL MI, ORACLE DATABASE@AZURE, ORACLE ON AZURE VMs) ----------------

def _fetch_filtered_retail(cache_name: str, flt: str, currency: str = CURRENCY, max_pages: int = 20) -> List[Dict[str, Any]]:
    path = CACHE_DIR / f"{cache_name}_{currency}.json"
    if path.exists() and time.time() - path.stat().st_mtime < CACHE_TTL_S:
        return json.loads(path.read_text(encoding="utf-8"))
    url = f"{API_URL}?" + urllib.parse.urlencode({"currencyCode": f"'{currency}'", "$filter": flt},
                                                 quote_via=urllib.parse.quote)
    items: List[Dict[str, Any]] = []
    try:
        for _ in range(max_pages):
            page = _get(url)
            items += page.get("Items", [])
            url = page.get("NextPageLink") or ""
            if not url:
                break
    except (OSError, ValueError) as exc:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        raise PricingError(f"Could not reach the Azure price list: {exc}") from exc
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items), encoding="utf-8")
    return items


def fetch_sql_mi_prices(region: str, currency: str = CURRENCY) -> List[Dict[str, Any]]:
    """Fetches regional SQL MI meters plus the Global SQL MI License meters."""
    regional = fetch_prices(region, currency=currency, service=SERVICE_SQL_MI)
    lic_flt = f"serviceName eq '{SERVICE_SQL_MI}' and armRegionName eq 'Global' and contains(productName,'SQL License')"
    try:
        global_lic = _fetch_filtered_retail("global_sql_mi_license", lic_flt, currency=currency, max_pages=2)
    except PricingError:
        global_lic = []
    return regional + global_lic


_SQL_MI_VCORE_SKU_RE = re.compile(r"^(\d+)\s+vCore(?:\s+Zone\s+Redundancy)?$", re.IGNORECASE)


def parse_sql_mi_prices(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Parses SQL Managed Instance meters into compute, ZR compute, license, storage, IOPS, and addl_memory tables."""
    out: Dict[str, Any] = {
        "compute": {},
        "zr_compute": {},
        "license": {},
        "storage_gib": {},
        "zr_storage_gib": {},
        "iops": None,
        "addl_memory": {},
    }
    for it in items:
        price = float(it.get("retailPrice") or 0)
        if price <= 0:
            continue
        product = it.get("productName", "")
        meter = it.get("meterName", "")
        sku_name = it.get("skuName", "")
        kind = it.get("type", "")
        low_p, low_m, low_s = product.lower(), meter.lower(), sku_name.lower()
        if "managed instance" not in low_p:
            continue
        tier = "Business Critical" if "business critical" in low_p else ("General Purpose" if "general purpose" in low_p else "")
        if not tier:
            continue

        if kind == "Consumption" and "sql license" in low_p and "vcore" in low_m:
            # Prefer Global license meter (or any matching meter when mocked without armRegionName)
            if (it.get("armRegionName") or "Global") == "Global" or tier not in out["license"]:
                out["license"][tier] = price
        elif kind == "Consumption" and (
            "addl memory" in low_m or "additional memory" in low_m
            or "addl memory" in low_s or "additional memory" in low_s
        ):
            if "zone redundancy" not in low_m and "zone redundancy" not in low_s:
                out["addl_memory"][tier] = price
        elif kind == "Consumption" and "storage" in low_p:
            if "additional iops" in low_m:
                out["iops"] = price
            elif "data stored" in low_m and "backup" not in low_m:
                if "zone redundancy" in low_m or "zone redundancy" in low_s:
                    out["zr_storage_gib"][tier] = price
                else:
                    out["storage_gib"][tier] = price
        elif "compute" in low_p and "vcore" in low_m:
            if "memory-optimized" in low_p or "memory optimized" in low_p:
                fam = "PremiumSeriesMemoryOptimized"
            elif "premium-series" in low_p or "premium series" in low_p:
                fam = "PremiumSeries"
            elif "gen5" in low_p or "standard-series" in low_p:
                fam = "Gen5"
            else:
                continue

            if "zone redundancy" in low_m or "zone redundancy" in low_s:
                if kind == "Consumption":
                    m_vc = _SQL_MI_VCORE_SKU_RE.match(sku_name)
                    if m_vc:
                        n_vc = int(m_vc.group(1))
                        if n_vc > 0:
                            out["zr_compute"][(tier, fam)] = price / n_vc
                    elif low_s == "vcore zr zone redundancy" and (tier, fam) not in out["zr_compute"]:
                        out["zr_compute"][(tier, fam)] = price
                continue

            # Only accept per-vCore meters (avoid 40 vCore / 80 vCore bundle meters overwriting 1-vCore rate)
            if kind == "Consumption":
                if low_s not in ("vcore", "1 vcore", ""):
                    m_vc = _SQL_MI_VCORE_SKU_RE.match(sku_name)
                    if m_vc and (tier, fam) not in out["compute"]:
                        out["compute"].setdefault((tier, fam), {})["payg"] = price / int(m_vc.group(1))
                    continue
                out["compute"].setdefault((tier, fam), {})["payg"] = price
            else:
                term = _TERM_NAME.get(it.get("reservationTerm", ""))
                if term and low_s in ("vcore", "1 vcore", ""):
                    out["compute"].setdefault((tier, fam), {})[term] = price
    return out


def fetch_oracle_vm_prices(region: str, currency: str = CURRENCY) -> List[Dict[str, Any]]:
    """Fetches Linux D/E-series v5/v6 VM meters + Premium SSD v2 storage meters for one region."""
    if not re.fullmatch(r"[a-z0-9]+", region):
        raise PricingError(f"Invalid region: {region!r}")
    vm_items: List[Dict[str, Any]] = []
    for prod in (
        "Virtual Machines Edsv5 Series",
        "Virtual Machines Ebdsv5 Series",
        "Virtual Machines Eadsv5 Series",
        "Virtual Machines Ddsv5 Series",
        "Virtual Machines Dadsv5 Series",
    ):
        flt = f"serviceName eq '{SERVICE_VM}' and armRegionName eq '{region}' and productName eq '{prod}'"
        vm_items.extend(_fetch_filtered_retail(f"{region}_vm_{prod.split()[2].lower()}", flt, currency, max_pages=10))
    sto_flt = f"serviceName eq '{SERVICE_STORAGE}' and armRegionName eq '{region}' and productName eq 'Azure Premium SSD v2'"
    sto_items = _fetch_filtered_retail(f"{region}_azure_ssd_v2", sto_flt, currency, max_pages=4)
    return vm_items + sto_items


def parse_vm_prices(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Parses Linux VM hourly/reserved rates and Premium SSD v2 storage/IOPS rates."""
    out: Dict[str, Any] = {"vms": {}, "storage_gib": None, "iops": None}
    for it in items:
        price = float(it.get("retailPrice") or 0)
        if price <= 0:
            continue
        product = it.get("productName", "")
        meter = it.get("meterName", "")
        sku_name = it.get("armSkuName", "")
        unit = (it.get("unitOfMeasure") or "").lower()
        kind = it.get("type", "")
        low_p, low_m = product.lower(), meter.lower()

        if "premium ssd v2" in low_p and kind == "Consumption":
            if "provisioned capacity" in low_m and "confidential" not in low_m:
                out["storage_gib"] = price * HOURS_PER_MONTH if "hour" in unit else price
            elif "iops" in low_m:
                out["iops"] = price * HOURS_PER_MONTH if "hour" in unit else price
            continue
        if "windows" in low_p or "spot" in low_m or "low priority" in low_m or not sku_name:
            continue
        term = "payg" if kind == "Consumption" else _TERM_NAME.get(it.get("reservationTerm", ""))
        if term:
            out["vms"].setdefault(sku_name, {})[term] = price
    return out


def fetch_oracle_public_prices(currency: str = CURRENCY) -> Dict[str, Any]:
    """Fetches Oracle's public Cloud Pricelist API (cached 24h; stale copy used offline)."""
    path = CACHE_DIR / f"oracle_public_{currency}.json"
    if path.exists() and time.time() - path.stat().st_mtime < CACHE_TTL_S:
        return json.loads(path.read_text(encoding="utf-8"))
    url = f"{ORACLE_PRICELIST_URL}?{urllib.parse.urlencode({'currencyCode': currency})}"
    try:
        data = _get(url)
    except (OSError, ValueError) as exc:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        raise PricingError(f"Could not reach Oracle Pricelist API: {exc}") from exc
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def parse_oracle_public_prices(payload: Dict[str, Any], currency: str = CURRENCY) -> Dict[str, Any]:
    """Extracts Autonomous Database Serverless ECPU (license-included & BYOL) and storage rates."""
    out: Dict[str, Any] = {"ecpu_li": None, "ecpu_byol": None, "storage_gib": None}
    fallback: Dict[str, Any] = {"ecpu_li": None, "ecpu_byol": None, "storage_gib": None}
    for it in payload.get("items") or []:
        part = (it.get("partNumber") or "").upper()
        name = (it.get("displayName") or "").lower()
        metric = (it.get("metricName") or "").lower()
        price = None
        for cur in it.get("currencyCodeLocalizations") or []:
            if cur.get("currencyCode") == currency:
                for p in cur.get("prices") or []:
                    if p.get("model") == "PAY_AS_YOU_GO" and float(p.get("value") or 0) > 0:
                        price = float(p["value"])
                        break
        if not price:
            continue

        # Prefer canonical Autonomous Transaction Processing Serverless part numbers
        if part == "B95702":
            out["ecpu_li"] = price
            continue
        if part == "B95704":
            out["ecpu_byol"] = price
            continue
        if part == "B95706":
            out["storage_gib"] = price if "gigabyte" in metric else (price / 1024.0)
            continue

        # Fallback by display name (excluding Dedicated, Cloud@Customer, Globally Distributed, Vector, JSON, Free)
        if "autonomous" not in name or any(x in name for x in ("dedicated", "cloud@customer", "globally distributed", "free")):
            continue
        if "transaction processing" in name and "ecpu" in metric:
            if "byol" in name:
                fallback["ecpu_byol"] = fallback["ecpu_byol"] or price
            else:
                fallback["ecpu_li"] = fallback["ecpu_li"] or price
        elif "storage" in name and "transaction processing" in name:
            if "gigabyte" in metric or "gb" in metric:
                fallback["storage_gib"] = fallback["storage_gib"] or price
            elif "terabyte" in metric or "tb" in metric:
                fallback["storage_gib"] = fallback["storage_gib"] or (price / 1024.0)
        elif "autonomous" in name and "ecpu" in metric and "vector" not in name and "json" not in name:
            if "byol" in name:
                fallback["ecpu_byol"] = fallback["ecpu_byol"] or price
            else:
                fallback["ecpu_li"] = fallback["ecpu_li"] or price
        elif "autonomous" in name and "storage" in name and ("terabyte" in metric or "tb" in metric):
            fallback["storage_gib"] = fallback["storage_gib"] or (price / 1024.0)

    for k in ("ecpu_li", "ecpu_byol", "storage_gib"):
        if out[k] is None:
            out[k] = fallback[k]
    return out


def fetch_sql_db_prices(region: str, currency: str = CURRENCY) -> List[Dict[str, Any]]:
    """Fetches Azure SQL Database vCore regional rates + Global SQL Server license rates."""
    if not re.fullmatch(r"[a-z0-9]+", region):
        raise PricingError(f"Invalid region: {region!r}")
    reg_items = _fetch_filtered_retail(
        f"{region}_sql_db",
        f"serviceName eq '{SERVICE_SQL_DB}' and armRegionName eq '{region}'",
        currency,
        max_pages=16,
    )
    lic_items = _fetch_filtered_retail(
        "global_sql_db_license",
        f"serviceName eq '{SERVICE_SQL_DB}' and armRegionName eq 'Global'",
        currency,
        max_pages=6,
    )
    return reg_items + lic_items


def parse_sql_db_prices(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Parses Azure SQL Database Single/Elastic Pool vCore compute, ZR, SQL license, and storage rates."""
    out: Dict[str, Any] = {
        "compute": {}, "zr_compute": {}, "license": {},
        "storage_gib": {}, "zr_storage_gib": {},
    }
    for it in items:
        price = float(it.get("retailPrice") or 0)
        if price <= 0:
            continue
        product = it.get("productName", "")
        sku_name = it.get("skuName", "")
        meter = it.get("meterName", "")
        kind = it.get("type", "")
        low_p, low_m, low_s = product.lower(), meter.lower(), sku_name.lower()

        if "single" not in low_p or "serverless" in low_p or "backup" in low_p or "ltr" in low_p or "pitr" in low_p:
            continue

        if "business critical" in low_p:
            tier = "Business Critical"
        elif "hyperscale" in low_p:
            tier = "Hyperscale"
        elif "general purpose" in low_p:
            tier = "General Purpose"
        else:
            continue

        if "sql license" in low_p or "license" in low_m:
            if kind == "Consumption" and low_s in ("vcore", "1 vcore"):
                out["license"][tier] = price
            continue

        if "storage" in low_p and kind == "Consumption":
            if "data stored" in low_m and "free" not in low_m and "backup" not in low_m:
                if "zone redundancy" in low_m or "zone redundancy" in low_s:
                    out["zr_storage_gib"][tier] = price
                else:
                    out["storage_gib"][tier] = price
            continue

        if "memory optimized" in low_p:
            fam = "PremiumSeriesMemoryOptimized"
        elif "premium series" in low_p:
            fam = "PremiumSeries"
        elif "gen5" in low_p:
            fam = "Gen5"
        else:
            continue

        if "zone redundancy" in low_m or "zone redundancy" in low_s:
            if kind == "Consumption" and low_s in ("1 vcore zone redundancy", "vcore zone redundancy", "1 vcore"):
                out["zr_compute"][(tier, fam)] = price
            continue

        if kind == "Consumption" and low_m == "vcore" and low_s in ("1 vcore", "vcore"):
            out["compute"].setdefault((tier, fam), {})["payg"] = price
        elif kind == "Reservation" and low_m == "vcore":
            term = _TERM_NAME.get(it.get("reservationTerm", ""))
            if term:
                out["compute"].setdefault((tier, fam), {})[term] = price

    return out


def load_target_prices(target: str, region: str, currency: str = CURRENCY) -> Dict[str, Any]:
    """Loads parsed pricing table for any supported target."""
    if target == "postgresql":
        return parse_prices(fetch_prices(region, currency=currency))
    if target == "sql_db":
        return parse_sql_db_prices(fetch_sql_db_prices(region, currency=currency))
    if target == "sql_mi":
        return parse_sql_mi_prices(fetch_sql_mi_prices(region, currency=currency))
    if target == "oracle_vm":
        return parse_vm_prices(fetch_oracle_vm_prices(region, currency=currency))
    if target == "oracle_db_azure":
        return parse_oracle_public_prices(fetch_oracle_public_prices(currency=currency), currency=currency)
    raise PricingError(f"Unsupported pricing target: {target!r}")


def estimate_target_cost(
    target: str,
    rec: Dict[str, Any],
    prices: Dict[str, Any],
    model: str = "payg",
    egress_gb: float = 0.0,
    ahb: bool = False,
    oracle_byol: bool = False,
    sql_license_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Unified monthly/annual cost estimator across all targets."""
    if target == "postgresql":
        return estimate_cost(rec, prices, model=model, egress_gb=egress_gb)

    sku = rec["recommended_sku"]
    vcores = sku["vcpus"]
    ha_enabled = bool(rec.get("ha_enabled"))
    notes: List[str] = []

    if target == "sql_db":
        tier = sku["tier"]
        fam = (sku.get("meta") or {}).get("hardware_family", "Gen5")
        rates = (prices.get("compute") or {}).get((tier, fam))
        if not rates or "payg" not in rates:
            raise PricingError(f"No Azure SQL Database compute price for {tier} ({fam}) in this region")
        used = model if model in rates else "payg"
        if used != model:
            notes.append(f"No {MODELS_REV[model]} price for {sku['sku']} here: priced pay-as-you-go.")
        compute = vcores * (rates["payg"] * HOURS_PER_MONTH if used == "payg" else rates[used] / _TERM_MONTHS[used])
        payg_compute = vcores * rates["payg"] * HOURS_PER_MONTH

        zr_rate = (prices.get("zr_compute") or {}).get((tier, fam))
        if ha_enabled:
            if zr_rate:
                zr_compute = vcores * float(zr_rate) * HOURS_PER_MONTH
                notes.append("Zone-redundant HA uplift applied to compute and storage (ZRS).")
            elif tier == "Hyperscale":
                zr_compute = compute
                notes.append("Hyperscale Zone-Redundant HA adds 1 high-availability replica (2× compute).")
            else:
                zr_compute = 0.0
                if tier == "Business Critical":
                    notes.append("Business Critical includes built-in Always On replicas (no extra ZR compute meter).")
        else:
            zr_compute = 0.0

        lic_mode = (sql_license_mode or ("ahb" if ahb else "payg")).lower()
        exclude_license = ahb or lic_mode in ("ahb", "failover_rights")
        lic_rate = 0.0 if exclude_license else float((prices.get("license") or {}).get(tier) or 0.0)
        lic_monthly = vcores * lic_rate * HOURS_PER_MONTH
        if lic_mode == "failover_rights":
            notes.append("Hybrid Failover Rights applied: SQL Server license cost excluded.")
        elif exclude_license:
            notes.append("Azure Hybrid Benefit applied: SQL Server license cost excluded.")
        elif lic_monthly > 0:
            notes.append("Includes SQL Server license (enable Azure Hybrid Benefit if you bring existing licenses).")

        base_sto_rate = float((prices.get("storage_gib") or {}).get(tier) or 0.18)
        if ha_enabled and tier == "General Purpose":
            sto_rate = float((prices.get("zr_storage_gib") or {}).get(tier) or (base_sto_rate * 2.0))
        else:
            sto_rate = base_sto_rate
        storage = rec["target_storage_gib"] * sto_rate

        compute_only = compute + zr_compute
        total_compute = compute_only + lic_monthly
        payg_total_compute = payg_compute + (payg_compute if (ha_enabled and tier == "Hyperscale" and not zr_rate) else zr_compute) + lic_monthly
        monthly = total_compute + storage
        payg_monthly = payg_total_compute + storage
        full_lic_rate = float((prices.get("license") or {}).get(tier) or 0.0)
        ahb_savings = (vcores * full_lic_rate * HOURS_PER_MONTH) if exclude_license else 0.0
        return {
            "model": used, "compute": total_compute, "compute_only": compute_only,
            "license": lic_monthly, "storage": storage, "iops": 0.0,
            "egress": 0.0, "ha_multiplier": 1, "monthly": monthly, "annual": monthly * 12,
            "payg_monthly": payg_monthly,
            "savings_pct": (1 - monthly / payg_monthly) * 100 if payg_monthly else 0.0,
            "notes": notes,
            "details": {
                "compute_unit_rate": (compute / vcores) if vcores else 0.0,
                "zr_compute": zr_compute,
                "storage_unit_rate": sto_rate,
                "iops_unit_rate": 0.0,
                "free_storage_gb": 0,
                "free_storage_credit": 0.0,
                "free_iops": int(rec.get("effective_iops") or 0),
                "free_iops_credit": 0.0,
                "ahb_savings": ahb_savings,
                "reserved_savings": max(0.0, payg_monthly - monthly),
            },
        }

    if target == "sql_mi":
        tier = sku["tier"]
        fam = (sku.get("meta") or {}).get("hardware_family", "Gen5")
        rates = (prices.get("compute") or {}).get((tier, fam))
        if not rates or "payg" not in rates:
            raise PricingError(f"No SQL MI compute price for {tier} ({fam}) in this region")
        used = model if model in rates else "payg"
        if used != model:
            notes.append(f"No {MODELS_REV[model]} price for {sku['sku']} here: priced pay-as-you-go.")
        compute = vcores * (rates["payg"] * HOURS_PER_MONTH if used == "payg" else rates[used] / _TERM_MONTHS[used])
        payg_compute = vcores * rates["payg"] * HOURS_PER_MONTH

        # Zone-Redundant compute uplift from Azure's live Zone Redundancy vCore meter (fallback: +60% GP / +60% BC)
        zr_rate = (prices.get("zr_compute") or {}).get((tier, fam))
        if ha_enabled:
            if zr_rate:
                zr_compute = vcores * float(zr_rate) * HOURS_PER_MONTH
            else:
                zr_compute = payg_compute * (0.60 if tier == "General Purpose" else 0.0)
            if zr_compute > 0:
                notes.append("Zone-redundant HA uplift applied to compute and storage (ZRS).")
        else:
            zr_compute = 0.0

        lic_mode = (sql_license_mode or ("ahb" if ahb else "payg")).lower()
        exclude_license = ahb or lic_mode in ("ahb", "failover_rights")
        lic_rate = 0.0 if exclude_license else float((prices.get("license") or {}).get(tier) or 0.0)
        lic_monthly = vcores * lic_rate * HOURS_PER_MONTH
        if lic_mode == "failover_rights":
            notes.append("Hybrid Failover Rights applied: SQL Server license cost excluded.")
        elif exclude_license:
            notes.append("Azure Hybrid Benefit applied: SQL Server license cost excluded.")
        elif lic_monthly > 0:
            notes.append("Includes SQL Server license (enable Azure Hybrid Benefit if you bring existing licenses).")

        # Flexible extra memory on Premium-series above 7 GB/vCore
        extra_mem_gib = float(rec.get("extra_memory_gib") or 0.0)
        extra_mem_cost = 0.0
        if fam == "PremiumSeries" and extra_mem_gib > 0:
            default_mem_rate = 0.0364 if tier == "Business Critical" else 0.0182
            addl_mem_rate = float((prices.get("addl_memory") or {}).get(tier) or default_mem_rate)
            extra_mem_cost = extra_mem_gib * addl_mem_rate * HOURS_PER_MONTH
            notes.append(f"Premium-series extra memory: +{extra_mem_gib:g} GB above 7 GB/vCore included in compute.")

        # Storage: first 32 GB included free; Zone-Redundant HA uses ZRS storage (2x LRS)
        base_sto_rate = float((prices.get("storage_gib") or {}).get(tier) or 0.18)
        if ha_enabled:
            sto_rate = float((prices.get("zr_storage_gib") or {}).get(tier) or (base_sto_rate * 2.0))
        else:
            sto_rate = base_sto_rate
        billable_gb = max(0, rec["target_storage_gib"] - 32)
        storage = billable_gb * sto_rate

        # Next-gen GP provisioned IOPS: 3 IOPS/GB included free (min 300), extra IOPS billed at Additional IOPS meter
        # Business Critical uses local NVMe SSD (4,000 IOPS/vCore) and never charges extra IOPS
        iops_cost = 0.0
        iops_rate_val = float(prices.get("iops") or 0.0)
        included_iops = max(300, 3 * rec["target_storage_gib"]) if tier == "General Purpose" else int(rec.get("effective_iops") or 0)
        if tier == "General Purpose" and iops_rate_val > 0:
            extra_iops = rec.get("extra_iops_to_buy")
            if extra_iops is None:
                extra_iops = max(0, int(rec.get("effective_iops") or 0) - included_iops)
            if extra_iops > 0:
                iops_cost = extra_iops * iops_rate_val
                notes.append(f"Next-gen GP IOPS: {included_iops:,} free (3/GB) + {extra_iops:,} paid extra IOPS.")

        total_compute = compute + zr_compute + lic_monthly + extra_mem_cost
        payg_total_compute = payg_compute + zr_compute + lic_monthly + extra_mem_cost
        monthly = total_compute + storage + iops_cost
        payg_monthly = payg_total_compute + storage + iops_cost
        full_lic_rate = float((prices.get("license") or {}).get(tier) or 0.0)
        ahb_savings = (vcores * full_lic_rate * HOURS_PER_MONTH) if exclude_license else 0.0
        free_sto_gb = min(32, rec["target_storage_gib"])
        return {
            "model": used, "compute": total_compute, "compute_only": compute + zr_compute + extra_mem_cost,
            "license": lic_monthly, "storage": storage, "iops": iops_cost,
            "egress": 0.0, "ha_multiplier": 1, "monthly": monthly, "annual": monthly * 12,
            "payg_monthly": payg_monthly,
            "savings_pct": (1 - monthly / payg_monthly) * 100 if payg_monthly else 0.0,
            "notes": notes,
            "details": {
                "compute_unit_rate": (compute / vcores) if vcores else 0.0,
                "zr_compute": zr_compute,
                "extra_mem_cost": extra_mem_cost,
                "storage_unit_rate": sto_rate,
                "iops_unit_rate": iops_rate_val if tier == "General Purpose" else 0.0,
                "free_storage_gb": free_sto_gb,
                "free_storage_credit": free_sto_gb * sto_rate,
                "free_iops": included_iops if tier == "General Purpose" else 0,
                "free_iops_credit": (included_iops * iops_rate_val) if (tier == "General Purpose" and iops_rate_val > 0) else 0.0,
                "ahb_savings": ahb_savings,
                "reserved_savings": max(0.0, payg_monthly - monthly),
            },
        }

    if target == "oracle_vm":
        vms = prices.get("vms") or {}
        rates = vms.get(sku["sku"])
        if not rates:
            # Constrained-core Azure VMs (e.g. Standard_E16-4bds_v5) are billed at the parent VM rate (Standard_E16bds_v5)
            parent_sku = re.sub(r"-\d+", "", sku["sku"])
            rates = vms.get(parent_sku)
        if not rates or "payg" not in rates:
            raise PricingError(f"No Azure VM price for {sku['sku']} in this region")
        used = model if model in rates else "payg"
        if used != model:
            notes.append(f"No {MODELS_REV[model]} price for {sku['sku']} here: priced pay-as-you-go.")
        compute = rates["payg"] * HOURS_PER_MONTH if used == "payg" else rates[used] / _TERM_MONTHS[used]
        payg_compute = rates["payg"] * HOURS_PER_MONTH
        sto_rate = float(prices.get("storage_gib") or 0.11)
        iops_rate = float(prices.get("iops") or 0.0068)
        storage = rec["target_storage_gib"] * sto_rate
        iops = (rec.get("extra_iops_to_buy") or 0) * iops_rate
        ha = 2 if ha_enabled else 1
        if ha == 2:
            notes.append("Oracle Data Guard HA: compute, storage, and extra IOPS are billed for 2 VMs.")
        notes.append("Azure infrastructure cost only; Oracle Database software licenses are billed separately (BYOL).")
        monthly = (compute + storage + iops) * ha
        payg_monthly = (payg_compute + storage + iops) * ha
        return {
            "model": used, "compute": compute * ha, "storage": storage * ha, "iops": iops * ha,
            "egress": 0.0, "ha_multiplier": ha, "monthly": monthly, "annual": monthly * 12,
            "payg_monthly": payg_monthly,
            "savings_pct": (1 - monthly / payg_monthly) * 100 if payg_monthly else 0.0,
            "notes": notes,
            "details": {
                "compute_unit_rate": compute,
                "zr_compute": compute if ha == 2 else 0.0,
                "storage_unit_rate": sto_rate,
                "iops_unit_rate": iops_rate,
                "free_storage_gb": 0,
                "free_storage_credit": 0.0,
                "free_iops": 3000,
                "free_iops_credit": 3000 * iops_rate * ha,
                "ahb_savings": 0.0,
                "reserved_savings": max(0.0, payg_monthly - monthly),
            },
        }

    if target == "oracle_db_azure":
        ecpu_rate = prices.get("ecpu_byol") if oracle_byol else prices.get("ecpu_li")
        if not ecpu_rate:
            raise PricingError("No Oracle Database@Azure ECPU rate found in Oracle Pricelist API.")
        sto_rate = float(prices.get("storage_gib") or (118.40 / 1024.0))
        used = "payg"
        if model != "payg":
            notes.append("Oracle Database@Azure is priced at OCI pay-as-you-go list parity here (commitments vary by contract).")
        compute = vcores * float(ecpu_rate) * HOURS_PER_MONTH
        storage = rec["target_storage_gib"] * sto_rate
        ha = 2 if ha_enabled else 1
        if ha == 2:
            notes.append("Autonomous Data Guard standby doubles compute and storage.")
        notes.append("BYOL license rate applied." if oracle_byol else "Oracle License Included rate applied.")
        monthly = (compute + storage) * ha
        li_rate = float(prices.get("ecpu_li") or ecpu_rate)
        byol_savings = max(0.0, (li_rate - float(ecpu_rate)) * vcores * HOURS_PER_MONTH * ha) if oracle_byol else 0.0
        return {
            "model": used, "compute": compute * ha, "storage": storage * ha, "iops": 0.0,
            "egress": 0.0, "ha_multiplier": ha, "monthly": monthly, "annual": monthly * 12,
            "payg_monthly": monthly, "savings_pct": 0.0, "notes": notes,
            "details": {
                "compute_unit_rate": float(ecpu_rate) * HOURS_PER_MONTH,
                "zr_compute": compute if ha == 2 else 0.0,
                "storage_unit_rate": sto_rate,
                "iops_unit_rate": 0.0,
                "free_storage_gb": 0,
                "free_storage_credit": 0.0,
                "free_iops": 0,
                "free_iops_credit": 0.0,
                "ahb_savings": byol_savings,
                "reserved_savings": 0.0,
            },
        }

    raise PricingError(f"Unsupported pricing target: {target!r}")
