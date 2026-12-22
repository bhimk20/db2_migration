"""Unit tests for core/html_report.py and SQL MI compute_only/license fields in core/azure_pricing.py."""

import json
import re
from typing import Any, Dict, Optional

import pandas as pd
import pytest

from core import azure_pricing as ap
from core.azure_catalog import (
    TARGET_ORACLE_PAAS,
    TARGET_ORACLE_VM,
    TARGET_POSTGRESQL,
    TARGET_SQL_MI,
)
from core.html_report import (
    _build_findings,
    _extract_cost_entry,
    _recommended_why_col,
    generate_assessment_html_report,
)


# ---------------- FIXTURES & HELPERS ----------------

def _sample_recs() -> Dict[str, Dict[str, Any]]:
    return {
        TARGET_POSTGRESQL: {
            "recommended_sku": {
                "sku": "Standard_D4ds_v5",
                "tier": "General Purpose",
                "family": "Ddsv5",
                "cpu_arch": "x86",
                "series_gen": "D-Series v5",
                "processor": "Intel Xeon Platinum 8370C",
                "vcpus": 4,
                "memory_gib": 16,
            },
            "target_storage_gib": 256,
            "effective_iops": 4000,
            "extra_iops_to_buy": 1000,
            "ha_enabled": True,
            "reasoning": {
                "compute_sizing": {"sku_ram_gib": 16, "summary": "4 vCores matched to peak CPU."},
                "storage_sizing": {"vm_iops_cap": 6400, "summary": "256 GiB Premium SSD v2."},
                "high_availability": {"mode": "Zone-Redundant HA"},
            },
        },
        TARGET_SQL_MI: {
            "recommended_sku": {
                "sku": "GP_Gen5_4",
                "tier": "General Purpose",
                "family": "Gen5",
                "cpu_arch": "x86",
                "series_gen": "Gen5",
                "processor": "Intel Broadwell",
                "vcpus": 4,
                "memory_gib": 20.4,
                "meta": {"hardware_family": "Gen5"},
            },
            "target_storage_gib": 256,
            "effective_iops": 3000,
            "extra_iops_to_buy": 500,
            "ha_enabled": True,
            "reasoning": {
                "compute_sizing": {"sku_ram_gib": 20.4, "summary": "4 vCores Gen5."},
                "storage_sizing": {"vm_iops_cap": 5000, "summary": "256 GiB Next-gen GP."},
                "high_availability": {"mode": "Zone-Redundant HA"},
            },
        },
        TARGET_ORACLE_PAAS: {
            "recommended_sku": {
                "sku": "ADB_Serverless_4ECPU",
                "tier": "Autonomous Serverless",
                "family": "Autonomous",
                "cpu_arch": "x86",
                "series_gen": "Serverless",
                "processor": "AMD EPYC",
                "vcpus": 4,
                "memory_gib": 16,
            },
            "target_storage_gib": 256,
            "effective_iops": 0,
            "ha_enabled": True,
            "reasoning": {
                "compute_sizing": {"sku_ram_gib": 16, "summary": "4 ECPUs serverless."},
                "storage_sizing": {"vm_iops_cap": 10000, "summary": "256 GiB Exadata storage."},
                "high_availability": {"mode": "Autonomous Data Guard"},
            },
        },
        TARGET_ORACLE_VM: {
            "recommended_sku": {
                "sku": "Standard_E16-4ds_v5",
                "tier": "Memory Optimized",
                "family": "Edsv5",
                "cpu_arch": "x86",
                "series_gen": "E-Series v5",
                "processor": "Intel Ice Lake",
                "vcpus": 4,
                "memory_gib": 128,
            },
            "target_storage_gib": 256,
            "effective_iops": 4000,
            "extra_iops_to_buy": 1000,
            "ha_enabled": True,
            "reasoning": {
                "compute_sizing": {"sku_ram_gib": 128, "summary": "Constrained-core E16-4ds_v5."},
                "storage_sizing": {"vm_iops_cap": 12800, "summary": "256 GiB Premium SSD v2."},
                "high_availability": {"mode": "Oracle Data Guard"},
            },
        },
    }


def _sample_prices_by_target() -> Dict[str, Dict[str, Any]]:
    return {
        TARGET_POSTGRESQL: {
            "compute": {"Ddsv5": {"payg": 0.10, "1y": 550.0, "3y": 1100.0}},
            "burstable": {},
            "storage_gib": 0.15,
            "iops": 0.01,
            "egress": [],
        },
        TARGET_SQL_MI: {
            "compute": {("General Purpose", "Gen5"): {"payg": 0.25, "1y": 1400.0, "3y": 2800.0}},
            "zr_compute": {("General Purpose", "Gen5"): 0.10},
            "license": {"General Purpose": 0.20},
            "storage_gib": {"General Purpose": 0.18},
            "zr_storage_gib": {"General Purpose": 0.36},
            "iops": 0.01,
            "addl_memory": {"General Purpose": 0.02},
        },
        TARGET_ORACLE_PAAS: {
            "ecpu_li": 0.40,
            "ecpu_byol": 0.15,
            "storage_gib": 0.12,
        },
        TARGET_ORACLE_VM: {
            "vms": {"Standard_E16-4ds_v5": {"payg": 1.20, "1y": 7000.0, "3y": 14000.0}},
            "storage_gib": 0.11,
            "iops": 0.0068,
        },
    }


def _make_cost_fn(prices_by_target: Dict[str, Dict[str, Any]]):
    def _cost_fn(
        rec: Dict[str, Any],
        region: str,
        model: str,
        *,
        warn: bool = False,
        target: str = TARGET_POSTGRESQL,
        ahb: bool = False,
        oracle_byol: bool = False,
        sql_license_mode: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        return ap.estimate_target_cost(
            target,
            rec,
            prices_by_target[target],
            model=model,
            ahb=ahb,
            oracle_byol=oracle_byol,
            sql_license_mode=sql_license_mode,
        )

    return _cost_fn


def _sample_servers_df() -> pd.DataFrame:
    return pd.DataFrame([
        {
            "Server FQDN": "db2-prod-01.corp.local",
            "Environment": "Production",
            "OS": "RHEL 8",
            "vCPUs": 8,
            "RAM (GB)": 64.0,
            "Allocated Disk (GB)": 200.0,
            "In-Use Disk (GB)": 140.0,
        }
    ])


def _extract_embedded_json(html_doc: str) -> Dict[str, Any]:
    match = re.search(
        r'<script id="report-data" type="application/json">(.*?)</script>',
        html_doc,
        flags=re.DOTALL,
    )
    assert match is not None, "Missing <script id='report-data' type='application/json'> tag"
    return json.loads(match.group(1))


# ---------------- AZURE PRICING: SQL MI compute_only & license ----------------

def test_sql_mi_compute_only_and_license_fields():
    prices = _sample_prices_by_target()[TARGET_SQL_MI]
    rec = _sample_recs()[TARGET_SQL_MI]

    payg = ap.estimate_target_cost(TARGET_SQL_MI, rec, prices, model="payg", ahb=False, sql_license_mode="payg")
    ahb = ap.estimate_target_cost(TARGET_SQL_MI, rec, prices, model="payg", ahb=True, sql_license_mode="ahb")
    failover = ap.estimate_target_cost(
        TARGET_SQL_MI, rec, prices, model="payg", ahb=False, sql_license_mode="failover_rights"
    )

    assert payg["license"] > 0
    assert payg["license"] == pytest.approx(4 * 0.20 * ap.HOURS_PER_MONTH)
    assert payg["compute_only"] > 0
    assert payg["compute"] == pytest.approx(payg["compute_only"] + payg["license"])

    assert ahb["license"] == 0.0
    assert ahb["compute_only"] == pytest.approx(payg["compute_only"])
    assert ahb["compute"] == pytest.approx(ahb["compute_only"])
    assert ahb["monthly"] == pytest.approx(payg["monthly"] - payg["license"])

    assert failover["license"] == 0.0
    assert failover["compute_only"] == pytest.approx(payg["compute_only"])
    assert failover["compute"] == pytest.approx(failover["compute_only"])
    assert any("Failover Rights" in n for n in failover["notes"])


def test_sql_mi_reserved_preserves_license_split():
    prices = _sample_prices_by_target()[TARGET_SQL_MI]
    rec = _sample_recs()[TARGET_SQL_MI]

    r1y_payg_lic = ap.estimate_target_cost(TARGET_SQL_MI, rec, prices, model="1y", ahb=False)
    r1y_ahb = ap.estimate_target_cost(TARGET_SQL_MI, rec, prices, model="1y", ahb=True)

    assert r1y_payg_lic["model"] == "1y"
    assert r1y_payg_lic["license"] == pytest.approx(4 * 0.20 * ap.HOURS_PER_MONTH)
    assert r1y_payg_lic["compute"] == pytest.approx(r1y_payg_lic["compute_only"] + r1y_payg_lic["license"])
    assert r1y_ahb["license"] == 0.0
    assert r1y_ahb["compute_only"] == pytest.approx(r1y_payg_lic["compute_only"])


# ---------------- HTML REPORT GENERATION TESTS ----------------

def test_standalone_html5_and_embedded_json_payload():
    html_doc = generate_assessment_html_report(
        app_info={"Application Number": "APP-1042", "Name": "Core Billing", "Owner": "Finance IT"},
        servers_df=_sample_servers_df(),
        total_domain_servers=3,
        chosen_target=TARGET_POSTGRESQL,
        all_targets_recs=_sample_recs(),
        catalog_sources={TARGET_POSTGRESQL: "Live Azure API"},
        cost_fn=_make_cost_fn(_sample_prices_by_target()),
        region="canadacentral",
        initial_model="1y",
        initial_sql_license="Azure Hybrid Benefit",
        initial_oracle_byol=True,
        is_production=True,
        ha_enabled=True,
        chosen_domain="Billing",
        source_engine="IBM Db2",
        source_cpu_profile={"summary": "POWER9 8-core"},
        n_measured_inputs=4,
        measured_inputs={"Peak CPU %": "62%"},
    )

    assert html_doc.lstrip().startswith("<!DOCTYPE html>")
    assert '<html lang="en">' in html_doc
    assert "</html>" in html_doc
    assert "<title>Azure Migration Assessment Report - APP-1042 (Core Billing)</title>" in html_doc
    assert "__TITLE__" not in html_doc
    assert "__BRAND__" not in html_doc
    assert "__DATA_JSON__" not in html_doc

    data = _extract_embedded_json(html_doc)
    assert data["app_num"] == "APP-1042"
    assert data["app_name"] == "Core Billing"
    assert data["region"] == "canadacentral"
    assert data["currency"] == "CAD"
    assert data["environment"] == "Production"
    assert data["domain"] == "Billing"
    assert data["servers_selected"] == 1
    assert data["servers_total"] == 3
    assert data["initial_state"] == {"model": "1y", "sql_license": "ahb", "oracle_license": "byol"}

    drawer_labels = {row["label"]: row["value"] for row in data["drawer_rows"]}
    assert drawer_labels["Source CPU / platform"] == "POWER9 8-core"
    assert drawer_labels["Peak CPU %"] == "62%"
    assert drawer_labels["Owner"] == "Finance IT"


@pytest.mark.parametrize(
    "chosen_target",
    [TARGET_POSTGRESQL, TARGET_SQL_MI, TARGET_ORACLE_PAAS, TARGET_ORACLE_VM],
)
def test_all_four_targets_serialized_and_only_chosen_is_recommended(chosen_target: str):
    html_doc = generate_assessment_html_report(
        app_info={"Application Number": "APP-200", "Name": "Claims"},
        servers_df=_sample_servers_df(),
        total_domain_servers=1,
        chosen_target=chosen_target,
        all_targets_recs=_sample_recs(),
        catalog_sources={},
        cost_fn=_make_cost_fn(_sample_prices_by_target()),
        region="canadacentral",
    )

    data = _extract_embedded_json(html_doc)
    targets = data["targets"]
    target_ids = [t["id"] for t in targets]
    assert set(target_ids) == {
        TARGET_POSTGRESQL,
        TARGET_SQL_MI,
        TARGET_ORACLE_PAAS,
        TARGET_ORACLE_VM,
    }
    assert len(targets) == 4

    recommended = [t["id"] for t in targets if t["is_recommended"]]
    assert recommended == [chosen_target]


def test_price_matrix_all_models_and_license_modes():
    html_doc = generate_assessment_html_report(
        app_info={"Application Number": "APP-300", "Name": "Ledger"},
        servers_df=_sample_servers_df(),
        total_domain_servers=1,
        chosen_target=TARGET_SQL_MI,
        all_targets_recs=_sample_recs(),
        catalog_sources={},
        cost_fn=_make_cost_fn(_sample_prices_by_target()),
        region="canadacentral",
    )

    data = _extract_embedded_json(html_doc)
    by_id = {t["id"]: t for t in data["targets"]}

    # PostgreSQL & Oracle VM: payg, 1y, 3y
    for tid in (TARGET_POSTGRESQL, TARGET_ORACLE_VM):
        prices = by_id[tid]["prices"]
        assert set(prices.keys()) == {"payg", "1y", "3y"}
        for m in ("payg", "1y", "3y"):
            assert prices[m] is not None
            assert prices[m]["total"] > 0
            assert prices[m]["license"] == 0.0
        assert prices["3y"]["total"] < prices["1y"]["total"] < prices["payg"]["total"]

    # SQL MI: payg/1y/3y x payg/ahb/failover_rights
    mi_prices = by_id[TARGET_SQL_MI]["prices"]
    expected_mi_keys = {
        f"{m}|{lic}"
        for m in ("payg", "1y", "3y")
        for lic in ("payg", "ahb", "failover_rights")
    }
    assert set(mi_prices.keys()) == expected_mi_keys
    for m in ("payg", "1y", "3y"):
        payg_entry = mi_prices[f"{m}|payg"]
        ahb_entry = mi_prices[f"{m}|ahb"]
        fr_entry = mi_prices[f"{m}|failover_rights"]

        assert payg_entry["license"] > 0
        assert ahb_entry["license"] == 0.0
        assert fr_entry["license"] == 0.0

        # compute field stores compute_only (license is separated out)
        assert payg_entry["compute"] == pytest.approx(ahb_entry["compute"])
        assert payg_entry["compute"] == pytest.approx(fr_entry["compute"])
        assert payg_entry["total"] == pytest.approx(
            payg_entry["compute"] + payg_entry["license"] + payg_entry["storage"] + payg_entry["iops"],
            abs=0.05,
        )
        assert ahb_entry["total"] < payg_entry["total"]

    # Oracle Database@Azure: payg/1y/3y x li/byol
    ora_prices = by_id[TARGET_ORACLE_PAAS]["prices"]
    expected_ora_keys = {f"{m}|{lic}" for m in ("payg", "1y", "3y") for lic in ("li", "byol")}
    assert set(ora_prices.keys()) == expected_ora_keys
    for m in ("payg", "1y", "3y"):
        assert ora_prices[f"{m}|byol"]["total"] < ora_prices[f"{m}|li"]["total"]
        assert ora_prices[f"{m}|li"]["license"] == 0.0


def test_html_escaping_and_safe_json_embedding():
    xss_payload = '</script><script>alert(1)</script><img src=x onerror="alert(2)">'
    servers_df = pd.DataFrame([
        {
            "Server FQDN": f"srv-{xss_payload}.corp.local",
            "Environment": "Production",
            "OS": "Linux",
            "vCPUs": 4,
            "RAM (GB)": 32.0,
            "Allocated Disk (GB)": 100.0,
            "In-Use Disk (GB)": 80.0,
        }
    ])

    html_doc = generate_assessment_html_report(
        app_info={"Application Number": f"APP-{xss_payload}", "Name": xss_payload},
        servers_df=servers_df,
        total_domain_servers=1,
        chosen_target=TARGET_POSTGRESQL,
        all_targets_recs=_sample_recs(),
        catalog_sources={},
        cost_fn=_make_cost_fn(_sample_prices_by_target()),
        region="canadacentral",
        brand_label=f"Brand {xss_payload}",
    )

    # Raw </script><script> must never appear in the generated HTML
    assert "</script><script>alert(1)</script>" not in html_doc
    assert "<script>alert(1)</script>" not in html_doc

    # <title> and brand must be HTML-escaped
    title_match = re.search(r"<title>(.*?)</title>", html_doc, flags=re.DOTALL)
    assert title_match is not None
    assert "<script>" not in title_match.group(1)
    assert "&lt;/script&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in title_match.group(1)

    # Embedded JSON payload must remain valid JSON and preserve original string values
    data = _extract_embedded_json(html_doc)
    assert data["app_name"] == xss_payload
    assert data["brand_label"] == f"Brand {xss_payload}"
    pg_target = next(t for t in data["targets"] if t["id"] == TARGET_POSTGRESQL)
    assert pg_target["servers"][0]["fqdn"] == f"srv-{xss_payload}.corp.local"


def test_graceful_handling_when_cost_fn_returns_none():
    html_doc = generate_assessment_html_report(
        app_info={"Application Number": "APP-404", "Name": "Offline App"},
        servers_df=_sample_servers_df(),
        total_domain_servers=1,
        chosen_target=TARGET_POSTGRESQL,
        all_targets_recs=_sample_recs(),
        catalog_sources={},
        cost_fn=lambda *args, **kwargs: None,
        region="canadacentral",
    )

    data = _extract_embedded_json(html_doc)
    assert len(data["targets"]) == 4
    for target in data["targets"]:
        assert target["prices"]
        assert all(val is None for val in target["prices"].values())


def test_multiple_servers_with_per_server_recommend_fn():
    servers_df = pd.DataFrame([
        {
            "Server FQDN": "db-small.corp.local",
            "Environment": "Production",
            "OS": "RHEL 8",
            "vCPUs": 4,
            "RAM (GB)": 32.0,
            "Allocated Disk (GB)": 120.0,
            "In-Use Disk (GB)": 90.0,
        },
        {
            "Server FQDN": "db-large.corp.local",
            "Environment": "Production",
            "OS": "RHEL 8",
            "vCPUs": 16,
            "RAM (GB)": 128.0,
            "Allocated Disk (GB)": 0.0,  # forces fallback to In-Use Disk (GB)
            "In-Use Disk (GB)": 600.0,
        },
    ])

    calls = []

    def per_server_rec(target_id: str, vcpus: float, ram_gb: float, disk_gb: float) -> Dict[str, Any]:
        calls.append((target_id, vcpus, ram_gb, disk_gb))
        is_large = vcpus >= 16
        return {
            "recommended_sku": {
                "sku": f"{target_id}_{'large' if is_large else 'small'}",
                "tier": "Memory Optimized" if is_large else "General Purpose",
                "vcpus": 16 if is_large else 4,
                "memory_gib": 128 if is_large else 32,
            },
            "target_storage_gib": int(disk_gb * 1.25),
            "ha_enabled": True,
            "capacity_warning": "High load" if is_large else None,
            "reasoning": {
                "compute_sizing": {"sku_ram_gib": 128 if is_large else 32},
                "high_availability": {"mode": "Zone-Redundant HA"},
            },
        }

    html_doc = generate_assessment_html_report(
        app_info={"Application Number": "APP-500", "Name": "Multi Node"},
        servers_df=servers_df,
        total_domain_servers=2,
        chosen_target=TARGET_POSTGRESQL,
        all_targets_recs=_sample_recs(),
        catalog_sources={},
        cost_fn=_make_cost_fn(_sample_prices_by_target()),
        region="canadacentral",
        per_server_recommend_fn=per_server_rec,
    )

    # Called 2 servers x 4 targets = 8 times
    assert len(calls) == 8
    # Verify disk fallback to In-Use Disk (600.0) when Allocated Disk is 0.0
    assert (TARGET_POSTGRESQL, 16.0, 128.0, 600.0) in calls

    data = _extract_embedded_json(html_doc)
    assert data["servers_selected"] == 2
    assert data["total_vcpus"] == 20
    assert data["total_ram_gb"] == 160.0

    pg = next(t for t in data["targets"] if t["id"] == TARGET_POSTGRESQL)
    assert len(pg["servers"]) == 2
    assert pg["servers"][0]["fqdn"] == "db-small.corp.local"
    assert pg["servers"][0]["sku"] == "postgresql_small"
    assert pg["servers"][0]["storage_gib"] == 150
    assert pg["servers"][0]["status"] == "Ready"

    assert pg["servers"][1]["fqdn"] == "db-large.corp.local"
    assert pg["servers"][1]["sku"] == "postgresql_large"
    assert pg["servers"][1]["source_disk_gb"] == 600.0
    assert pg["servers"][1]["storage_gib"] == 750
    assert pg["servers"][1]["status"] == "Ready with conditions"
    assert pg["servers_ready"] == 1
    assert pg["servers_cond"] == 1


def test_findings_selected_options_and_helper_edge_cases():
    recs = _sample_recs()
    selected_options = {
        "conservative": {"label": "Conservative", "note": "Full headroom", "rec": recs[TARGET_POSTGRESQL]},
        "lean": {"label": "Lean", "note": "Tighter fit", "rec": recs[TARGET_POSTGRESQL]},
    }

    html_doc = generate_assessment_html_report(
        app_info={"Application Number": "APP-600", "Name": "Options App"},
        servers_df=_sample_servers_df(),
        total_domain_servers=1,
        chosen_target=TARGET_POSTGRESQL,
        all_targets_recs=recs,
        catalog_sources={},
        cost_fn=_make_cost_fn(_sample_prices_by_target()),
        region="canadacentral",
        selected_options=selected_options,
        baseline_sku="Standard_D8ds_v5",
    )
    data = _extract_embedded_json(html_doc)
    by_id = {t["id"]: t for t in data["targets"]}
    assert len(by_id[TARGET_POSTGRESQL]["sizing_options"]) == 2
    assert by_id[TARGET_POSTGRESQL]["baseline_sku"] == "Standard_D8ds_v5"
    assert by_id[TARGET_SQL_MI]["sizing_options"] == []
    assert by_id[TARGET_SQL_MI]["baseline_sku"] is None

    # Direct helper checks
    assert _extract_cost_entry(None, TARGET_POSTGRESQL) is None
    assert _recommended_why_col(TARGET_POSTGRESQL, {"tier": "Burstable"}, False) == 0
    assert _recommended_why_col(TARGET_SQL_MI, {"tier": "Business Critical"}, False) == 2
    assert _recommended_why_col(TARGET_ORACLE_PAAS, {"tier": "Autonomous"}, True) == 1
    assert _recommended_why_col(TARGET_ORACLE_VM, {"sku": "Standard_E16-4ds_v5"}, False) == 2

    findings = _build_findings(
        TARGET_ORACLE_VM,
        {
            "recommended_sku": {"tier": "Burstable"},
            "capacity_warning": "Exceeds max vCPUs",
            "connections": {"pct": 92, "message": "Connections near limit"},
            "extra_iops_to_buy": 2000,
            "cpu_pref_note": "AMD preferred",
            "ha_enabled": False,
            "reasoning": {"storage_sizing": {}},
        },
        is_production=True,
    )
    categories = {f["category"] for f in findings}
    assert {"Capacity", "Compute tier", "Connections", "Storage & IOPS", "CPU preference", "Licensing", "High availability"} <= categories
