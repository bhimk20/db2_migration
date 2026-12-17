import json
import os
import time

import pytest

from core import azure_auth as aa
from core import azure_catalog as ac


def test_parse_arm_postgresql_capabilities():
    payload = {
        "value": [
            {
                "zoneRedundantHaSupported": True,
                "supportedServerEditions": [
                    {
                        "name": "Burstable",
                        "supportedServerSkus": [
                            {"name": "Standard_B2ms", "vCores": 2, "supportedMemoryPerVcoreMb": 4096, "supportedIops": 1920},
                            {"name": "Standard_Bad", "vCores": 0},
                        ],
                    },
                    {
                        "name": "GeneralPurpose",
                        "supportedServerSkus": [
                            {"name": "Standard_D4ds_v5", "vCores": 4, "supportedMemoryPerVcoreMb": 4096, "supportedIops": 6400},
                            {"name": "Standard_D4ds_v5", "vCores": 4, "supportedMemoryPerVcoreMb": 4096, "supportedIops": 6400},  # dup
                        ],
                    },
                    {
                        "name": "MemoryOptimized",
                        "supportedServerSkus": [
                            {"name": "Standard_E8ds_v5", "vCores": 8},  # fallback 8 GiB/vCore
                        ],
                    },
                ],
            }
        ]
    }
    skus = ac.parse_arm_postgresql_capabilities(payload)
    by_name = {s["sku"]: s for s in skus}
    assert set(by_name) == {"Standard_B2ms", "Standard_D4ds_v5", "Standard_E8ds_v5"}

    assert by_name["Standard_B2ms"]["tier"] == "Burstable"
    assert by_name["Standard_B2ms"]["ha_supported"] is False
    assert by_name["Standard_B2ms"]["zone_redundant"] is False
    assert by_name["Standard_B2ms"]["memory_gib"] == 8.0

    assert by_name["Standard_D4ds_v5"]["tier"] == "General Purpose"
    assert by_name["Standard_D4ds_v5"]["family"] == "D-Series v5"
    assert by_name["Standard_D4ds_v5"]["max_iops"] == 6400
    assert by_name["Standard_D4ds_v5"]["zone_redundant"] is True

    assert by_name["Standard_E8ds_v5"]["tier"] == "Memory Optimized"
    assert by_name["Standard_E8ds_v5"]["memory_gib"] == 64.0
    assert by_name["Standard_E8ds_v5"]["source"] == "arm"


def test_parse_arm_sql_mi_capabilities():
    payload = {
        "supportedManagedInstanceVersions": [
            {
                "supportedEditions": [
                    {
                        "name": "GeneralPurpose",
                        "supportedFamilies": [
                            {
                                "name": "Gen5",
                                "zoneRedundant": True,
                                "supportedVcoresValues": [{"value": 4}, {"value": 8}, {"value": 0}],
                            },
                            {
                                "name": "G8IM",  # alias -> PremiumSeries
                                "zoneRedundant": False,
                                "supportedVcoresValues": [{"value": 8}],
                            },
                        ],
                    },
                    {
                        "name": "BusinessCritical",
                        "supportedFamilies": [
                            {
                                "name": "G8IH",  # alias -> PremiumSeriesMemoryOptimized
                                "zoneRedundant": True,
                                "supportedVcoresValues": [{"value": 16}],
                            },
                        ],
                    },
                ]
            }
        ]
    }
    skus = ac.parse_arm_sql_mi_capabilities(payload)
    by_sku = {s["sku"]: s for s in skus}
    assert set(by_sku) == {"GP_Gen5_4", "GP_Gen5_8", "GP_PremiumSeries_8", "BC_PremiumSeriesMemoryOptimized_16"}

    gp4 = by_sku["GP_Gen5_4"]
    assert gp4["tier"] == "General Purpose"
    assert gp4["memory_gib"] == pytest.approx(20.4)
    assert gp4["max_storage_gib"] == 2048
    assert gp4["meta"]["hardware_family"] == "Gen5"
    assert by_sku["GP_Gen5_8"]["max_storage_gib"] == 8192

    gp_prem = by_sku["GP_PremiumSeries_8"]
    assert gp_prem["zone_redundant"] is False
    assert gp_prem["memory_gib"] == pytest.approx(56.0)

    bc_mo = by_sku["BC_PremiumSeriesMemoryOptimized_16"]
    assert bc_mo["tier"] == "Business Critical"
    assert bc_mo["memory_gib"] == pytest.approx(217.6)
    assert bc_mo["max_iops"] == 16 * 4000


def test_parse_arm_compute_skus_for_oracle():
    payload = {
        "value": [
            {
                "resourceType": "virtualMachines",
                "name": "Standard_E16-4ds_v5",
                "restrictions": [{"type": "Zone", "values": ["3"]}],  # zone-only restriction is allowed
                "capabilities": [
                    {"name": "vCPUs", "value": "16"},
                    {"name": "vCPUsAvailable", "value": "4"},
                    {"name": "MemoryGB", "value": "128"},
                    {"name": "UncachedDiskIOPS", "value": "25600"},
                    {"name": "PremiumIO", "value": "True"},
                ],
            },
            {
                "resourceType": "virtualMachines",
                "name": "Standard_E8ds_v5",
                "restrictions": [{"type": "Location", "values": ["canadacentral"]}],  # must be skipped
                "capabilities": [
                    {"name": "vCPUs", "value": "8"},
                    {"name": "MemoryGB", "value": "64"},
                    {"name": "PremiumIO", "value": "True"},
                ],
            },
            {
                "resourceType": "virtualMachines",
                "name": "Standard_D8ds_v5",
                "restrictions": [],
                "capabilities": [
                    {"name": "vCPUs", "value": "8"},
                    {"name": "MemoryGB", "value": "32"},
                    {"name": "UncachedDiskIOPS", "value": "12800"},
                    {"name": "PremiumIO", "value": "True"},
                ],
            },
            {
                "resourceType": "virtualMachines",
                "name": "Standard_D4ds_v5",
                "restrictions": [],
                "capabilities": [
                    {"name": "vCPUs", "value": "4"},
                    {"name": "MemoryGB", "value": "16"},
                    {"name": "PremiumIO", "value": "False"},  # must be skipped
                ],
            },
            {
                "resourceType": "disks",  # non-VM skipped
                "name": "Standard_E8ds_v5",
            },
            {
                "resourceType": "virtualMachines",
                "name": "Standard_B4ms",  # non-D/E v5/v6 skipped
                "capabilities": [{"name": "vCPUs", "value": "4"}, {"name": "MemoryGB", "value": "16"}],
            },
        ]
    }
    skus = ac.parse_arm_compute_skus_for_oracle(payload, "canadacentral")
    by_sku = {s["sku"]: s for s in skus}
    assert set(by_sku) == {"Standard_E16-4ds_v5", "Standard_D8ds_v5"}

    constrained = by_sku["Standard_E16-4ds_v5"]
    assert constrained["vcpus"] == 4
    assert constrained["memory_gib"] == 128.0
    assert constrained["max_iops"] == 25600
    assert constrained["tier"] == "Memory Optimized (Constrained)"
    assert constrained["meta"]["total_vcpus"] == 16
    assert constrained["meta"]["constrained_core"] is True

    regular = by_sku["Standard_D8ds_v5"]
    assert regular["vcpus"] == 8
    assert regular["tier"] == "General Purpose"
    assert regular["meta"]["constrained_core"] is False


def test_parse_arm_oracle_db_shapes():
    payload = {
        "value": [
            {
                "name": "Exadata.X11M",
                "properties": {
                    "shapeFamily": "EXADATA",
                    "minCoreCountPerNode": 8,
                    "availableCoreCount": 190,
                    "availableMemoryInGbs": 2780,
                    "availableDataStorageInTbs": 160,
                },
            },
            {
                "name": "VM.Standard.E4.Flex",
                "properties": {
                    "shapeFamily": "VIRTUALMACHINE",
                    "minimumCoreCount": 2,
                    "availableCoreCount": 64,
                    "availableMemoryInGbs": 64,
                    "availableDataStorageInTbs": 4,
                },
            },
        ]
    }
    skus = ac.parse_arm_oracle_db_shapes(payload)
    by_sku = {s["sku"]: s for s in skus}
    assert "ADB-S_4ECPU" in by_sku
    assert by_sku["ADB-S_4ECPU"]["source"] == "arm"
    assert by_sku["Exadata.X11M"]["tier"] == "Exadata Database Service"
    assert by_sku["Exadata.X11M"]["max_storage_gib"] == 160 * 1024
    assert by_sku["Exadata.X11M"]["meta"]["deployment"] == "exadata"
    assert by_sku["VM.Standard.E4.Flex"]["tier"] == "Base Database Service"
    assert by_sku["VM.Standard.E4.Flex"]["meta"]["deployment"] == "base_db"


def test_load_catalog_fallback_ordering(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "CATALOG_CACHE_DIR", tmp_path)
    auth = {"subscription_id": "sub-1", "access_token": "tok"}

    arm_sku = [{"target": ac.TARGET_SQL_MI, "sku": "GP_Gen5_4", "tier": "General Purpose", "vcpus": 4, "memory_gib": 20.4}]
    pub_sku = [{"target": ac.TARGET_SQL_MI, "sku": "GP_Gen5_8", "tier": "General Purpose", "vcpus": 8, "memory_gib": 40.8}]

    # 1. ARM succeeds -> returns "arm" and caches it
    arm_calls = {"n": 0}

    def _arm_ok(target, region, auth_state):
        arm_calls["n"] += 1
        return arm_sku

    monkeypatch.setattr(ac, "_fetch_arm_catalog", _arm_ok)
    monkeypatch.setattr(ac, "_build_sql_mi_from_retail", lambda region: (_ for _ in ()).throw(AssertionError("should not call retail")))

    skus, src = ac.load_catalog(ac.TARGET_SQL_MI, "canadacentral", auth_state=auth)
    assert src == "arm" and [s["sku"] for s in skus] == ["GP_Gen5_4"] and arm_calls["n"] == 1
    assert skus[0]["cpu_arch"] == "Intel" and skus[0]["series_gen"] == "Gen5"

    # Second call uses fresh ARM cache without calling _fetch_arm_catalog
    skus2, src2 = ac.load_catalog(ac.TARGET_SQL_MI, "canadacentral", auth_state=auth)
    assert src2 == "arm" and [s["sku"] for s in skus2] == ["GP_Gen5_4"] and arm_calls["n"] == 1

    # 2. ARM fails with stale ARM cache -> returns stale "arm"
    arm_cache_file = ac._cache_path(ac.TARGET_SQL_MI, "canadacentral", "arm")
    old_ts = time.time() - ac.CATALOG_CACHE_TTL_S - 100
    os.utime(arm_cache_file, (old_ts, old_ts))
    monkeypatch.setattr(ac, "_fetch_arm_catalog", lambda *a: (_ for _ in ()).throw(aa.AzureAuthError("expired")))
    skus_stale, src_stale = ac.load_catalog(ac.TARGET_SQL_MI, "canadacentral", auth_state=auth)
    assert src_stale == "arm" and [s["sku"] for s in skus_stale] == ["GP_Gen5_4"]

    # 3. ARM fails (no cache) -> falls back to public pricing API ("retail_api")
    ac.clear_catalog_cache()
    monkeypatch.setattr(ac, "_build_sql_mi_from_retail", lambda region: pub_sku)
    skus_pub, src_pub = ac.load_catalog(ac.TARGET_SQL_MI, "canadacentral", auth_state=auth)
    assert src_pub == "retail_api" and [s["sku"] for s in skus_pub] == ["GP_Gen5_8"]

    # 4. Both ARM and public API fail -> falls back to built-in offline catalog ("fallback")
    ac.clear_catalog_cache()
    monkeypatch.setattr(ac, "_build_sql_mi_from_retail", lambda region: (_ for _ in ()).throw(OSError("offline")))
    skus_fb, src_fb = ac.load_catalog(ac.TARGET_SQL_MI, "canadacentral", auth_state=auth)
    assert src_fb == "fallback" and len(skus_fb) > 0
    assert all(s["source"] == "fallback" for s in skus_fb)


def test_load_catalog_offline_fallback_all_targets(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "CATALOG_CACHE_DIR", tmp_path)
    monkeypatch.setattr(ac, "_build_pg_from_retail", lambda region: (_ for _ in ()).throw(OSError("offline")))
    monkeypatch.setattr(ac, "_build_sql_mi_from_retail", lambda region: (_ for _ in ()).throw(OSError("offline")))
    monkeypatch.setattr(ac, "_build_oracle_vm_from_retail", lambda region: (_ for _ in ()).throw(OSError("offline")))
    monkeypatch.setattr(ac, "_build_oracle_paas_from_public", lambda: (_ for _ in ()).throw(OSError("offline")))

    for target in (ac.TARGET_POSTGRESQL, ac.TARGET_SQL_MI, ac.TARGET_ORACLE_PAAS, ac.TARGET_ORACLE_VM):
        skus, src = ac.load_catalog(target, "canadacentral", auth_state=None)
        assert src == "fallback"
        assert len(skus) > 0
        assert all(s["target"] == target for s in skus)


def test_infer_cpu_meta_enrich_and_available_options():
    # PostgreSQL: Intel v5, AMD v5, Intel v6, Burstable
    pg_skus = [
        {"target": ac.TARGET_POSTGRESQL, "sku": "Standard_D4ds_v5", "tier": "General Purpose", "family": "D-Series v5"},
        {"target": ac.TARGET_POSTGRESQL, "sku": "Standard_D4ads_v5", "tier": "General Purpose", "family": "D-Series v5 (AMD)"},
        {"target": ac.TARGET_POSTGRESQL, "sku": "Standard_D4ds_v6", "tier": "General Purpose", "family": "D-Series v6"},
        {"target": ac.TARGET_POSTGRESQL, "sku": "Standard_B2ms", "tier": "Burstable", "family": "B-Series"},
    ]
    assert ac.infer_cpu_meta(pg_skus[0]) == ("Intel", "v5")
    assert ac.infer_cpu_meta(pg_skus[1]) == ("AMD", "v5")
    assert ac.infer_cpu_meta(pg_skus[2]) == ("Intel", "v6")
    assert ac.infer_cpu_meta(pg_skus[3]) == ("Intel", "B-Series")
    pg_archs, pg_gens = ac.available_cpu_options(pg_skus)
    assert pg_archs == ["AMD", "Intel"]
    assert pg_gens == ["v6", "v5", "B-Series"]

    # SQL MI: Gen5, Premium-series, Premium-series Memory-optimized
    mi_skus = [
        {"target": ac.TARGET_SQL_MI, "sku": "GP_Gen5_4", "family": "Standard-series (Gen5)", "meta": {"hardware_family": "Gen5"}},
        {"target": ac.TARGET_SQL_MI, "sku": "GP_PremiumSeries_8", "family": "Premium-series", "meta": {"hardware_family": "PremiumSeries"}},
        {"target": ac.TARGET_SQL_MI, "sku": "BC_PremiumSeriesMemoryOptimized_16", "family": "Premium-series Memory-optimized",
         "meta": {"hardware_family": "PremiumSeriesMemoryOptimized"}},
    ]
    assert [ac.infer_cpu_meta(s) for s in mi_skus] == [
        ("Intel", "Gen5"),
        ("Intel", "Premium-series"),
        ("Intel", "Premium-series Memory-optimized"),
    ]
    assert ac.available_cpu_options(mi_skus) == (["Intel"], ["Gen5", "Premium-series", "Premium-series Memory-optimized"])

    # Oracle on Azure VMs: Intel vs AMD, constrained-core
    vm_skus = [
        {"target": ac.TARGET_ORACLE_VM, "sku": "Standard_E16-4ds_v5", "family": "Eds_v5"},
        {"target": ac.TARGET_ORACLE_VM, "sku": "Standard_E16-4ads_v5", "family": "Eads_v5"},
        {"target": ac.TARGET_ORACLE_VM, "sku": "Standard_E8bds_v6", "family": "Ebds_v6"},
    ]
    assert [ac.infer_cpu_meta(s) for s in vm_skus] == [("Intel", "v5"), ("AMD", "v5"), ("Intel", "v6")]
    enriched_vms = ac.enrich_catalog_cpu_meta(vm_skus)
    assert all(s.get("cpu_arch") and s.get("series_gen") for s in enriched_vms)

    # Oracle Database@Azure: Autonomous Serverless, Exadata X9M, Exadata X11M
    ora_skus = [
        {"target": ac.TARGET_ORACLE_PAAS, "sku": "ADB-S_4ECPU", "family": "Oracle Database@Azure (ECPU)",
         "meta": {"deployment": "autonomous_serverless"}},
        {"target": ac.TARGET_ORACLE_PAAS, "sku": "Exadata.X9M.Quarter", "family": "Exadata X9M", "meta": {"deployment": "exadata"}},
        {"target": ac.TARGET_ORACLE_PAAS, "sku": "Exadata.X11M.Quarter", "family": "Exadata X11M", "meta": {"deployment": "exadata"}},
    ]
    assert [ac.infer_cpu_meta(s) for s in ora_skus] == [
        ("Managed", "Autonomous Serverless"),
        ("Intel", "Exadata X9M"),
        ("AMD", "Exadata X11M"),
    ]
    ora_archs, ora_gens = ac.available_cpu_options(ora_skus)
    assert ora_archs == ["AMD", "Intel", "Managed"]
    assert ora_gens == ["Autonomous Serverless", "Exadata X11M", "Exadata X9M"]


def test_filter_catalog_by_cpu_pref():
    catalog = [
        {"target": ac.TARGET_POSTGRESQL, "sku": "Standard_D4ds_v5", "tier": "General Purpose", "family": "D-Series v5"},
        {"target": ac.TARGET_POSTGRESQL, "sku": "Standard_D4ads_v5", "tier": "General Purpose", "family": "D-Series v5 (AMD)"},
        {"target": ac.TARGET_POSTGRESQL, "sku": "Standard_D4ds_v6", "tier": "General Purpose", "family": "D-Series v6"},
    ]

    # Auto returns all with no note
    all_skus, note = ac.filter_catalog_by_cpu_pref(catalog, "Auto", "Auto")
    assert len(all_skus) == 3 and note is None

    # Exact match
    exact, note = ac.filter_catalog_by_cpu_pref(catalog, "AMD", "v5")
    assert [s["sku"] for s in exact] == ["Standard_D4ads_v5"] and note is None

    # Relaxed fallback: series-only (no AMD in v6, so returns Intel v6 with note)
    series_fb, note = ac.filter_catalog_by_cpu_pref(catalog, "AMD", "v6")
    assert [s["sku"] for s in series_fb] == ["Standard_D4ds_v6"]
    assert note and "AMD" in note and "v6" in note

    # Relaxed fallback: arch-only (v7 absent, so returns AMD v5 with note)
    arch_fb, note = ac.filter_catalog_by_cpu_pref(catalog, "AMD", "v7")
    assert [s["sku"] for s in arch_fb] == ["Standard_D4ads_v5"]
    assert note and "AMD" in note and "v7" in note

    # Full fallback when neither arch nor series exists
    full_fb, note = ac.filter_catalog_by_cpu_pref(catalog, "ARM", "v9")
    assert len(full_fb) == 3
    assert note and "ARM" in note and "v9" in note


def test_portal_aligned_fallback_catalogs():
    # SQL MI: exact Gen5 vs PremiumSeries vCore ticks & canadaeast zone_redundant=False
    mi_cc = ac._fallback_catalog(ac.TARGET_SQL_MI, region="canadacentral")
    gen5_vc = sorted({s["vcpus"] for s in mi_cc if s["tier"] == "General Purpose" and s["meta"]["hardware_family"] == "Gen5"})
    prem_vc = sorted({s["vcpus"] for s in mi_cc if s["tier"] == "General Purpose" and s["meta"]["hardware_family"] == "PremiumSeries"})
    assert gen5_vc == [4, 8, 16, 24, 32, 40, 64, 80]
    assert prem_vc == [4, 6, 8, 10, 12, 16, 20, 24, 32, 40, 48, 56, 64, 80, 96, 128]
    assert all(s["zone_redundant"] is True for s in mi_cc)
    mi_ce = ac._fallback_catalog(ac.TARGET_SQL_MI, region="canadaeast")
    assert all(s["zone_redundant"] is False for s in mi_ce)

    # Oracle Database@Azure: 2-512 ECPU steps and has_iops_slider=False
    ora_paas = ac._fallback_catalog(ac.TARGET_ORACLE_PAAS)
    adb = [s for s in ora_paas if s["meta"].get("deployment") == "autonomous_serverless"]
    ecpus = [s["vcpus"] for s in adb]
    assert ecpus[0] == 2 and ecpus[-1] == 512 and 384 in ecpus
    assert all(s["meta"]["has_iops_slider"] is False for s in adb)

    # Oracle on Azure VMs: Ebdsv5 uncached IOPS ceilings (20k-230k) & M-series fallback entries
    assert ac._ORACLE_VM_IOPS_EBDSV5 == {4: 20000, 8: 40000, 16: 70000, 32: 140000, 64: 230000}
    ora_vm = {s["sku"]: s for s in ac._fallback_catalog(ac.TARGET_ORACLE_VM)}
    assert ora_vm["Standard_E32bds_v5"]["max_iops"] == 140000
    assert ora_vm["Standard_E64bds_v5"]["max_iops"] == 230000
    for m_sku, expected_iops in (("Standard_M8ms", 5000), ("Standard_M16ms", 10000), ("Standard_M32ls", 20000), ("Standard_M64ms", 40000)):
        assert m_sku in ora_vm
        assert ora_vm[m_sku]["family"] == "M-series"
        assert ora_vm[m_sku]["max_iops"] == expected_iops
