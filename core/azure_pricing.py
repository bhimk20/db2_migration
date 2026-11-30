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
from typing import Any, Dict, List

from core.path_manager import APP_DIR

API_URL = "https://prices.azure.com/api/retail/prices"
SERVICE = "Azure Database for PostgreSQL"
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

_COMPUTE_ARM = re.compile(r"Flexible_Server_(?:General_Purpose|Memory_Optimized)_(\w+?)Series_Compute_vCore$")
_SKU_FAMILY = re.compile(r"^Standard_([DE])\d+ds_v(\d+)$")


class PricingError(RuntimeError):
    pass


def family_key(sku: str) -> str:
    """Price-table key of a SKU: 'Ddsv5' / 'Edsv5' for the vCore-priced series, 'b2ms' for a Burstable SKU."""
    m = _SKU_FAMILY.match(sku)
    if m:
        return f"{m.group(1)}dsv{m.group(2)}"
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
        elif m and it.get("skuName") == "vCore":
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
    prices = parse_prices(fetch_prices(region))
    try:
        prices["egress"] = parse_prices(fetch_prices(region, service=BANDWIDTH))["egress"]
    except PricingError:
        pass   # egress stays unpriced; the rest of the estimate is still valid
    return prices
