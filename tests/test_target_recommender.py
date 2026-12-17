import pandas as pd
import pytest

from core import azure_pricing as ap
from core.app_lookup import summarize_source_cpu_profile
from core.azure_catalog import (
    TARGET_ORACLE_PAAS,
    TARGET_ORACLE_VM,
    TARGET_POSTGRESQL,
    TARGET_SQL_MI,
    _fallback_catalog,
)
from core.target_recommender import (
    recommend_cpu_profile,
    recommend_target,
    recommend_target_options,
)


# ---------------- MULTI-TARGET RECOMMENDER TESTS ----------------

def test_recommend_postgresql_with_dynamic_catalog():
    dynamic_catalog = [
        {"tier": "General Purpose", "family": "D-Series v6", "sku": "Standard_D4ds_v6", "vcpus": 4, "memory_gib": 16.0, "max_iops": 8000},
        {"tier": "General Purpose", "family": "D-Series v6", "sku": "Standard_D8ds_v6", "vcpus": 8, "memory_gib": 32.0, "max_iops": 16000},
        {"tier": "Memory Optimized", "family": "E-Series v6", "sku": "Standard_E4ds_v6", "vcpus": 4, "memory_gib": 32.0, "max_iops": 8000},
    ]
    rec = recommend_target(
        TARGET_POSTGRESQL,
        catalog=dynamic_catalog,
        vcpus=4,
        ram_gb=16,
        disk_gb=200,
        is_production=True,
    )
    assert rec["target"] == TARGET_POSTGRESQL
    assert rec["recommended_sku"]["sku"] == "Standard_D4ds_v6"
    assert rec["ha_enabled"] is True


def test_recommend_sql_mi_auto_gp_bc_and_ahb():
    # Auto with normal IOPS -> General Purpose
    rec_gp = recommend_target(
        TARGET_SQL_MI,
        vcpus=8,
        ram_gb=32,
        disk_gb=500,
        sql_mi_tier="Auto",
        ahb=False,
    )
    assert rec_gp["target"] == TARGET_SQL_MI
    assert rec_gp["recommended_sku"]["tier"] == "General Purpose"
    assert rec_gp["target_storage_gib"] % 32 == 0
    assert rec_gp["inputs"]["ahb"] is False
    assert "license-included" in rec_gp["reasoning"]["tier_selection"]["justification"].lower()

    # Auto with high peak IOPS (>20,000 after 1.3x) -> Business Critical
    rec_auto_bc = recommend_target(
        TARGET_SQL_MI,
        vcpus=8,
        ram_gb=32,
        disk_gb=500,
        peak_iops=20000,  # 26,000 needed > 20,000 GP cap
        sql_mi_tier="Auto",
        ahb=True,
    )
    assert rec_auto_bc["recommended_sku"]["tier"] == "Business Critical"
    assert rec_auto_bc["inputs"]["ahb"] is True
    assert "Azure Hybrid Benefit" in rec_auto_bc["reasoning"]["tier_selection"]["justification"]

    # Explicit Business Critical override even at low IOPS
    rec_bc = recommend_target(
        TARGET_SQL_MI,
        vcpus=4,
        ram_gb=16,
        disk_gb=100,
        sql_mi_tier="Business Critical",
    )
    assert rec_bc["recommended_sku"]["tier"] == "Business Critical"


def test_recommend_oracle_db_azure_byol_and_exadata_fallback():
    rec_li = recommend_target(
        TARGET_ORACLE_PAAS,
        vcpus=8,
        ram_gb=64,
        disk_gb=1000,
        oracle_byol=False,
    )
    assert rec_li["target"] == TARGET_ORACLE_PAAS
    assert rec_li["recommended_sku"]["tier"] == "Autonomous Database Serverless"
    # 64 * 1.25 = 80 GiB RAM -> needs at least 40 ECPUs (2 GiB/ECPU) -> ADB-S_48ECPU
    assert rec_li["recommended_sku"]["vcpus"] == 48
    assert rec_li["target_storage_gib"] % 1024 == 0
    assert rec_li["inputs"]["oracle_byol"] is False
    assert "License-included" in rec_li["reasoning"]["tier_selection"]["justification"]

    rec_byol = recommend_target(
        TARGET_ORACLE_PAAS,
        vcpus=4,
        ram_gb=16,
        disk_gb=500,
        oracle_byol=True,
    )
    assert rec_byol["inputs"]["oracle_byol"] is True
    assert "BYOL" in rec_byol["reasoning"]["tier_selection"]["justification"]

    # Huge footprint exceeding max ADB-S 256 ECPUs falls back to Exadata
    rec_exa = recommend_target(
        TARGET_ORACLE_PAAS,
        vcpus=300,
        ram_gb=1024,
        disk_gb=20000,
    )
    assert rec_exa["recommended_sku"]["tier"] == "Exadata Database Service"


def test_recommend_oracle_vm_prefers_constrained_core():
    # 4 vCPUs, 100 GB RAM -> target 4 vCPUs, 125 GiB RAM.
    # Should pick Standard_E16-4ds_v5 (4 active vCPUs, 128 GiB RAM) over Standard_E16ds_v5 (16 active vCPUs, 128 GiB RAM).
    rec = recommend_target(
        TARGET_ORACLE_VM,
        vcpus=4,
        ram_gb=100,
        disk_gb=500,
        peak_iops=15000,
        is_production=True,
    )
    assert rec["target"] == TARGET_ORACLE_VM
    assert rec["recommended_sku"]["sku"] == "Standard_E16-4ds_v5"
    assert rec["recommended_sku"]["vcpus"] == 4
    assert rec["recommended_sku"]["meta"]["constrained_core"] is True
    assert rec["extra_iops_to_buy"] > 0
    assert rec["ha_enabled"] is True


def test_recommend_target_options_and_invalid_target():
    for target in (TARGET_POSTGRESQL, TARGET_SQL_MI, TARGET_ORACLE_PAAS, TARGET_ORACLE_VM):
        opts = recommend_target_options(target, vcpus=16, ram_gb=64, disk_gb=500, peak_cpu_pct=50)
        assert set(opts) == {"conservative", "balanced", "lean"}
        assert opts["conservative"]["rec"]["target_vcpus"] >= opts["balanced"]["rec"]["target_vcpus"]
        assert opts["balanced"]["rec"]["target_vcpus"] >= opts["lean"]["rec"]["target_vcpus"]

    with pytest.raises(ValueError, match="Unsupported target"):
        recommend_target("unknown_db", vcpus=4, ram_gb=16, disk_gb=100)


def test_family_key_amd_and_intel():
    assert ap.family_key("Standard_D4ads_v5") == "Dadsv5"
    assert ap.family_key("Standard_D4ds_v5") == "Ddsv5"
    assert ap.family_key("Standard_E8ads_v5") == "Eadsv5"
    assert ap.family_key("Standard_D4ads_v6") == "Dadsv6"
    assert ap.family_key("Standard_D4as_v6") == "Dasv6"
    assert ap.family_key("Standard_D4ds_v6") == "Ddsv6"
    assert ap.family_key("Standard_D4s_v6") == "Dsv6"


def test_recommend_target_cpu_pref_and_fallback_note():
    mixed_pg_catalog = [
        {"target": TARGET_POSTGRESQL, "tier": "General Purpose", "family": "D-Series v5",
         "sku": "Standard_D4ds_v5", "vcpus": 4, "memory_gib": 16.0},
        {"target": TARGET_POSTGRESQL, "tier": "General Purpose", "family": "D-Series v5 (AMD)",
         "sku": "Standard_D4ads_v5", "vcpus": 4, "memory_gib": 16.0},
        {"target": TARGET_POSTGRESQL, "tier": "General Purpose", "family": "D-Series v6",
         "sku": "Standard_D4ds_v6", "vcpus": 4, "memory_gib": 16.0},
    ]
    rec_amd = recommend_target(
        TARGET_POSTGRESQL,
        catalog=mixed_pg_catalog,
        cpu_arch="AMD",
        series_gen="v5",
        vcpus=4,
        ram_gb=16,
        disk_gb=200,
    )
    assert rec_amd["recommended_sku"]["sku"] == "Standard_D4ads_v5"
    assert rec_amd["cpu_pref_note"] is None

    # Unavailable AMD v6 triggers relaxed fallback and populates cpu_pref_note
    rec_fb = recommend_target(
        TARGET_POSTGRESQL,
        catalog=mixed_pg_catalog,
        cpu_arch="AMD",
        series_gen="v6",
        vcpus=4,
        ram_gb=16,
        disk_gb=200,
    )
    assert rec_fb["recommended_sku"]["sku"] == "Standard_D4ds_v6"
    assert rec_fb["cpu_pref_note"] and "AMD" in rec_fb["cpu_pref_note"]

    # Oracle VM with AMD preference selects AMD constrained-core SKU
    mixed_vm_catalog = [
        {"target": TARGET_ORACLE_VM, "tier": "Memory Optimized (Constrained)", "family": "Eds_v5",
         "sku": "Standard_E16-4ds_v5", "vcpus": 4, "memory_gib": 128.0, "max_iops": 25600,
         "meta": {"total_vcpus": 16, "constrained_core": True}},
        {"target": TARGET_ORACLE_VM, "tier": "Memory Optimized (Constrained)", "family": "Eads_v5",
         "sku": "Standard_E16-4ads_v5", "vcpus": 4, "memory_gib": 128.0, "max_iops": 25600,
         "meta": {"total_vcpus": 16, "constrained_core": True}},
    ]
    rec_vm_amd = recommend_target(
        TARGET_ORACLE_VM,
        catalog=mixed_vm_catalog,
        cpu_arch="AMD",
        series_gen="v5",
        vcpus=4,
        ram_gb=100,
        disk_gb=500,
    )
    assert rec_vm_amd["recommended_sku"]["sku"] == "Standard_E16-4ads_v5"
    assert rec_vm_amd["cpu_pref_note"] is None


def test_recommend_cpu_profile_all_targets():
    # PostgreSQL: non-prod B-Series, prod Intel v5, high-IOPS Intel v6
    pg_cat = [
        {"target": TARGET_POSTGRESQL, "tier": "Burstable", "family": "B-Series", "sku": "Standard_B2ms", "vcpus": 2, "memory_gib": 8.0},
        {"target": TARGET_POSTGRESQL, "tier": "General Purpose", "family": "D-Series v5", "sku": "Standard_D4ds_v5", "vcpus": 4, "memory_gib": 16.0},
        {"target": TARGET_POSTGRESQL, "tier": "General Purpose", "family": "D-Series v6", "sku": "Standard_D4ds_v6", "vcpus": 4, "memory_gib": 16.0},
    ]
    pg_nonprod = recommend_cpu_profile(TARGET_POSTGRESQL, pg_cat, vcpus=2, ram_gb=8, is_production=False)
    assert (pg_nonprod["recommended_arch"], pg_nonprod["recommended_series"]) == ("Intel", "B-Series")

    pg_prod = recommend_cpu_profile(TARGET_POSTGRESQL, pg_cat, vcpus=4, ram_gb=16, is_production=True)
    assert (pg_prod["recommended_arch"], pg_prod["recommended_series"]) == ("Intel", "v5")

    pg_hi_iops = recommend_cpu_profile(TARGET_POSTGRESQL, pg_cat, vcpus=4, ram_gb=16, is_production=True, peak_iops=6000)
    assert (pg_hi_iops["recommended_arch"], pg_hi_iops["recommended_series"]) == ("Intel", "v6")

    # SQL MI: Gen5 vs Premium-series vs Premium-series Memory-optimized
    mi_cat = _fallback_catalog(TARGET_SQL_MI)
    mi_gen5 = recommend_cpu_profile(TARGET_SQL_MI, mi_cat, vcpus=8, ram_gb=32, disk_gb=500)
    assert (mi_gen5["recommended_arch"], mi_gen5["recommended_series"]) == ("Intel", "Gen5")

    mi_prem = recommend_cpu_profile(TARGET_SQL_MI, mi_cat, vcpus=8, ram_gb=40, disk_gb=500)
    assert (mi_prem["recommended_arch"], mi_prem["recommended_series"]) == ("Intel", "Premium-series")

    # 64 GB -> 80 GiB target RAM fits within 8-vCore Premium-series flexible memory (up to 96 GiB)
    mi_flex = recommend_cpu_profile(TARGET_SQL_MI, mi_cat, vcpus=8, ram_gb=64, disk_gb=500)
    assert (mi_flex["recommended_arch"], mi_flex["recommended_series"]) == ("Intel", "Premium-series")

    # 85 GB -> 106.3 GiB target RAM exceeds 96 GiB Premium-series flex cap -> Memory-optimized (108.8 GiB)
    mi_mo = recommend_cpu_profile(TARGET_SQL_MI, mi_cat, vcpus=8, ram_gb=85, disk_gb=500)
    assert (mi_mo["recommended_arch"], mi_mo["recommended_series"]) == ("Intel", "Premium-series Memory-optimized")

    # Oracle on Azure VMs: high-IOPS Ebdsv5, memory-heavy constrained-core, balanced AMD v5
    vm_cat = _fallback_catalog(TARGET_ORACLE_VM) + [
        {"target": TARGET_ORACLE_VM, "tier": "General Purpose", "family": "Dads_v5",
         "sku": "Standard_D8ads_v5", "vcpus": 8, "memory_gib": 32.0, "max_iops": 12800,
         "meta": {"total_vcpus": 8, "constrained_core": False}},
    ]
    vm_iops = recommend_cpu_profile(TARGET_ORACLE_VM, vm_cat, vcpus=8, ram_gb=32, peak_iops=20000)
    assert (vm_iops["recommended_arch"], vm_iops["recommended_series"]) == ("Intel", "v5")
    assert "Ebdsv5" in vm_iops["rationale"]

    vm_mem = recommend_cpu_profile(TARGET_ORACLE_VM, vm_cat, vcpus=4, ram_gb=64)
    assert (vm_mem["recommended_arch"], vm_mem["recommended_series"]) == ("Intel", "v5")
    assert "constrained-core" in vm_mem["rationale"]

    vm_bal = recommend_cpu_profile(TARGET_ORACLE_VM, vm_cat, vcpus=8, ram_gb=20)
    assert (vm_bal["recommended_arch"], vm_bal["recommended_series"]) == ("AMD", "v5")

    # Oracle Database@Azure: Autonomous Serverless vs Exadata X11M
    ora_cat = _fallback_catalog(TARGET_ORACLE_PAAS)
    ora_adb = recommend_cpu_profile(TARGET_ORACLE_PAAS, ora_cat, vcpus=8, ram_gb=32)
    assert (ora_adb["recommended_arch"], ora_adb["recommended_series"]) == ("Managed", "Autonomous Serverless")

    ora_exa = recommend_cpu_profile(TARGET_ORACLE_PAAS, ora_cat, vcpus=300, ram_gb=1024)
    assert (ora_exa["recommended_arch"], ora_exa["recommended_series"]) == ("AMD", "Exadata X11M")


def test_summarize_source_cpu_profile_and_source_note():
    aix_df = pd.DataFrame([{"OS": "AIX 7.2", "CPU Model": "IBM POWER9", "Virtual": "False"}])
    aix_prof = summarize_source_cpu_profile(aix_df)
    assert aix_prof["detected_platform"] == "IBM Power / AIX"
    assert aix_prof["physical_count"] == 1
    assert aix_prof["models"] == ["IBM POWER9"]

    rec_aix = recommend_target(
        TARGET_POSTGRESQL, vcpus=8, ram_gb=32, disk_gb=500, source_cpu_profile=aix_prof
    )
    assert rec_aix["cpu_recommendation"]["source_note"]
    assert "IBM Power / AIX" in rec_aix["cpu_recommendation"]["source_note"]

    phys_df = pd.DataFrame([{"OS": "RHEL 8", "CPU Model": "Intel Xeon Gold", "Virtual": "False"}])
    phys_prof = summarize_source_cpu_profile(phys_df)
    assert phys_prof["detected_platform"] == "x86_64"
    assert phys_prof["physical_count"] == 1

    rec_phys = recommend_target(
        TARGET_SQL_MI, vcpus=8, ram_gb=32, disk_gb=500, source_cpu_profile=phys_prof
    )
    assert rec_phys["cpu_recommendation"]["source_note"]
    assert "physical server" in rec_phys["cpu_recommendation"]["source_note"]


def test_manual_cpu_override_preserves_recommendation_and_populates_details():
    mixed_pg = [
        {"target": TARGET_POSTGRESQL, "tier": "General Purpose", "family": "D-Series v5",
         "sku": "Standard_D4ds_v5", "vcpus": 4, "memory_gib": 16.0},
        {"target": TARGET_POSTGRESQL, "tier": "General Purpose", "family": "D-Series v5 (AMD)",
         "sku": "Standard_D4ads_v5", "vcpus": 4, "memory_gib": 16.0},
    ]
    rec = recommend_target(
        TARGET_POSTGRESQL,
        catalog=mixed_pg,
        cpu_arch="Intel",
        series_gen="v5",
        vcpus=4,
        ram_gb=16,
        disk_gb=200,
    )
    cpu_rec = rec["cpu_recommendation"]
    assert cpu_rec["overridden"] is True
    assert cpu_rec["recommended_arch"] == "AMD"
    assert cpu_rec["recommended_series"] == "v5"
    assert cpu_rec["selected_arch"] == "Intel"
    assert cpu_rec["selected_series"] == "v5"
    assert cpu_rec["processor"]
    assert "vCores" in cpu_rec["cores_summary"] and "GiB RAM" in cpu_rec["cores_summary"]


# ---------------- MULTI-TARGET PRICING PARSER & ESTIMATOR TESTS ----------------

SQL_MI_ITEMS = [
    {"type": "Consumption", "productName": "SQL Managed Instance General Purpose - Compute Gen5",
     "meterName": "vCore", "retailPrice": 0.15},
    {"type": "Reservation", "reservationTerm": "1 Year",
     "productName": "SQL Managed Instance General Purpose - Compute Gen5",
     "meterName": "vCore", "retailPrice": 900.0},
    {"type": "Consumption", "productName": "SQL Managed Instance General Purpose - Compute Gen5",
     "meterName": "Zone Redundancy vCore", "retailPrice": 0.02},  # ignored
    {"type": "Consumption", "productName": "SQL Managed Instance General Purpose - SQL License",
     "meterName": "vCore", "retailPrice": 0.10},
    {"type": "Consumption", "productName": "SQL Managed Instance General Purpose - Storage",
     "meterName": "Data Stored", "retailPrice": 0.15},
    {"type": "Consumption", "productName": "SQL Managed Instance General Purpose - Storage",
     "meterName": "Backup Data Stored", "retailPrice": 0.05},  # ignored
    {"type": "Consumption", "productName": "SQL Managed Instance Business Critical - Compute Premium-series",
     "meterName": "vCore", "retailPrice": 0.40},
    {"type": "Consumption", "productName": "SQL Managed Instance Business Critical - SQL License",
     "meterName": "vCore", "retailPrice": 0.25},
    {"type": "Consumption", "productName": "SQL Managed Instance Business Critical - Storage",
     "meterName": "Data Stored", "retailPrice": 0.30},
]

VM_ITEMS = [
    {"type": "Consumption", "productName": "Virtual Machines Edsv5 Series",
     "meterName": "E16-4ds v5", "armSkuName": "Standard_E16-4ds_v5", "retailPrice": 1.20},
    {"type": "Reservation", "reservationTerm": "1 Year", "productName": "Virtual Machines Edsv5 Series",
     "meterName": "E16-4ds v5", "armSkuName": "Standard_E16-4ds_v5", "retailPrice": 6000.0},
    {"type": "Consumption", "productName": "Virtual Machines Edsv5 Series Windows",
     "meterName": "E16-4ds v5", "armSkuName": "Standard_E16-4ds_v5", "retailPrice": 2.50},  # ignored
    {"type": "Consumption", "productName": "Virtual Machines Edsv5 Series",
     "meterName": "E16-4ds v5 Spot", "armSkuName": "Standard_E16-4ds_v5", "retailPrice": 0.30},  # ignored
    {"type": "Consumption", "productName": "Premium SSD v2",
     "meterName": "Provisioned Capacity", "retailPrice": 0.11},
    {"type": "Consumption", "productName": "Premium SSD v2",
     "meterName": "Provisioned IOPS", "retailPrice": 0.007},
]

ORACLE_PUBLIC_PAYLOAD = {
    "items": [
        {
            "displayName": "Oracle Autonomous Database Serverless",
            "metricName": "ECPU Per Hour",
            "currencyCodeLocalizations": [
                {"currencyCode": "CAD", "prices": [{"model": "PAY_AS_YOU_GO", "value": 1.80}]},
                {"currencyCode": "USD", "prices": [{"model": "PAY_AS_YOU_GO", "value": 1.34}]},
            ],
        },
        {
            "displayName": "Oracle Autonomous Database Serverless - BYOL",
            "metricName": "ECPU Per Hour",
            "currencyCodeLocalizations": [
                {"currencyCode": "CAD", "prices": [{"model": "PAY_AS_YOU_GO", "value": 0.45}]},
            ],
        },
        {
            "displayName": "Oracle Autonomous Database Storage",
            "metricName": "Terabyte Storage Capacity Per Month",
            "currencyCodeLocalizations": [
                {"currencyCode": "CAD", "prices": [{"model": "PAY_AS_YOU_GO", "value": 160.0}]},
            ],
        },
    ]
}


def test_parse_multi_target_prices():
    sql_p = ap.parse_sql_mi_prices(SQL_MI_ITEMS)
    assert sql_p["compute"][("General Purpose", "Gen5")] == {"payg": 0.15, "1y": 900.0}
    assert sql_p["compute"][("Business Critical", "PremiumSeries")] == {"payg": 0.40}
    assert sql_p["license"]["General Purpose"] == 0.10
    assert sql_p["storage_gib"]["General Purpose"] == 0.15

    vm_p = ap.parse_vm_prices(VM_ITEMS)
    assert vm_p["vms"]["Standard_E16-4ds_v5"] == {"payg": 1.20, "1y": 6000.0}
    assert vm_p["storage_gib"] == 0.11
    assert vm_p["iops"] == 0.007

    ora_p = ap.parse_oracle_public_prices(ORACLE_PUBLIC_PAYLOAD, currency="CAD")
    assert ora_p["ecpu_li"] == 1.80
    assert ora_p["ecpu_byol"] == 0.45
    assert ora_p["storage_gib"] == pytest.approx(160.0 / 1024.0)


def test_estimate_target_cost_sql_mi():
    prices = ap.parse_sql_mi_prices(SQL_MI_ITEMS + [
        {
            "type": "Consumption",
            "productName": "SQL Managed Instance General Purpose - Compute Gen5",
            "skuName": "vCore ZR Zone Redundancy",
            "meterName": "Zone Redundancy vCore",
            "retailPrice": 0.09,
        },
        {
            "type": "Consumption",
            "productName": "SQL Managed Instance General Purpose - Storage",
            "skuName": "Additional IOPS",
            "meterName": "Additional IOPS",
            "retailPrice": 0.05,
        },
    ])
    rec = {
        "recommended_sku": {"sku": "GP_Gen5_4", "tier": "General Purpose", "vcpus": 4, "meta": {"hardware_family": "Gen5"}},
        "target_storage_gib": 128,
        "effective_iops": 1000,
        "ha_enabled": True,
    }
    # GP with ZR HA (live ZR vCore meter + 2x ZRS storage after 32 GB free) + SQL license + Next-gen GP extra IOPS (3/GB free)
    payg = ap.estimate_target_cost(TARGET_SQL_MI, rec, prices, model="payg", ahb=False)
    expected_compute = 4 * (0.15 + 0.09) * 730
    expected_lic = 4 * 0.10 * 730
    expected_sto = (128 - 32) * (0.15 * 2)
    expected_iops = (1000 - 3 * 128) * 0.05
    assert payg["iops"] == pytest.approx(expected_iops)
    assert payg["monthly"] == pytest.approx(expected_compute + expected_lic + expected_sto + expected_iops)

    # AHB removes license cost
    ahb_est = ap.estimate_target_cost(TARGET_SQL_MI, rec, prices, model="payg", ahb=True)
    assert ahb_est["monthly"] == pytest.approx(expected_compute + expected_sto + expected_iops)
    assert ahb_est["monthly"] < payg["monthly"]

    # 1-year reserved applies discount
    res = ap.estimate_target_cost(TARGET_SQL_MI, rec, prices, model="1y", ahb=True)
    assert res["model"] == "1y"
    assert res["savings_pct"] > 0

    # Missing compute rate raises PricingError
    bad_rec = {
        "recommended_sku": {"sku": "GP_PremiumSeriesMemoryOptimized_4", "tier": "General Purpose", "vcpus": 4,
                            "meta": {"hardware_family": "PremiumSeriesMemoryOptimized"}},
        "target_storage_gib": 128,
        "ha_enabled": False,
    }
    with pytest.raises(ap.PricingError):
        ap.estimate_target_cost(TARGET_SQL_MI, bad_rec, prices)


def test_estimate_target_cost_oracle_vm():
    prices = ap.parse_vm_prices(VM_ITEMS)
    rec = {
        "recommended_sku": {"sku": "Standard_E16-4ds_v5", "vcpus": 4},
        "target_storage_gib": 500,
        "extra_iops_to_buy": 2000,
        "ha_enabled": True,
    }
    payg = ap.estimate_target_cost(TARGET_ORACLE_VM, rec, prices, model="payg")
    single = 1.20 * 730 + 500 * 0.11 + 2000 * 0.007
    assert payg["ha_multiplier"] == 2
    assert payg["monthly"] == pytest.approx(2 * single)

    res = ap.estimate_target_cost(TARGET_ORACLE_VM, rec, prices, model="1y")
    assert res["model"] == "1y"
    assert res["compute"] == pytest.approx(2 * (6000.0 / 12))
    assert res["savings_pct"] > 0

    with pytest.raises(ap.PricingError):
        ap.estimate_target_cost(TARGET_ORACLE_VM, {"recommended_sku": {"sku": "Standard_D99ds_v5", "vcpus": 99}, "target_storage_gib": 100}, prices)


def test_estimate_target_cost_oracle_db_azure_and_invalid():
    prices = ap.parse_oracle_public_prices(ORACLE_PUBLIC_PAYLOAD, currency="CAD")
    rec = {
        "recommended_sku": {"sku": "ADB-S_8ECPU", "vcpus": 8},
        "target_storage_gib": 1024,
        "ha_enabled": True,
    }
    li = ap.estimate_target_cost(TARGET_ORACLE_PAAS, rec, prices, model="1y", oracle_byol=False)
    assert li["model"] == "payg"  # list parity note added
    assert li["ha_multiplier"] == 2
    assert li["monthly"] == pytest.approx(2 * (8 * 1.80 * 730 + 160.0))

    byol = ap.estimate_target_cost(TARGET_ORACLE_PAAS, rec, prices, model="payg", oracle_byol=True)
    assert byol["monthly"] == pytest.approx(2 * (8 * 0.45 * 730 + 160.0))
    assert byol["monthly"] < li["monthly"]

    with pytest.raises(ap.PricingError):
        ap.estimate_target_cost(TARGET_ORACLE_PAAS, rec, {"ecpu_li": None, "ecpu_byol": None})

    with pytest.raises(ap.PricingError, match="Unsupported pricing target"):
        ap.estimate_target_cost("unknown", rec, prices)


def test_portal_aligned_sql_mi_flex_mem_bc_iops_failover_and_canadaeast():
    # PremiumSeries flexible memory (7-12 GB/vCore): 8 vCores with 64 GB source RAM -> 80 GiB target = 56 base + 24 extra
    rec_flex = recommend_target(
        TARGET_SQL_MI,
        vcpus=8,
        ram_gb=64,
        disk_gb=200,
        sql_mi_tier="General Purpose",
        ha_override=False,
    )
    assert rec_flex["recommended_sku"]["sku"] == "GP_PremiumSeries_8"
    assert rec_flex["extra_memory_gib"] == pytest.approx(24.0)
    assert rec_flex["has_iops_slider"] is True

    prices = ap.parse_sql_mi_prices(SQL_MI_ITEMS + [
        {"type": "Consumption", "productName": "SQL Managed Instance General Purpose - Compute Premium-series",
         "meterName": "vCore", "retailPrice": 0.20},
        {"type": "Consumption", "productName": "SQL Managed Instance General Purpose - Compute Premium-series",
         "meterName": "Addl Memory", "retailPrice": 0.02},
        {"type": "Consumption", "productName": "SQL Managed Instance General Purpose - Storage",
         "skuName": "Additional IOPS", "meterName": "Additional IOPS", "retailPrice": 0.05},
    ])
    est_flex = ap.estimate_target_cost(TARGET_SQL_MI, rec_flex, prices, model="payg", sql_license_mode="failover_rights")
    expected_compute = 8 * 0.20 * 730 + 24.0 * 0.02 * 730
    assert est_flex["compute"] == pytest.approx(expected_compute)
    assert any("Failover Rights" in n for n in est_flex["notes"])
    assert any("extra memory" in n.lower() for n in est_flex["notes"])

    # Business Critical: has_iops_slider is False and iops cost == 0.0 even when IOPS meter is present
    rec_bc = recommend_target(
        TARGET_SQL_MI,
        vcpus=8,
        ram_gb=32,
        disk_gb=200,
        peak_iops=25000,
        sql_mi_tier="Business Critical",
        series_gen="Premium-series",
        ha_override=False,
    )
    assert rec_bc["has_iops_slider"] is False
    est_bc = ap.estimate_target_cost(TARGET_SQL_MI, rec_bc, prices, model="payg", ahb=True)
    assert est_bc["iops"] == 0.0

    # canadaeast: zone_redundant is False so HA downgrades to Locally Redundant
    ce_cat = _fallback_catalog(TARGET_SQL_MI, region="canadaeast")
    rec_ce = recommend_target(TARGET_SQL_MI, catalog=ce_cat, vcpus=8, ram_gb=32, disk_gb=200, is_production=True)
    assert rec_ce["ha_enabled"] is False
    assert "not supported" in rec_ce["reasoning"]["high_availability"]["justification"].lower()


def test_portal_aligned_pg_storage_types_and_oracle_atp_min_storage():
    # PostgreSQL: Burstable -> Premium SSD (v1) & no IOPS slider; GP -> Premium SSD v2 & IOPS slider
    rec_b = recommend_target(TARGET_POSTGRESQL, vcpus=2, ram_gb=8, disk_gb=50, is_production=False)
    assert rec_b["recommended_sku"]["tier"] == "Burstable"
    assert rec_b["storage_type"] == "Premium SSD (v1)"
    assert rec_b["has_iops_slider"] is False

    rec_gp = recommend_target(TARGET_POSTGRESQL, vcpus=4, ram_gb=16, disk_gb=200, is_production=True)
    assert rec_gp["recommended_sku"]["tier"] == "General Purpose"
    assert rec_gp["storage_type"] == "Premium SSD v2"
    assert rec_gp["has_iops_slider"] is True

    # Oracle Database@Azure: ATP 20 GiB minimum storage, has_iops_slider is False, and 384-512 ECPUs stay on ADB-S
    rec_atp_min = recommend_target(TARGET_ORACLE_PAAS, vcpus=2, ram_gb=4, disk_gb=10)
    assert rec_atp_min["target_storage_gib"] == 20
    assert rec_atp_min["has_iops_slider"] is False

    rec_adb_large = recommend_target(TARGET_ORACLE_PAAS, vcpus=300, ram_gb=600, disk_gb=5000)
    assert rec_adb_large["recommended_sku"]["sku"] == "ADB-S_384ECPU"
    assert rec_adb_large["has_iops_slider"] is False
