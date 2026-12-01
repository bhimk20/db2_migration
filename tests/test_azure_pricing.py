import json

import pytest

from core import azure_pricing as ap

ITEMS = [
    {"type": "Consumption", "productName": "Azure Database for PostgreSQL Flexible Server General Purpose Ddsv5 Series Compute",
     "skuName": "vCore", "meterName": "vCore", "retailPrice": 0.1, "armSkuName": "AzureDB_PostgreSQL_Flexible_Server_General_Purpose_Ddsv5Series_Compute_vCore"},
    {"type": "Reservation", "reservationTerm": "1 Year", "productName": "x", "skuName": "vCore", "meterName": "vCore",
     "retailPrice": 600.0, "armSkuName": "AzureDB_PostgreSQL_Flexible_Server_General_Purpose_Ddsv5Series_Compute_vCore"},
    {"type": "Consumption", "productName": "Azure Database for PostgreSQL Flexible Server Burstable BS Series Compute",
     "skuName": "B2ms", "meterName": "B2ms vCore", "retailPrice": 0.2, "armSkuName": "Standard_B2ms"},
    {"type": "Consumption", "productName": "Azure Database for PostgreSQL Flex Server Storage",
     "skuName": "Premium SSD v2 Storage", "meterName": "Premium SSD v2 Storage Data Stored", "retailPrice": 0.2, "armSkuName": "x"},
    {"type": "Consumption", "productName": "Azure Database for PostgreSQL Flex Server Storage",
     "skuName": "Premium SSD v2 IOPS", "meterName": "Premium SSD v2 IOPS Provisioned IOPS", "retailPrice": 0.03, "armSkuName": "x"},
]


def rec(sku="Standard_D4ds_v5", vcpus=4, ha=False, extra=0):
    return {"recommended_sku": {"sku": sku, "vcpus": vcpus}, "target_storage_gib": 100, "ha_enabled": ha,
            "extra_iops_to_buy": extra}


def test_parse_and_family():
    p = ap.parse_prices(ITEMS)
    assert p["compute"]["Ddsv5"] == {"payg": 0.1, "1y": 600.0}
    assert p["burstable"] == {"b2ms": 0.2}
    assert (p["storage_gib"], p["iops"]) == (0.2, 0.03)
    assert ap.family_key("Standard_E8ds_v5") == "Edsv5" and ap.family_key("Standard_B2ms") == "b2ms"


def test_payg_reserved_and_ha():
    p = ap.parse_prices(ITEMS)
    payg = ap.estimate_cost(rec(extra=1000), p, "payg")
    assert payg["monthly"] == pytest.approx(4 * 0.1 * 730 + 100 * 0.2 + 1000 * 0.03)
    one = ap.estimate_cost(rec(), p, "1y")
    assert one["compute"] == pytest.approx(4 * 600 / 12) and one["savings_pct"] > 0
    assert ap.estimate_cost(rec(ha=True), p, "payg")["monthly"] == pytest.approx(2 * payg["monthly"] - 2 * 1000 * 0.03)


def test_fallbacks():
    p = ap.parse_prices(ITEMS)
    b = ap.estimate_cost(rec("Standard_B2ms", 2), p, "3y")
    assert b["model"] == "payg" and b["notes"]
    assert ap.estimate_cost(rec(), p, "3y")["model"] == "payg"   # no 3-year row in fixture
    with pytest.raises(ap.PricingError):
        ap.estimate_cost(rec("Standard_E8ds_v5", 8), p, "payg")


def test_stale_cache_used_when_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(ap, "CACHE_DIR", tmp_path)
    (tmp_path / "canadacentral_CAD.json").write_text(json.dumps(ITEMS))
    monkeypatch.setattr(ap, "CACHE_TTL_S", -1)
    monkeypatch.setattr(ap, "_get", lambda url: (_ for _ in ()).throw(OSError("offline")))
    assert ap.fetch_prices("canadacentral") == ITEMS
    with pytest.raises(ap.PricingError):
        ap.fetch_prices("eastus")


def test_egress_tiers():
    tiers = [(0.0, 0.0), (100.0, 0.1), (10100.0, 0.05)]
    assert ap.egress_cost(50, tiers) == 0
    assert ap.egress_cost(200, tiers) == pytest.approx(10)
    assert ap.egress_cost(10200, tiers) == pytest.approx(10000 * 0.1 + 100 * 0.05)
    p = ap.parse_prices(ITEMS)
    p["egress"] = tiers
    assert ap.estimate_cost(rec(), p, "payg", 200)["egress"] == pytest.approx(10)
