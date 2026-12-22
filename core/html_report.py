"""Self-contained interactive HTML Azure Migration Assessment Report generator.

Pure Python stdlib (no Streamlit, no external template dependencies). Produces a single
offline-ready `.html` file modeled on Microsoft's Azure SQL Migration Assessment report:
- Overview side-by-side comparison matrix across all 4 Azure database targets
- Live interactive pricing switches (Pay-as-you-go / 1Y / 3Y Reserved, SQL License, Oracle BYOL)
- Slide-over Application & Source Details drawer
- "Why this tier / series?" comparison modal
- Per-target Detailed Assessment view with 3 tabs (Server sizing, Findings & rationale, Target configuration)
"""

from __future__ import annotations

import datetime
import html
import json
from typing import Any, Callable, Dict, List, Optional

import pandas as pd

from core.azure_catalog import (
    TARGET_ORACLE_PAAS,
    TARGET_ORACLE_VM,
    TARGET_POSTGRESQL,
    TARGET_SQL_DB,
    TARGET_SQL_MI,
)
from core.target_recommender import TARGETS

# Qualitative operational & scaling comparison metadata per target (matches reference table rows)
_TARGET_QUALITATIVE: Dict[str, Dict[str, Any]] = {
    TARGET_POSTGRESQL: {
        "deployment_type": "PaaS",
        "short_name": "Azure PostgreSQL",
        "op_ease": {"level": "High", "pct": 95, "color": "high"},
        "backups": "Automated point-in-time restore (up to 35 days)",
        "infrastructure": "Fully managed PaaS; no OS patching or DB license fee",
        "compute": "Managed Flexible Server compute with Burstable, GP & MO tiers",
        "scale_ease": {"level": "High", "pct": 90, "color": "high"},
        "compute_scale": "Online vertical vCore scaling with brief failover",
        "storage_scale": "Auto-grow up to 32 TiB on Premium SSD v2 (independent IOPS)",
        "read_scale": "Up to 5 read replicas across zones or regions",
        "why_title": "Why Azure Database for PostgreSQL Flexible Server?",
        "why_subtitle": "Open-source managed PaaS with zero database license fees and independent storage/IOPS scaling.",
        "why_columns": ["Burstable (B-Series)", "General Purpose (D-Series)", "Memory Optimized (E-Series)"],
        "why_rows": [
            ("License cost", "No DB license fee", "No DB license fee", "No DB license fee"),
            ("RAM / vCore", "1–4 GiB/vCore", "4 GiB/vCore", "8 GiB/vCore"),
            ("Storage", "Premium SSD (v1)", "Premium SSD v2 (up to 32 TiB)", "Premium SSD v2 (up to 32 TiB)"),
            ("Zone-Redundant HA", "Not supported", "Supported (same/cross-zone)", "Supported (same/cross-zone)"),
            ("Best for", "Dev/test & intermittent workloads", "Balanced production OLTP", "Memory-intensive & high-IOPS OLTP"),
        ],
    },
    TARGET_SQL_DB: {
        "deployment_type": "PaaS",
        "short_name": "Azure SQL DB",
        "op_ease": {"level": "High", "pct": 95, "color": "high"},
        "backups": "Rapid automated point-in-time restore (up to 35 days)",
        "infrastructure": "Fully managed PaaS database; no OS or instance management",
        "compute": "Managed vCore compute across General Purpose, Hyperscale & Business Critical",
        "scale_ease": {"level": "High", "pct": 95, "color": "high"},
        "compute_scale": "Fast online vertical vCore scaling",
        "storage_scale": "Up to 4 TB (GP/BC) or 100 TB auto-grow on Hyperscale",
        "read_scale": "Up to 30 named read replicas on Hyperscale; 1 built-in on BC",
        "why_title": "Why Azure SQL Database (PaaS)?",
        "why_subtitle": "Fully managed SQL PaaS with independent compute & storage scaling on Hyperscale and Azure Hybrid Benefit savings.",
        "why_columns": ["General Purpose (Gen5)", "Hyperscale (Gen5 / Premium)", "Business Critical (Gen5)"],
        "why_rows": [
            ("SQL license", "PAYG / AHB / Failover Rights", "PAYG / AHB / Failover Rights", "PAYG / AHB / Failover Rights"),
            ("Architecture", "Remote premium storage", "Distributed storage + fast snapshot backup", "Local SSD for lowest latency"),
            ("Max storage", "4 TB", "100 TB", "4 TB"),
            ("Read replicas", "None", "Up to 30 named replicas", "1 built-in readable secondary"),
            ("Best for", "General OLTP workloads", "Rapid growth & large databases", "Low-latency OLTP & high IOPS"),
        ],
    },
    TARGET_SQL_MI: {
        "deployment_type": "PaaS",
        "short_name": "Azure SQL MI",
        "op_ease": {"level": "Medium", "pct": 60, "color": "med"},
        "backups": "Automated backups & point-in-time restore; duration depends on size",
        "infrastructure": "Managed instance infrastructure with near-100% SQL Server compatibility",
        "compute": "Managed instance-level compute (Gen5 & Premium-series Intel Ice Lake)",
        "scale_ease": {"level": "Medium", "pct": 60, "color": "med"},
        "compute_scale": "Vertical vCore & flexible memory scaling at instance level",
        "storage_scale": "User-initiated scaling up to 16 TB (Next-gen GP) / 16 TB (BC)",
        "read_scale": "1 built-in readable secondary on Business Critical; Failover Groups",
        "why_title": "Why Azure SQL Managed Instance?",
        "why_subtitle": "Managed PaaS with instance-scoped features, flexible memory on Premium-series, and Azure Hybrid Benefit savings.",
        "why_columns": ["General Purpose (Gen5)", "General Purpose (Premium-series)", "Business Critical (Premium-series)"],
        "why_rows": [
            ("SQL license", "PAYG / AHB / Failover Rights", "PAYG / AHB / Failover Rights", "PAYG / AHB / Failover Rights"),
            ("Processor", "Intel Broadwell (5.1 GB/vCore)", "Intel Ice Lake (7–12 GB/vCore)", "Intel Ice Lake (7–13.6 GB/vCore)"),
            ("Storage & IOPS", "Remote storage + IOPS slider", "Remote storage + IOPS slider", "Local NVMe SSD (4,000 IOPS/vCore)"),
            ("Read scale-out", "Via Failover Groups", "Via Failover Groups", "1 built-in readable secondary"),
            ("Best for", "Standard business workloads", "Modern OLTP needing flexible RAM", "Low-latency OLTP & high IOPS"),
        ],
    },
    TARGET_ORACLE_PAAS: {
        "deployment_type": "PaaS",
        "short_name": "Oracle Database@Azure",
        "op_ease": {"level": "High", "pct": 90, "color": "high"},
        "backups": "Fully automated OCI-managed backups & instant cloning",
        "infrastructure": "Oracle-managed Exadata hardware running natively inside Azure datacenters",
        "compute": "Serverless ECPU auto-scaling (2–512 ECPUs) with License Included or BYOL",
        "scale_ease": {"level": "High", "pct": 92, "color": "high"},
        "compute_scale": "Elastic online ECPU scaling (up to 3x auto-scale)",
        "storage_scale": "Online Exadata storage expansion (20 GiB to 384 TB)",
        "read_scale": "Autonomous Data Guard & refreshable read-only clones",
        "why_title": "Why Oracle Database@Azure?",
        "why_subtitle": "Native Oracle Exadata & Autonomous Database running in Azure regions with lowest latency to Azure apps.",
        "why_columns": ["Autonomous Serverless (LI)", "Autonomous Serverless (BYOL)", "Exadata Dedicated (X9M/X11M)"],
        "why_rows": [
            ("Oracle license", "License Included in ECPU rate", "Bring Your Own License (BYOL)", "Bring Your Own License (BYOL)"),
            ("Management", "Autonomous self-patching & tuning", "Autonomous self-patching & tuning", "Co-managed Exadata infrastructure"),
            ("Scaling", "2–512 ECPUs (elastic)", "2–512 ECPUs (elastic)", "Dedicated cluster ECPU/OCPU scaling"),
            ("High Availability", "Autonomous Data Guard", "Autonomous Data Guard", "Oracle RAC + Data Guard"),
            ("Best for", "Hands-off Oracle PaaS migration", "Existing Oracle license holders", "Mission-critical large Oracle estates"),
        ],
    },
    TARGET_ORACLE_VM: {
        "deployment_type": "IaaS",
        "short_name": "Oracle on Azure VMs",
        "op_ease": {"level": "Low", "pct": 28, "color": "low"},
        "backups": "Manual RMAN / Azure Backup configuration required",
        "infrastructure": "User-managed OS, Oracle patching, storage layout & Data Guard",
        "compute": "Constrained-core E-series VMs keep RAM/IOPS high while minimizing Oracle cores",
        "scale_ease": {"level": "Low", "pct": 32, "color": "low"},
        "compute_scale": "VM resize requires restart / planned maintenance window",
        "storage_scale": "Attach & stripe Premium SSD v2 data disks manually",
        "read_scale": "Manual Oracle Data Guard standby VM setup",
        "why_title": "Why Constrained-Core Azure VMs for Oracle?",
        "why_subtitle": "Constrained-core VMs (e.g., E16-4ds_v5) expose fewer active vCPUs to cut Oracle processor licensing by up to 75%.",
        "why_columns": ["General Purpose (D-Series)", "Memory Optimized (E-Series)", "Constrained-Core (E-Series)"],
        "why_rows": [
            ("Oracle licensing", "BYOL on all vCPUs", "BYOL on all vCPUs", "BYOL on active constrained vCPUs only"),
            ("RAM per active vCPU", "4 GiB/vCPU", "8 GiB/vCPU", "16–32 GiB per active vCPU"),
            ("Uncached disk IOPS", "Standard (up to 80k)", "High (up to 230k on Ebdsv5)", "Full parent VM IOPS (up to 230k)"),
            ("HA Architecture", "Manual Data Guard (2 VMs)", "Manual Data Guard (2 VMs)", "Manual Data Guard (2 VMs)"),
            ("Best for", "Dev/test or low-RAM Oracle", "High-memory Oracle workloads", "License-optimized production Oracle"),
        ],
    },
}


def _recommended_why_col(target_id: str, sku: Dict[str, Any], oracle_byol: bool) -> int:
    """Returns 0-based index of the highlighted column in the 'Why' comparison modal."""
    tier = (sku.get("tier") or "").lower()
    series = (sku.get("series_gen") or "").lower()
    name = (sku.get("sku") or "").lower()
    if target_id == TARGET_POSTGRESQL:
        if "burstable" in tier:
            return 0
        if "memory" in tier:
            return 2
        return 1
    if target_id == TARGET_SQL_DB:
        if "critical" in tier:
            return 2
        if "hyperscale" in tier:
            return 1
        return 0
    if target_id == TARGET_SQL_MI:
        if "critical" in tier:
            return 2
        if "premium" in series or "pms" in name:
            return 1
        return 0
    if target_id == TARGET_ORACLE_PAAS:
        if "exadata" in tier or "exadata" in name:
            return 2
        return 1 if oracle_byol else 0
    if target_id == TARGET_ORACLE_VM:
        if "-" in name.replace("standard_", ""):
            return 2
        if "_e" in name:
            return 1
        return 0
    return 1


def _build_findings(target_id: str, rec: Dict[str, Any], is_production: bool) -> List[Dict[str, Any]]:
    """Extracts structured sizing warnings & informational notes for one target."""
    findings: List[Dict[str, Any]] = []
    sku = rec["recommended_sku"]
    why = rec.get("reasoning") or {}

    if rec.get("capacity_warning"):
        findings.append({
            "severity": "Warning",
            "category": "Capacity",
            "title": rec["capacity_warning"],
            "impact": 1,
        })
    if sku.get("tier") == "Burstable":
        findings.append({
            "severity": "Warning",
            "category": "Compute tier",
            "title": "Burstable B-Series selected (dev/test only; not supported for production workloads).",
            "impact": 1,
        })
    cn = rec.get("connections")
    if cn and cn.get("pct", 0) > 80:
        findings.append({
            "severity": "Warning",
            "category": "Connections",
            "title": cn.get("message") or "Estimated connections exceed 80% of target SKU limit.",
            "impact": 1,
        })
    if rec.get("extra_iops_to_buy"):
        sto_lbl = "Next-gen General Purpose" if target_id == TARGET_SQL_MI else "Premium SSD v2"
        findings.append({
            "severity": "Info",
            "category": "Storage & IOPS",
            "title": f"Provision approximately {rec['extra_iops_to_buy']:,} extra IOPS on {sto_lbl} (billed separately) to cover peak + 30% headroom.",
            "impact": 1,
        })
    if rec.get("cpu_pref_note"):
        findings.append({
            "severity": "Info",
            "category": "CPU preference",
            "title": rec["cpu_pref_note"],
            "impact": 1,
        })
    if target_id == TARGET_ORACLE_VM:
        findings.append({
            "severity": "Warning",
            "category": "Licensing",
            "title": "Azure infrastructure cost only; Oracle Database software licenses are billed separately (BYOL).",
            "impact": 1,
        })
    if not (why.get("storage_sizing") or {}).get("vm_iops_cap"):
        findings.append({
            "severity": "Info",
            "category": "Storage & IOPS",
            "title": "VM IOPS cap for this SKU is not explicitly published in the local table; verify effective throughput during PoC.",
            "impact": 1,
        })
    if not rec.get("ha_enabled") and is_production:
        findings.append({
            "severity": "Warning",
            "category": "High availability",
            "title": "Zone-Redundant HA is turned off for a production workload; consider enabling HA for SLA protection.",
            "impact": 1,
        })
    return findings


def _extract_cost_entry(cost: Optional[Dict[str, Any]], target_id: str) -> Optional[Dict[str, Any]]:
    """Normalizes one estimate_target_cost() dict into compact JSON for the HTML report."""
    if not cost:
        return None
    if target_id in (TARGET_SQL_DB, TARGET_SQL_MI) and "license" in cost:
        compute_val = float(cost.get("compute_only", cost["compute"]))
        license_val = float(cost.get("license", 0.0))
    else:
        compute_val = float(cost["compute"])
        license_val = 0.0
    return {
        "total": round(float(cost["monthly"]), 2),
        "annual": round(float(cost["annual"]), 2),
        "compute": round(compute_val, 2),
        "storage": round(float(cost["storage"]), 2),
        "iops": round(float(cost.get("iops", 0.0)), 2),
        "license": round(license_val, 2),
        "model_used": cost.get("model", "payg"),
        "savings_pct": round(float(cost.get("savings_pct", 0.0)), 1),
        "notes": list(cost.get("notes") or []),
    }


def _build_price_matrix(
    target_id: str,
    rec: Dict[str, Any],
    region: str,
    cost_fn: Callable[..., Optional[Dict[str, Any]]],
) -> Dict[str, Any]:
    """Pre-computes CAD cost variants for every interactive dropdown/radio combination."""
    models = ("payg", "1y", "3y")
    matrix: Dict[str, Any] = {}

    if target_id in (TARGET_SQL_DB, TARGET_SQL_MI):
        lic_modes = {
            "payg": ("Pay-as-you-go", False),
            "ahb": ("Azure Hybrid Benefit", True),
            "failover_rights": ("Hybrid failover rights", True),
        }
        for m in models:
            for lkey, (llabel, ahb_flag) in lic_modes.items():
                c = cost_fn(
                    rec, region, m, warn=False, target=target_id,
                    ahb=ahb_flag, oracle_byol=False, sql_license_mode=llabel,
                )
                matrix[f"{m}|{lkey}"] = _extract_cost_entry(c, target_id)
    elif target_id == TARGET_ORACLE_PAAS:
        for m in models:
            for okey, byol_flag in (("li", False), ("byol", True)):
                c = cost_fn(
                    rec, region, m, warn=False, target=target_id,
                    ahb=False, oracle_byol=byol_flag, sql_license_mode=None,
                )
                matrix[f"{m}|{okey}"] = _extract_cost_entry(c, target_id)
    else:
        for m in models:
            c = cost_fn(
                rec, region, m, warn=False, target=target_id,
                ahb=False, oracle_byol=False, sql_license_mode=None,
            )
            matrix[m] = _extract_cost_entry(c, target_id)
    return matrix


def _server_rows_for_target(
    servers_df: pd.DataFrame,
    target_id: str,
    recommend_fn: Optional[Callable[..., Dict[str, Any]]],
    target_rec: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Builds per-server sizing rows for the Detailed View 'Server sizing' tab."""
    rows: List[Dict[str, Any]] = []
    unit = TARGETS[target_id]["vcpu_unit"]
    has_warn = bool(target_rec.get("capacity_warning")) or (target_rec["recommended_sku"].get("tier") == "Burstable")
    for _, srow in servers_df.iterrows():
        s_fqdn = str(srow.get("Server FQDN") or srow.get("Hostname") or "Unknown")
        s_env = str(srow.get("Environment") or "—")
        s_os = str(srow.get("OS") or "—")
        s_cpu = float(srow.get("vCPUs") or 0)
        s_ram = float(srow.get("RAM (GB)") or 0)
        s_alloc = float(srow.get("Allocated Disk (GB)") or 0)
        s_inuse = float(srow.get("In-Use Disk (GB)") or 0)
        s_disk = s_alloc if s_alloc > 0 else s_inuse

        if recommend_fn is not None and len(servers_df) > 1:
            s_rec = recommend_fn(target_id, s_cpu, s_ram, s_disk)
        else:
            s_rec = target_rec

        s_sku = s_rec["recommended_sku"]
        s_ram_gib = (s_rec.get("reasoning", {}).get("compute_sizing") or {}).get("sku_ram_gib", s_sku["memory_gib"])
        s_ha = (s_rec.get("reasoning", {}).get("high_availability") or {}).get("mode") or (
            "Zone-Redundant HA" if s_rec.get("ha_enabled") else "Standalone"
        )
        s_warn = bool(s_rec.get("capacity_warning")) or (s_sku.get("tier") == "Burstable") or has_warn
        rows.append({
            "fqdn": s_fqdn,
            "environment": s_env,
            "os": s_os,
            "source_vcpus": int(round(s_cpu)),
            "source_ram_gb": round(s_ram, 1),
            "source_disk_gb": round(s_disk, 1),
            "sku": s_sku["sku"],
            "tier": s_sku["tier"],
            "specs": f"{s_sku['vcpus']} {unit} · {s_ram_gib:g} GiB RAM",
            "storage_gib": int(s_rec["target_storage_gib"]),
            "ha_mode": s_ha,
            "status": "Ready with conditions" if s_warn else "Ready",
        })
    return rows


def generate_assessment_html_report(
    *,
    app_info: Dict[str, Any],
    servers_df: pd.DataFrame,
    total_domain_servers: int,
    chosen_target: str,
    all_targets_recs: Dict[str, Dict[str, Any]],
    catalog_sources: Dict[str, str],
    cost_fn: Callable[..., Optional[Dict[str, Any]]],
    region: str,
    initial_model: str = "payg",
    initial_sql_license: str = "Pay-as-you-go",
    initial_oracle_byol: bool = False,
    is_production: bool = True,
    ha_enabled: bool = True,
    chosen_domain: str = "",
    source_engine: str = "IBM Db2",
    source_cpu_profile: Optional[Dict[str, Any]] = None,
    n_measured_inputs: int = 0,
    measured_inputs: Optional[Dict[str, Any]] = None,
    selected_options: Optional[Dict[str, Any]] = None,
    baseline_sku: Optional[str] = None,
    per_server_recommend_fn: Optional[Callable[[str, float, float, float], Dict[str, Any]]] = None,
    brand_label: str = "Azure Migration Assistant",
) -> str:
    """Generates a standalone interactive HTML Azure Migration Assessment report."""
    generated_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    app_num = str(app_info.get("Application Number") or app_info.get("Number") or "APP")
    app_name = str(app_info.get("Name") or app_info.get("Application Name") or app_num)

    total_vcpus = float(servers_df["vCPUs"].sum()) if "vCPUs" in servers_df.columns else 0.0
    total_ram = float(servers_df["RAM (GB)"].sum()) if "RAM (GB)" in servers_df.columns else 0.0
    total_alloc = float(servers_df["Allocated Disk (GB)"].sum()) if "Allocated Disk (GB)" in servers_df.columns else 0.0
    total_inuse = float(servers_df["In-Use Disk (GB)"].sum()) if "In-Use Disk (GB)" in servers_df.columns else 0.0

    # Map initial SQL license label -> compact key
    sql_lic_map = {
        "Pay-as-you-go": "payg",
        "Azure Hybrid Benefit": "ahb",
        "Hybrid failover rights": "failover_rights",
    }
    init_sql_key = sql_lic_map.get(initial_sql_license, "payg")
    init_ora_key = "byol" if initial_oracle_byol else "li"

    # Build details drawer rows
    drawer_rows: List[Dict[str, str]] = [
        {"label": "Application number", "value": app_num},
        {"label": "Application name", "value": app_name},
        {"label": "Source engine", "value": source_engine or "IBM Db2"},
        {"label": "Workload environment", "value": "Production" if is_production else "Non-production"},
        {"label": "Domain", "value": chosen_domain or "All domains"},
        {"label": "Servers assessed", "value": f"{len(servers_df)} of {max(total_domain_servers, len(servers_df))}"},
        {"label": "Total source vCPUs", "value": f"{total_vcpus:g}"},
        {"label": "Total source RAM (GB)", "value": f"{total_ram:,.1f} GB"},
        {"label": "Total allocated disk (GB)", "value": f"{total_alloc:,.1f} GB"},
        {"label": "Total in-use disk (GB)", "value": f"{total_inuse:,.1f} GB"},
        {"label": "High availability", "value": "Zone-Redundant HA" if ha_enabled else "Standalone / Locally Redundant"},
        {"label": "Assessed Azure region", "value": region},
        {"label": "Measured workload inputs", "value": f"{n_measured_inputs} of 6 provided"},
    ]
    if source_cpu_profile:
        summary_txt = source_cpu_profile.get("summary") or source_cpu_profile.get("architecture") or ""
        if summary_txt:
            drawer_rows.append({"label": "Source CPU / platform", "value": str(summary_txt)})
    if measured_inputs:
        for mlbl, mval in measured_inputs.items():
            if mval is not None and str(mval).strip() != "":
                drawer_rows.append({"label": str(mlbl), "value": str(mval)})
    # Append extra ServiceNow / ARM fields (skip already-shown keys)
    skip_keys = {"Application Number", "Number", "Name", "Application Name"}
    for k_, v_ in app_info.items():
        if k_ not in skip_keys and v_ is not None and str(v_).strip():
            drawer_rows.append({"label": str(k_), "value": str(v_)})

    # Build per-target payloads
    targets_payload: List[Dict[str, Any]] = []
    for tid, tmeta in TARGETS.items():
        rec = all_targets_recs.get(tid)
        if not rec:
            continue
        sku = rec["recommended_sku"]
        why = rec.get("reasoning") or {}
        alloc_ram = (why.get("compute_sizing") or {}).get("sku_ram_gib", sku["memory_gib"])
        ha_mode = (why.get("high_availability") or {}).get("mode") or (
            "Zone-Redundant HA" if rec.get("ha_enabled") else "Standalone"
        )
        qual = _TARGET_QUALITATIVE[tid]
        findings = _build_findings(tid, rec, is_production)
        warn_count = sum(1 for f in findings if f["severity"] == "Warning")
        info_count = sum(1 for f in findings if f["severity"] != "Warning")
        readiness_status = "Ready with conditions" if warn_count > 0 else "Ready"

        srv_rows = _server_rows_for_target(servers_df, tid, per_server_recommend_fn, rec)
        srv_ready = sum(1 for r in srv_rows if r["status"] == "Ready")
        srv_cond = len(srv_rows) - srv_ready

        cpu_rec = rec.get("cpu_recommendation") or {}
        price_matrix = _build_price_matrix(tid, rec, region, cost_fn)

        # Selected target's Conservative/Balanced/Lean options (if Peak CPU % was provided)
        sizing_options_list: List[Dict[str, Any]] = []
        if tid == chosen_target and selected_options and len(selected_options) > 1:
            for opt_key, opt_val in selected_options.items():
                orec = opt_val["rec"]
                osku = orec["recommended_sku"]
                oram = (orec.get("reasoning", {}).get("compute_sizing") or {}).get("sku_ram_gib", osku["memory_gib"])
                opt_prices = _build_price_matrix(tid, orec, region, cost_fn)
                sizing_options_list.append({
                    "key": opt_key,
                    "label": opt_val.get("label", opt_key.title()),
                    "note": opt_val.get("note", ""),
                    "sku": osku["sku"],
                    "tier": osku["tier"],
                    "vcpus": osku["vcpus"],
                    "ram_gib": oram,
                    "storage_gib": int(orec["target_storage_gib"]),
                    "iops": int(orec.get("effective_iops") or 0),
                    "prices": opt_prices,
                })

        # Structured reasoning bullets
        reason_items: List[Dict[str, str]] = []
        for rkey, rlabel in (
            ("compute_sizing", "Compute sizing"),
            ("memory_sizing", "Memory sizing"),
            ("storage_sizing", "Storage & IOPS sizing"),
            ("high_availability", "High availability"),
        ):
            rval = why.get(rkey)
            if isinstance(rval, dict):
                summary = rval.get("summary") or rval.get("explanation") or rval.get("mode") or ""
                if summary:
                    reason_items.append({"title": rlabel, "text": str(summary)})
            elif isinstance(rval, str) and rval:
                reason_items.append({"title": rlabel, "text": rval})

        targets_payload.append({
            "id": tid,
            "label": tmeta["label"],
            "full_name": tmeta["full_name"],
            "short_name": qual["short_name"],
            "deployment_type": qual["deployment_type"],
            "vcpu_unit": tmeta["vcpu_unit"],
            "is_recommended": tid == chosen_target,
            "catalog_source": catalog_sources.get(tid, "Public API catalog"),
            "sku": sku["sku"],
            "tier": sku["tier"],
            "family": sku.get("family", ""),
            "cpu_arch": sku.get("cpu_arch", ""),
            "series_gen": sku.get("series_gen", ""),
            "processor": sku.get("processor", ""),
            "vcpus": sku["vcpus"],
            "ram_gib": round(float(alloc_ram), 1),
            "storage_gib": int(rec["target_storage_gib"]),
            "effective_iops": int(rec.get("effective_iops") or 0),
            "ha_mode": ha_mode,
            "ha_enabled": bool(rec.get("ha_enabled")),
            "readiness": readiness_status,
            "warn_count": warn_count,
            "info_count": info_count,
            "servers_ready": srv_ready,
            "servers_cond": srv_cond,
            "findings": findings,
            "servers": srv_rows,
            "prices": price_matrix,
            "cpu_recommendation": {
                "processor": cpu_rec.get("processor") or sku.get("processor", ""),
                "cores_summary": cpu_rec.get("cores_summary") or f"{sku['vcpus']} {tmeta['vcpu_unit']} · {alloc_ram:g} GiB RAM",
                "rationale": cpu_rec.get("rationale", ""),
                "source_note": cpu_rec.get("source_note", ""),
                "selected_arch": cpu_rec.get("selected_arch") or sku.get("cpu_arch", ""),
                "selected_series": cpu_rec.get("selected_series") or sku.get("series_gen", ""),
                "overridden": bool(cpu_rec.get("overridden")),
            },
            "reasoning": reason_items,
            "sizing_options": sizing_options_list,
            "baseline_sku": baseline_sku if tid == chosen_target else None,
            "qualitative": {
                "op_ease": qual["op_ease"],
                "backups": qual["backups"],
                "infrastructure": qual["infrastructure"],
                "compute": qual["compute"],
                "scale_ease": qual["scale_ease"],
                "compute_scale": qual["compute_scale"],
                "storage_scale": qual["storage_scale"],
                "read_scale": qual["read_scale"],
                "why_link": f"Why {sku.get('series_gen') or sku['tier']}?",
                "why_title": qual["why_title"],
                "why_subtitle": qual["why_subtitle"],
                "why_columns": qual["why_columns"],
                "why_rows": qual["why_rows"],
                "why_highlight_col": _recommended_why_col(tid, sku, initial_oracle_byol),
            },
        })

    source_servers_list: List[Dict[str, Any]] = []
    for _, srow in servers_df.iterrows():
        s_alloc = float(srow.get("Allocated Disk (GB)") or 0)
        s_inuse = float(srow.get("In-Use Disk (GB)") or 0)
        source_servers_list.append({
            "fqdn": str(srow.get("Server FQDN") or srow.get("Hostname") or "Unknown"),
            "environment": str(srow.get("Environment") or "—"),
            "os": str(srow.get("OS") or "—"),
            "vcpus": int(round(float(srow.get("vCPUs") or 0))),
            "ram_gb": round(float(srow.get("RAM (GB)") or 0), 1),
            "alloc_disk_gb": round(s_alloc, 1),
            "inuse_disk_gb": round(s_inuse, 1),
            "hw_source": str(srow.get("Hardware Source") or "—"),
        })

    src_platform_label = ""
    if source_cpu_profile:
        src_platform_label = str(
            source_cpu_profile.get("detected_platform")
            or source_cpu_profile.get("summary")
            or source_cpu_profile.get("architecture")
            or ""
        )

    payload = {
        "generated_utc": generated_utc,
        "brand_label": brand_label,
        "app_num": app_num,
        "app_name": app_name,
        "region": region,
        "currency": "CAD",
        "environment": "Production" if is_production else "Non-production",
        "domain": chosen_domain or "All domains",
        "source_engine": source_engine or "IBM Db2",
        "source_platform": src_platform_label or "x86 / Virtualized",
        "servers_selected": len(servers_df),
        "servers_total": max(total_domain_servers, len(servers_df)),
        "total_vcpus": int(round(total_vcpus)),
        "total_ram_gb": round(total_ram, 1),
        "total_alloc_disk_gb": round(total_alloc, 1),
        "total_inuse_disk_gb": round(total_inuse, 1),
        "total_disk_gb": round(total_alloc if total_alloc > 0 else total_inuse, 1),
        "source_servers": source_servers_list,
        "n_measured_inputs": int(n_measured_inputs),
        "ha_enabled": bool(ha_enabled),
        "initial_state": {
            "model": initial_model if initial_model in ("payg", "1y", "3y") else "payg",
            "sql_license": init_sql_key,
            "oracle_license": init_ora_key,
        },
        "drawer_rows": drawer_rows,
        "targets": targets_payload,
    }

    # Safe JSON embedding: prevent </script> breakout
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    safe_title = html.escape(f"Azure Migration Assessment Report - {app_num} ({app_name})")
    safe_brand = html.escape(brand_label)

    return _HTML_TEMPLATE.replace("__TITLE__", safe_title).replace("__BRAND__", safe_brand).replace("__DATA_JSON__", safe_json)


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>__TITLE__</title>
<style>
  :root {
    --nav-bg: #2b285c;
    --nav-text: #ffffff;
    --primary: #2b579a;
    --primary-hover: #21447a;
    --link: #0067b8;
    --rec-tint: #eef3fb;
    --rec-tint-alt: #e7eef9;
    --page-bg: #f5f5f5;
    --surface: #ffffff;
    --surface-muted: #f3f3f3;
    --surface-bar: #ededed;
    --border: #dcdcdc;
    --border-light: #e8e8e8;
    --text: #1f1f1f;
    --text-muted: #5c5c5c;
    --green: #107c10;
    --amber: #c77800;
    --amber-dark: #8a5300;
    --red: #c50f1f;
    --radius: 4px;
    --font: "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, "Helvetica Neue", Arial, sans-serif;
  }

  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    background: var(--page-bg);
    color: var(--text);
    font-family: var(--font);
    font-size: 13.5px;
    line-height: 1.45;
    -webkit-font-smoothing: antialiased;
  }

  .num { font-variant-numeric: tabular-nums; }

  /* Top Navy Bar */
  .topbar {
    background: var(--nav-bg);
    color: var(--nav-text);
    height: 48px;
    padding: 0 28px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    position: sticky;
    top: 0;
    z-index: 50;
  }
  .topbar-title {
    font-size: 15px;
    font-weight: 600;
    letter-spacing: 0.01em;
  }
  .topbar-brand {
    font-size: 13.5px;
    font-weight: 500;
    opacity: 0.92;
  }

  /* Main Container */
  .container {
    max-width: 1420px;
    margin: 0 auto;
    padding: 20px 28px 40px;
  }

  /* Metadata Strip */
  .meta-generated {
    font-size: 12px;
    color: var(--text-muted);
    margin-bottom: 12px;
  }
  .meta-strip {
    display: flex;
    flex-wrap: wrap;
    gap: 28px 44px;
    margin-bottom: 22px;
  }
  .meta-item-label {
    font-size: 12px;
    color: var(--text-muted);
    margin-bottom: 2px;
  }
  .meta-item-value {
    font-size: 14px;
    font-weight: 500;
    color: var(--text);
  }
  .link-btn {
    background: none;
    border: none;
    padding: 0;
    color: var(--link);
    font: inherit;
    font-weight: 500;
    cursor: pointer;
    text-align: left;
  }
  .link-btn:hover { text-decoration: underline; }

  /* Section Headings */
  .section-h1 {
    font-size: 18px;
    font-weight: 600;
    margin: 0 0 12px;
    color: var(--text);
  }

  /* Pricing Filter Toolbar */
  .filter-bar {
    background: var(--surface-bar);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 12px 16px;
    margin-bottom: 16px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 12px 20px;
  }
  .filter-group {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .filter-group label {
    font-size: 12.5px;
    color: var(--text);
    white-space: nowrap;
  }
  .filter-group select {
    height: 30px;
    padding: 0 26px 0 10px;
    border: 1px solid #bdbdbd;
    border-radius: 3px;
    background: #ffffff;
    color: var(--text);
    font: inherit;
    font-size: 12.5px;
    cursor: pointer;
  }
  .filter-group select:disabled {
    background: #ececec;
    color: #555;
    cursor: default;
  }
  .filter-hint {
    margin-left: auto;
    font-size: 11.5px;
    color: var(--text-muted);
    display: flex;
    align-items: center;
    gap: 5px;
  }

  /* Comparison Table */
  .table-wrap {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    overflow-x: auto;
  }
  table.cmp-table {
    width: 100%;
    border-collapse: collapse;
    table-layout: fixed;
    min-width: 1080px;
  }
  table.cmp-table col.col-label { width: 16%; }
  table.cmp-table col.col-target { width: 16.8%; }

  /* Source Hardware Accordion Card */
  details.source-hw-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    margin-bottom: 18px;
  }
  details.source-hw-card > summary {
    list-style: none;
    cursor: pointer;
    padding: 12px 16px;
    background: #fafafa;
    border-radius: var(--radius);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    font-weight: 600;
    font-size: 13.5px;
    user-select: none;
  }
  details.source-hw-card[open] > summary {
    border-bottom: 1px solid var(--border-light);
    border-bottom-left-radius: 0;
    border-bottom-right-radius: 0;
  }
  details.source-hw-card > summary::-webkit-details-marker { display: none; }
  .shw-summary-left { display: flex; align-items: center; gap: 8px; }
  .shw-chev { display: inline-block; transition: transform 0.15s ease; color: var(--text-muted); font-size: 11px; }
  details.source-hw-card:not([open]) .shw-chev { transform: rotate(-90deg); }
  .shw-pills { display: flex; flex-wrap: wrap; gap: 6px; font-weight: 500; }
  .shw-body { padding: 14px 16px 16px; }
  .shw-kpi-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 12px;
    margin-bottom: 14px;
  }
  .shw-kpi {
    background: var(--surface-muted);
    border: 1px solid var(--border-light);
    border-radius: var(--radius);
    padding: 10px 12px;
  }
  .shw-kpi-k { font-size: 11.5px; color: var(--text-muted); margin-bottom: 2px; }
  .shw-kpi-v { font-size: 15px; font-weight: 600; color: var(--text); }

  table.cmp-table th, table.cmp-table td {
    border-bottom: 1px solid var(--border-light);
    border-right: 1px solid var(--border-light);
    padding: 11px 14px;
    vertical-align: top;
    text-align: left;
  }
  table.cmp-table th:last-child, table.cmp-table td:last-child {
    border-right: none;
  }
  table.cmp-table td.rec-col, table.cmp-table th.rec-col {
    background: var(--rec-tint);
  }
  .rec-banner-cell {
    padding: 0 !important;
    border-bottom: none !important;
    background: transparent !important;
  }
  .rec-banner {
    background: var(--primary);
    color: #ffffff;
    text-align: center;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.08em;
    padding: 6px 8px;
  }
  .target-head-cell {
    font-size: 14.5px;
    font-weight: 600;
    color: var(--text);
    background: #fafafa;
    padding-top: 14px !important;
    padding-bottom: 14px !important;
  }
  .target-head-cell.rec-col {
    background: var(--rec-tint);
  }
  .target-sub-pill {
    display: inline-block;
    font-size: 11px;
    font-weight: 500;
    color: var(--text-muted);
    margin-left: 4px;
  }

  /* Accordion Group Header Row */
  tr.group-row td {
    background: #f4f4f4;
    font-weight: 600;
    font-size: 13px;
    cursor: pointer;
    user-select: none;
  }
  tr.group-row td.rec-col {
    background: var(--rec-tint-alt);
  }
  .group-toggle {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .chev {
    display: inline-block;
    width: 12px;
    font-size: 11px;
    color: var(--text-muted);
    transition: transform 0.15s ease;
  }
  tr.group-row.collapsed .chev {
    transform: rotate(-90deg);
  }
  tr.sub-row.hidden { display: none; }
  td.sub-label {
    padding-left: 30px !important;
    color: var(--text-muted);
    font-weight: 400;
  }

  /* Ease Meter Bar */
  .ease-meter {
    display: flex;
    align-items: center;
    gap: 10px;
    font-weight: 600;
    font-size: 13px;
  }
  .ease-track {
    width: 68px;
    height: 6px;
    border-radius: 3px;
    background: #d8d8d8;
    overflow: hidden;
    flex-shrink: 0;
  }
  .ease-fill {
    height: 100%;
    border-radius: 3px;
  }
  .ease-fill.high { background: var(--green); }
  .ease-fill.med  { background: var(--amber); }
  .ease-fill.low  { background: var(--red); }

  /* Assessment Result Band */
  tr.band-title-row td {
    background: #efefef;
    font-weight: 600;
    font-size: 13.5px;
    padding: 10px 14px;
  }
  .cost-big {
    font-size: 18px;
    font-weight: 600;
    color: var(--text);
  }
  .status-line {
    display: flex;
    align-items: center;
    gap: 7px;
    font-weight: 500;
    margin-bottom: 6px;
  }
  .icon-ok, .icon-warn, .icon-info, .icon-err {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    font-size: 10.5px;
    font-weight: 700;
    color: #fff;
    flex-shrink: 0;
  }
  .icon-ok   { background: var(--green); }
  .icon-warn { background: var(--amber-dark); }
  .icon-info { background: var(--link); }
  .icon-err  { background: var(--red); }

  .pill-btn {
    display: inline-block;
    background: #ffffff;
    border: 1px solid #b5b5b5;
    border-radius: 14px;
    padding: 3px 11px;
    font-size: 12px;
    color: var(--text);
    cursor: pointer;
    margin-top: 2px;
  }
  .pill-btn:hover { background: #f0f0f0; }

  .sku-title {
    font-weight: 600;
    font-size: 13.5px;
    color: var(--text);
    margin-bottom: 2px;
  }
  .sku-sub {
    font-size: 12px;
    color: var(--text-muted);
    margin-bottom: 8px;
  }
  .why-link {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    background: rgba(43, 87, 154, 0.08);
    border: none;
    border-radius: 3px;
    padding: 4px 8px;
    color: var(--primary);
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
  }
  .why-link:hover { background: rgba(43, 87, 154, 0.15); }

  .btn-primary {
    display: block;
    width: 100%;
    background: var(--primary);
    color: #ffffff;
    border: none;
    border-radius: 4px;
    padding: 9px 14px;
    font: inherit;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    text-align: center;
  }
  .btn-primary:hover { background: var(--primary-hover); }

  /* Key-Value mini-rows inside comparison cells */
  .kv-list {
    display: flex;
    flex-direction: column;
    gap: 7px;
  }
  .kv-row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 10px;
    font-size: 12.5px;
  }
  .kv-row.total {
    font-weight: 700;
    font-size: 13px;
  }
  .kv-k { color: var(--text-muted); display: inline-flex; align-items: center; gap: 6px; }
  .kv-v { font-weight: 500; text-align: right; color: var(--text); }
  .kv-row.total .kv-k, .kv-row.total .kv-v { color: var(--text); font-weight: 700; }

  .disclaimer {
    margin-top: 14px;
    font-size: 11.5px;
    color: var(--text-muted);
  }

  /* Detailed Assessment View */
  .view-hidden { display: none !important; }
  .detail-top {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 12px;
  }
  .breadcrumb {
    font-size: 12.5px;
    color: var(--text-muted);
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .close-x {
    background: none;
    border: none;
    font-size: 20px;
    line-height: 1;
    color: var(--text-muted);
    cursor: pointer;
    padding: 4px 8px;
    border-radius: 4px;
  }
  .close-x:hover { background: #e6e6e6; color: var(--text); }

  .detail-header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
    margin-bottom: 16px;
  }
  .target-icon-badge {
    background: var(--primary);
    color: #fff;
    font-size: 11px;
    font-weight: 700;
    padding: 5px 8px;
    border-radius: 4px;
    letter-spacing: 0.03em;
  }
  .detail-switcher {
    font-family: var(--font);
    font-size: 19px;
    font-weight: 600;
    color: var(--text);
    background: transparent;
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 3px 26px 3px 6px;
    cursor: pointer;
  }
  .detail-switcher:hover, .detail-switcher:focus {
    background: #ffffff;
    border-color: var(--border);
    outline: none;
  }
  .chip {
    display: inline-flex;
    align-items: center;
    padding: 3px 10px;
    border-radius: 12px;
    font-size: 12px;
    font-weight: 500;
    border: 1px solid var(--border);
    background: #ffffff;
    color: var(--text-muted);
  }
  .chip-primary {
    background: var(--primary);
    border-color: var(--primary);
    color: #ffffff;
    font-weight: 600;
  }

  .kpi-banner {
    background: var(--surface-bar);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 14px 20px;
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 16px;
    margin-bottom: 18px;
  }
  .kpi-label { font-size: 12px; color: var(--text-muted); margin-bottom: 4px; }
  .kpi-val { font-size: 15px; font-weight: 600; color: var(--text); display: flex; align-items: center; gap: 7px; }

  /* Tabs */
  .tabs-bar {
    display: flex;
    gap: 24px;
    border-bottom: 1px solid var(--border);
    margin-bottom: 18px;
  }
  .tab-btn {
    background: none;
    border: none;
    border-bottom: 2.5px solid transparent;
    padding: 9px 4px;
    font: inherit;
    font-size: 13.5px;
    font-weight: 500;
    color: var(--text-muted);
    cursor: pointer;
    margin-bottom: -1px;
  }
  .tab-btn:hover { color: var(--text); }
  .tab-btn.active {
    color: var(--primary);
    font-weight: 600;
    border-bottom-color: var(--primary);
  }
  .tab-panel { display: none; }
  .tab-panel.active { display: block; }

  /* Search & Filter Controls in Tabs */
  .tab-summary-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 16px;
    margin-bottom: 12px;
    font-size: 13px;
  }
  .tab-controls {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
    margin-bottom: 14px;
  }
  .search-input {
    height: 32px;
    width: 260px;
    padding: 0 12px;
    border: 1px solid #c2c2c2;
    border-radius: 16px;
    background: #ffffff;
    font: inherit;
    font-size: 12.5px;
  }
  .pill-select {
    height: 32px;
    padding: 0 12px;
    border: 1px solid #c2c2c2;
    border-radius: 16px;
    background: #ffffff;
    font: inherit;
    font-size: 12.5px;
    cursor: pointer;
  }

  /* Data Table inside Tabs */
  .data-table-wrap {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    overflow-x: auto;
  }
  table.data-table {
    width: 100%;
    border-collapse: collapse;
    min-width: 720px;
  }
  table.data-table th {
    background: #f7f7f7;
    font-size: 12px;
    font-weight: 600;
    color: var(--text-muted);
    padding: 10px 14px;
    text-align: left;
    border-bottom: 1px solid var(--border);
  }
  table.data-table td {
    padding: 11px 14px;
    border-bottom: 1px solid var(--border-light);
    font-size: 13px;
    vertical-align: middle;
  }
  table.data-table tr:last-child td { border-bottom: none; }
  .empty-row {
    text-align: center;
    color: var(--text-muted);
    padding: 22px !important;
  }

  /* Target Configuration 2-Column Split */
  .config-split {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 310px;
    gap: 20px;
    align-items: start;
  }
  @media (max-width: 960px) {
    .config-split { grid-template-columns: 1fr; }
  }
  .config-main {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 20px 22px;
  }
  .config-price-head {
    display: flex;
    align-items: baseline;
    gap: 10px;
    margin-bottom: 12px;
  }
  .config-price-big {
    font-size: 26px;
    font-weight: 700;
    color: var(--text);
  }
  .config-chips {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-bottom: 20px;
  }
  .cost-section-title {
    font-size: 13.5px;
    font-weight: 600;
    margin: 16px 0 8px;
  }
  .cost-card {
    background: var(--surface-muted);
    border: 1px solid var(--border-light);
    border-radius: var(--radius);
    padding: 13px 16px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 16px;
    margin-bottom: 8px;
  }
  .cost-card-title { font-weight: 600; margin-bottom: 2px; }
  .cost-card-sub { font-size: 12px; color: var(--text-muted); }
  .cost-card-amt { font-size: 15px; font-weight: 600; white-space: nowrap; }

  .pool-card {
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 16px 18px;
    margin-top: 18px;
    background: #fcfcfc;
  }
  .pool-card-head {
    font-size: 14.5px;
    font-weight: 700;
    margin-bottom: 12px;
  }
  .pool-grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 12px 18px;
    margin-bottom: 12px;
  }
  @media (max-width: 680px) {
    .pool-grid { grid-template-columns: 1fr 1fr; }
  }
  .pool-k { font-size: 12px; color: var(--text-muted); margin-bottom: 2px; }
  .pool-v { font-size: 13.5px; font-weight: 600; color: var(--text); }

  .reason-box {
    margin-top: 12px;
    padding-top: 12px;
    border-top: 1px solid var(--border-light);
    display: none;
  }
  .reason-box.open { display: block; }
  .reason-item { margin-bottom: 8px; font-size: 12.5px; }
  .reason-item strong { color: var(--text); }

  /* Right Sidebar: SKU Preferences */
  .prefs-panel {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 18px 20px;
    position: sticky;
    top: 64px;
  }
  .prefs-title {
    font-size: 17px;
    font-weight: 600;
    margin: 0 0 16px;
  }
  .prefs-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 10px;
    font-size: 13px;
  }
  .prefs-badge {
    background: #ececec;
    border: 1px solid #d0d0d0;
    border-radius: 3px;
    padding: 4px 10px;
    font-size: 12.5px;
    color: #444;
  }
  .prefs-group-title {
    font-size: 13px;
    font-weight: 600;
    margin: 16px 0 6px;
  }
  .prefs-sub-title {
    font-size: 12px;
    color: var(--text-muted);
    margin: 10px 0 6px;
  }
  .radio-label {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-bottom: 7px;
    font-size: 13px;
    cursor: pointer;
  }
  .radio-label input[type="radio"] {
    accent-color: var(--primary);
    width: 15px;
    height: 15px;
    cursor: pointer;
  }
  .prefs-note {
    margin-top: 16px;
    padding-top: 12px;
    border-top: 1px solid var(--border-light);
    font-size: 11.5px;
    color: var(--text-muted);
  }

  /* Rationale Card in Findings Tab */
  .rationale-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 16px 18px;
    margin-top: 18px;
  }
  .rationale-title {
    font-size: 14.5px;
    font-weight: 600;
    margin: 0 0 8px;
  }
  .rationale-sub {
    font-size: 13px;
    color: var(--text-muted);
    margin: 0 0 12px;
  }

  /* Slide-over Details Drawer */
  .backdrop {
    position: fixed;
    inset: 0;
    background: rgba(0, 0, 0, 0.35);
    z-index: 90;
    display: none;
  }
  .backdrop.open { display: block; }
  .drawer {
    position: fixed;
    top: 0;
    right: 0;
    height: 100%;
    width: min(520px, 92vw);
    background: #ffffff;
    z-index: 100;
    box-shadow: -4px 0 24px rgba(0, 0, 0, 0.18);
    display: flex;
    flex-direction: column;
    transform: translateX(100%);
    transition: transform 0.2s ease;
  }
  .drawer.open { transform: translateX(0); }
  .drawer-head {
    padding: 18px 22px;
    border-bottom: 1px solid var(--border);
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .drawer-head h2 { margin: 0; font-size: 17px; font-weight: 600; }
  .drawer-body {
    padding: 16px 22px 28px;
    overflow-y: auto;
    flex: 1;
  }
  table.kv-table {
    width: 100%;
    border-collapse: collapse;
  }
  table.kv-table td {
    padding: 10px 6px;
    border-bottom: 1px solid var(--border-light);
    vertical-align: top;
    font-size: 13px;
  }
  table.kv-table td:first-child {
    width: 44%;
    color: var(--text-muted);
  }
  table.kv-table td:last-child {
    color: var(--text);
    font-weight: 500;
    word-break: break-word;
  }

  /* Tier Comparison Modal */
  .modal-wrap {
    position: fixed;
    inset: 0;
    z-index: 110;
    display: none;
    align-items: center;
    justify-content: center;
    padding: 20px;
  }
  .modal-wrap.open { display: flex; }
  .modal-card {
    background: #ffffff;
    border-radius: 6px;
    width: min(900px, 96vw);
    max-height: 88vh;
    overflow-y: auto;
    box-shadow: 0 12px 40px rgba(0, 0, 0, 0.25);
    border-top: 4px solid var(--nav-bg);
  }
  .modal-head {
    padding: 18px 22px 10px;
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
  }
  .modal-head h2 { margin: 0 0 4px; font-size: 17px; font-weight: 600; }
  .modal-sub { margin: 0; font-size: 13px; color: var(--text-muted); }
  .modal-body { padding: 12px 22px 24px; }
  table.why-table {
    width: 100%;
    border-collapse: collapse;
    border-top: 3px solid var(--nav-bg);
  }
  table.why-table th, table.why-table td {
    padding: 11px 12px;
    border-bottom: 1px solid var(--border-light);
    text-align: left;
    font-size: 13px;
  }
  table.why-table th { font-weight: 600; background: #fafafa; }
  table.why-table th.hl, table.why-table td.hl { background: var(--rec-tint); }
  .chk {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    background: var(--green);
    color: #fff;
    font-size: 10px;
    font-weight: 700;
    margin-right: 6px;
    vertical-align: middle;
  }

  /* Print Styles */
  @media print {
    .topbar { position: static; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
    .btn-primary, .why-link, .pill-btn, .close-x, .search-input, .pill-select { display: none !important; }
    body { background: #fff; }
    .container { padding: 12px; max-width: none; }
    .prefs-panel { position: static; }
  }
</style>
</head>
<body>

<header class="topbar">
  <div class="topbar-title" id="topbar-title">Azure migration assessment report</div>
  <div class="topbar-brand">__BRAND__</div>
</header>

<main class="container">
  <!-- ================= OVERVIEW VIEW ================= -->
  <section id="view-overview">
    <div class="meta-generated" id="meta-generated"></div>
    <div class="meta-strip" id="meta-strip"></div>

    <details class="source-hw-card" id="source-hw-card" open>
      <summary>
        <span class="shw-summary-left"><span class="shw-chev">&#9662;</span><span>Source hardware &amp; workload summary</span></span>
        <span class="shw-pills" id="shw-pills"></span>
      </summary>
      <div class="shw-body" id="shw-body"></div>
    </details>

    <h1 class="section-h1">Migration targets</h1>

    <div class="filter-bar">
      <div class="filter-group">
        <label for="ov-region">Region</label>
        <select id="ov-region" disabled></select>
      </div>
      <div class="filter-group">
        <label for="ov-currency">Currency</label>
        <select id="ov-currency" disabled><option value="CAD">CAD</option></select>
      </div>
      <div class="filter-group">
        <label for="ov-model">Compute</label>
        <select id="ov-model">
          <option value="payg">Pay as you go</option>
          <option value="1y">1 year reserved</option>
          <option value="3y">3 year reserved</option>
        </select>
      </div>
      <div class="filter-group">
        <label for="ov-sql-lic">SQL license</label>
        <select id="ov-sql-lic">
          <option value="payg">Pay as you go</option>
          <option value="ahb">Azure Hybrid Benefit</option>
          <option value="failover_rights">Hybrid failover rights</option>
        </select>
      </div>
      <div class="filter-group">
        <label for="ov-ora-lic">Oracle license</label>
        <select id="ov-ora-lic">
          <option value="li">License Included</option>
          <option value="byol">BYOL</option>
        </select>
      </div>
      <div class="filter-hint">
        <span>&#9432;</span>
        <span>SQL license applies to Azure SQL DB &amp; SQL MI; Oracle license applies to Oracle Database@Azure</span>
      </div>
    </div>

    <div class="table-wrap">
      <table class="cmp-table" id="cmp-table"></table>
    </div>

    <div class="disclaimer" id="ov-disclaimer"></div>
  </section>

  <!-- ================= DETAILED VIEW ================= -->
  <section id="view-detail" class="view-hidden">
    <div class="detail-top">
      <div class="breadcrumb">
        <button class="link-btn" id="bc-back">Migration targets</button>
        <span>&rsaquo;</span>
        <span id="bc-target"></span>
      </div>
      <button class="close-x" id="detail-close" title="Back to Migration targets">&times;</button>
    </div>

    <div class="detail-header">
      <span class="target-icon-badge" id="detail-icon">SQL</span>
      <select class="detail-switcher" id="detail-switcher" aria-label="Switch target service"></select>
      <span class="chip" id="detail-deploy-chip">PaaS</span>
      <span class="chip chip-primary view-hidden" id="detail-rec-chip">Recommended</span>
    </div>

    <div class="kpi-banner" id="detail-kpi"></div>

    <div class="tabs-bar" role="tablist">
      <button class="tab-btn active" data-tab="servers" role="tab">Server sizing</button>
      <button class="tab-btn" data-tab="findings" role="tab">Sizing findings &amp; rationale</button>
      <button class="tab-btn" data-tab="config" role="tab">Target configuration</button>
    </div>

    <!-- Tab 1: Server sizing -->
    <div class="tab-panel active" id="tab-servers">
      <div class="tab-summary-row" id="srv-summary"></div>
      <div class="tab-controls">
        <input type="text" class="search-input" id="srv-search" placeholder="Search server FQDN, OS, or SKU...">
        <select class="pill-select" id="srv-status-filter">
          <option value="all">Sizing status: All</option>
          <option value="Ready">Sizing status: Ready</option>
          <option value="Ready with conditions">Sizing status: Ready with conditions</option>
        </select>
      </div>
      <div class="data-table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>Server FQDN</th>
              <th>Environment</th>
              <th>OS</th>
              <th>Source vCPUs</th>
              <th>Source RAM</th>
              <th>Source Disk</th>
              <th>Recommended SKU</th>
              <th>Target Storage</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody id="srv-tbody"></tbody>
        </table>
      </div>
      <div class="disclaimer" id="srv-footer-note"></div>
    </div>

    <!-- Tab 2: Sizing findings & rationale -->
    <div class="tab-panel" id="tab-findings">
      <div class="tab-summary-row" id="find-summary"></div>
      <div class="tab-controls">
        <input type="text" class="search-input" id="find-search" placeholder="Search findings...">
        <select class="pill-select" id="find-type-filter">
          <option value="all">Type: All</option>
          <option value="Warning">Type: Warning</option>
          <option value="Info">Type: Info</option>
        </select>
      </div>
      <div class="data-table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>Finding</th>
              <th style="width:130px;">Category</th>
              <th style="width:120px;">Type</th>
              <th style="width:130px;">Impacted items</th>
            </tr>
          </thead>
          <tbody id="find-tbody"></tbody>
        </table>
      </div>
      <div class="rationale-card" id="rationale-card"></div>
    </div>

    <!-- Tab 3: Target configuration -->
    <div class="tab-panel" id="tab-config">
      <div class="config-split">
        <div class="config-main" id="config-main"></div>
        <aside class="prefs-panel" id="prefs-panel"></aside>
      </div>
    </div>
  </section>
</main>

<!-- Slide-over Details Drawer -->
<div class="backdrop" id="drawer-backdrop"></div>
<aside class="drawer" id="details-drawer" aria-hidden="true">
  <div class="drawer-head">
    <h2>Application &amp; source details</h2>
    <button class="close-x" id="drawer-close" title="Close">&times;</button>
  </div>
  <div class="drawer-body">
    <table class="kv-table" id="drawer-table"></table>
  </div>
</aside>

<!-- Tier Comparison Modal -->
<div class="backdrop" id="modal-backdrop"></div>
<div class="modal-wrap" id="tier-modal" aria-hidden="true">
  <div class="modal-card">
    <div class="modal-head">
      <div>
        <h2 id="modal-title"></h2>
        <p class="modal-sub" id="modal-sub"></p>
      </div>
      <button class="close-x" id="modal-close" title="Close">&times;</button>
    </div>
    <div class="modal-body">
      <table class="why-table" id="modal-table"></table>
    </div>
  </div>
</div>

<script id="report-data" type="application/json">__DATA_JSON__</script>
<script>
(function () {
  "use strict";
  const DATA = JSON.parse(document.getElementById("report-data").textContent);

  const state = {
    view: "overview", // "overview" | "detail"
    targetId: (DATA.targets.find(t => t.is_recommended) || DATA.targets[0] || {}).id || "",
    tab: "servers",
    model: DATA.initial_state.model || "payg",
    sqlLicense: DATA.initial_state.sql_license || "payg",
    oracleLicense: DATA.initial_state.oracle_license || "li",
    collapsed: {}
  };

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function cad(val) {
    if (val == null || isNaN(val)) return "Unavailable";
    return "CA$" + Number(val).toLocaleString("en-CA", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function fmtInt(val) {
    if (val == null || isNaN(val)) return "—";
    return Number(val).toLocaleString("en-CA");
  }

  function getPrice(target, pricesOverride) {
    const pm = pricesOverride || target.prices || {};
    if (target.id === "sql_mi" || target.id === "sql_db") {
      return pm[state.model + "|" + state.sqlLicense] || pm["payg|" + state.sqlLicense] || null;
    }
    if (target.id === "oracle_db_azure") {
      return pm[state.model + "|" + state.oracleLicense] || pm["payg|" + state.oracleLicense] || null;
    }
    return pm[state.model] || pm["payg"] || null;
  }

  function targetById(id) {
    return DATA.targets.find(t => t.id === id) || DATA.targets[0];
  }

  function iconBadgeFor(tid) {
    if (tid === "postgresql") return "PG";
    if (tid === "sql_db" || tid === "sql_mi") return "SQL";
    if (tid === "oracle_db_azure") return "ORA";
    return "VM";
  }

  function statusHtml(status) {
    if (status === "Ready") {
      return '<span class="icon-ok">&#10003;</span><span>Ready</span>';
    }
    return '<span class="icon-warn">!</span><span>Ready with conditions</span>';
  }

  /* ---------------- OVERVIEW RENDER ---------------- */
  function initOverviewStatic() {
    document.getElementById("meta-generated").textContent = "Generated: " + DATA.generated_utc;
    document.getElementById("meta-strip").innerHTML = [
      {
        label: "Application / instance",
        html: '<button class="link-btn" id="open-drawer-btn">' + esc(DATA.app_num + " · " + DATA.app_name) + "</button>"
      },
      { label: "Servers assessed", html: esc(DATA.servers_selected + "/" + DATA.servers_total) },
      { label: "Environment", html: esc(DATA.environment) },
      { label: "Domain", html: esc(DATA.domain) },
      { label: "Source engine", html: esc(DATA.source_engine) }
    ].map(m => '<div><div class="meta-item-label">' + m.label + '</div><div class="meta-item-value">' + m.html + "</div></div>").join("");

    document.getElementById("open-drawer-btn").addEventListener("click", openDrawer);

    // Source hardware summary accordion on Overview
    document.getElementById("shw-pills").innerHTML =
      '<span class="chip num">' + fmtInt(DATA.servers_selected) + " server(s)</span>" +
      '<span class="chip num">' + fmtInt(DATA.total_vcpus) + " vCPUs</span>" +
      '<span class="chip num">' + esc(DATA.total_ram_gb) + " GB RAM</span>" +
      '<span class="chip num">' + fmtInt(DATA.total_disk_gb) + " GB disk</span>" +
      '<span class="chip">' + esc(DATA.source_platform || "x86 / Virtualized") + "</span>";

    const srcSrvs = DATA.source_servers || [];
    let shwHtml =
      '<div class="shw-kpi-grid">' +
      '<div class="shw-kpi"><div class="shw-kpi-k">Servers assessed</div><div class="shw-kpi-v num">' + esc(DATA.servers_selected + " / " + DATA.servers_total) + "</div></div>" +
      '<div class="shw-kpi"><div class="shw-kpi-k">Total source vCPUs</div><div class="shw-kpi-v num">' + fmtInt(DATA.total_vcpus) + "</div></div>" +
      '<div class="shw-kpi"><div class="shw-kpi-k">Total source RAM</div><div class="shw-kpi-v num">' + esc(DATA.total_ram_gb) + " GB</div></div>" +
      '<div class="shw-kpi"><div class="shw-kpi-k">Allocated disk</div><div class="shw-kpi-v num">' + fmtInt(DATA.total_alloc_disk_gb) + " GB</div></div>" +
      '<div class="shw-kpi"><div class="shw-kpi-k">In-use disk</div><div class="shw-kpi-v num">' + fmtInt(DATA.total_inuse_disk_gb) + " GB</div></div>" +
      '<div class="shw-kpi"><div class="shw-kpi-k">Platform / engine</div><div class="shw-kpi-v">' + esc((DATA.source_platform || "x86") + " · " + DATA.source_engine) + "</div></div>" +
      "</div>";
    if (srcSrvs.length) {
      shwHtml += '<div class="data-table-wrap"><table class="data-table" style="min-width:680px;"><thead><tr>' +
        "<th>Server FQDN</th><th>Environment</th><th>OS</th><th>vCPUs</th><th>RAM (GB)</th><th>Allocated Disk (GB)</th><th>In-Use Disk (GB)</th><th>Source</th>" +
        "</tr></thead><tbody>" +
        srcSrvs.map(s =>
          "<tr><td><strong>" + esc(s.fqdn) + "</strong></td><td>" + esc(s.environment) + "</td><td>" + esc(s.os) +
          '</td><td class="num">' + fmtInt(s.vcpus) + '</td><td class="num">' + esc(s.ram_gb) +
          '</td><td class="num">' + fmtInt(s.alloc_disk_gb) + '</td><td class="num">' + fmtInt(s.inuse_disk_gb) +
          "</td><td>" + esc(s.hw_source) + "</td></tr>"
        ).join("") +
        "</tbody></table></div>";
    }
    document.getElementById("shw-body").innerHTML = shwHtml;

    const regSel = document.getElementById("ov-region");
    regSel.innerHTML = '<option value="' + esc(DATA.region) + '">' + esc(DATA.region) + "</option>";

    const modSel = document.getElementById("ov-model");
    const sqlSel = document.getElementById("ov-sql-lic");
    const oraSel = document.getElementById("ov-ora-lic");
    modSel.value = state.model;
    sqlSel.value = state.sqlLicense;
    oraSel.value = state.oracleLicense;

    modSel.addEventListener("change", () => { state.model = modSel.value; renderAll(); });
    sqlSel.addEventListener("change", () => { state.sqlLicense = sqlSel.value; renderAll(); });
    oraSel.addEventListener("change", () => { state.oracleLicense = oraSel.value; renderAll(); });

    // Drawer contents
    document.getElementById("drawer-table").innerHTML = DATA.drawer_rows.map(r =>
      "<tr><td>" + esc(r.label) + "</td><td>" + esc(r.value) + "</td></tr>"
    ).join("");

    // Target switcher in detail view
    const sw = document.getElementById("detail-switcher");
    sw.innerHTML = DATA.targets.map(t =>
      '<option value="' + esc(t.id) + '">Detailed assessment - ' + esc(t.short_name) + "</option>"
    ).join("");
    sw.addEventListener("change", () => {
      state.targetId = sw.value;
      renderDetail();
    });
  }

  function renderOverviewTable() {
    const targets = DATA.targets;
    const colsHtml = '<colgroup><col class="col-label">' +
      targets.map(() => '<col class="col-target">').join("") + "</colgroup>";

    const tdClass = t => (t.is_recommended ? ' class="rec-col"' : "");

    let rows = "";

    // Banner row
    rows += "<tr><td class=\"rec-banner-cell\"></td>" + targets.map(t =>
      t.is_recommended
        ? '<td class="rec-banner-cell"><div class="rec-banner">RECOMMENDED</div></td>'
        : '<td class="rec-banner-cell"></td>'
    ).join("") + "</tr>";

    // Target header row
    rows += '<tr><th class="target-head-cell">Target</th>' + targets.map(t =>
      '<th class="target-head-cell' + (t.is_recommended ? " rec-col" : "") + '">' +
      esc(t.label) + ' <span class="target-sub-pill">(' + esc(t.deployment_type) + ")</span></th>"
    ).join("") + "</tr>";

    // Helper for accordion group
    function addGroup(groupId, title, summaryCellsHtml, subRows) {
      const isCol = !!state.collapsed[groupId];
      rows += '<tr class="group-row' + (isCol ? " collapsed" : "") + '" data-group="' + groupId + '">' +
        '<td><div class="group-toggle"><span class="chev">&#9662;</span><span>' + esc(title) + "</span></div></td>" +
        summaryCellsHtml.join("") + "</tr>";
      subRows.forEach(sr => {
        rows += '<tr class="sub-row' + (isCol ? " hidden" : "") + '" data-parent="' + groupId + '">' +
          '<td class="sub-label">' + esc(sr.label) + "</td>" +
          sr.cells.join("") + "</tr>";
      });
    }

    // 1. Operational Ease
    addGroup(
      "op_ease",
      "Operational Ease",
      targets.map(t => {
        const o = t.qualitative.op_ease;
        return "<td" + tdClass(t) + '><div class="ease-meter"><div class="ease-track"><div class="ease-fill ' +
          esc(o.color) + '" style="width:' + o.pct + '%"></div></div><span>' + esc(o.level) + "</span></div></td>";
      }),
      [
        { label: "Backups and restores", cells: targets.map(t => "<td" + tdClass(t) + ">" + esc(t.qualitative.backups) + "</td>") },
        { label: "Infrastructure", cells: targets.map(t => "<td" + tdClass(t) + ">" + esc(t.qualitative.infrastructure) + "</td>") },
        { label: "Compute", cells: targets.map(t => "<td" + tdClass(t) + ">" + esc(t.qualitative.compute) + "</td>") }
      ]
    );

    // 2. Scaling Ease
    addGroup(
      "scale_ease",
      "Scaling Ease",
      targets.map(t => {
        const s = t.qualitative.scale_ease;
        return "<td" + tdClass(t) + '><div class="ease-meter"><div class="ease-track"><div class="ease-fill ' +
          esc(s.color) + '" style="width:' + s.pct + '%"></div></div><span>' + esc(s.level) + "</span></div></td>";
      }),
      [
        { label: "Compute scaling", cells: targets.map(t => "<td" + tdClass(t) + ">" + esc(t.qualitative.compute_scale) + "</td>") },
        { label: "Storage scaling", cells: targets.map(t => "<td" + tdClass(t) + ">" + esc(t.qualitative.storage_scale) + "</td>") },
        { label: "Read scale-out", cells: targets.map(t => "<td" + tdClass(t) + ">" + esc(t.qualitative.read_scale) + "</td>") }
      ]
    );

    // 3. Assessment result band
    rows += '<tr class="band-title-row"><td colspan="' + (targets.length + 1) + '">Assessment result</td></tr>';

    // Estimated monthly cost
    rows += "<tr><td>Estimated monthly cost (CAD)</td>" + targets.map(t => {
      const p = getPrice(t);
      return "<td" + tdClass(t) + '><div class="cost-big num">' + esc(p ? cad(p.total) : "Unavailable") + "</div></td>";
    }).join("") + "</tr>";

    // Sizing readiness
    rows += "<tr><td>Sizing readiness</td>" + targets.map(t => {
      const noteBtn = (t.warn_count + t.info_count) > 0
        ? '<div><button class="pill-btn" data-open-findings="' + esc(t.id) + '">View findings - ' + (t.warn_count + t.info_count) + "</button></div>"
        : "";
      return "<td" + tdClass(t) + '><div class="status-line">' + statusHtml(t.readiness) + "</div>" + noteBtn + "</td>";
    }).join("") + "</tr>";

    // Minimum target configuration
    rows += "<tr><td>Minimum target configuration</td>" + targets.map(t =>
      "<td" + tdClass(t) + '><div class="sku-title">' + esc(t.sku) + '</div>' +
      '<div class="sku-sub">' + esc(t.tier) + (t.cpu_arch ? " · " + esc(t.cpu_arch) : "") + (t.series_gen ? " · " + esc(t.series_gen) : "") + "</div>" +
      '<button class="why-link" data-why="' + esc(t.id) + '">&#9733; ' + esc(t.qualitative.why_link) + "</button></td>"
    ).join("") + "</tr>";

    // View details buttons
    rows += "<tr><td></td>" + targets.map(t =>
      "<td" + tdClass(t) + '><button class="btn-primary" data-detail="' + esc(t.id) + '">View details</button></td>'
    ).join("") + "</tr>";

    // 4. Sizing & server readiness accordion
    addGroup(
      "readiness",
      "Sizing & server readiness",
      targets.map(t => "<td" + tdClass(t) + "></td>"),
      [
        {
          label: "Server readiness",
          cells: targets.map(t =>
            "<td" + tdClass(t) + '><div class="kv-list">' +
            '<div class="kv-row"><span class="kv-k"><span class="icon-ok">&#10003;</span> Ready</span><span class="kv-v num">' + String(t.servers_ready).padStart(2, "0") + "</span></div>" +
            '<div class="kv-row"><span class="kv-k"><span class="icon-warn">!</span> Ready with conditions</span><span class="kv-v num">' + String(t.servers_cond).padStart(2, "0") + "</span></div>" +
            "</div></td>"
          )
        },
        {
          label: "Sizing findings",
          cells: targets.map(t =>
            "<td" + tdClass(t) + '><div class="kv-list">' +
            '<div class="kv-row"><span class="kv-k"><span class="icon-warn">!</span> Warnings</span><span class="kv-v num">' + t.warn_count + "</span></div>" +
            '<div class="kv-row"><span class="kv-k"><span class="icon-info">i</span> Notes</span><span class="kv-v num">' + t.info_count + "</span></div>" +
            "</div></td>"
          )
        }
      ]
    );

    // 5. Cost and target configuration accordion
    addGroup(
      "cost_cfg",
      "Cost and target configuration",
      targets.map(t => "<td" + tdClass(t) + "></td>"),
      [
        {
          label: "Monthly cost",
          cells: targets.map(t => {
            const p = getPrice(t);
            if (!p) return "<td" + tdClass(t) + ">Unavailable</td>";
            let lines =
              '<div class="kv-row total"><span class="kv-k">Total cost</span><span class="kv-v num">' + esc(cad(p.total)) + "</span></div>" +
              '<div class="kv-row"><span class="kv-k">Compute</span><span class="kv-v num">' + esc(cad(p.compute)) + "</span></div>" +
              '<div class="kv-row"><span class="kv-k">Storage</span><span class="kv-v num">' + esc(cad(p.storage)) + "</span></div>";
            if (p.iops > 0) {
              lines += '<div class="kv-row"><span class="kv-k">Extra IOPS</span><span class="kv-v num">' + esc(cad(p.iops)) + "</span></div>";
            }
            if (t.id === "sql_mi" || t.id === "sql_db") {
              lines += '<div class="kv-row"><span class="kv-k">License (SQL)</span><span class="kv-v num">' + esc(cad(p.license)) + "</span></div>";
            }
            return "<td" + tdClass(t) + '><div class="kv-list">' + lines + "</div></td>";
          })
        },
        {
          label: "Recommended SKU",
          cells: targets.map(t =>
            "<td" + tdClass(t) + '><div class="kv-list">' +
            '<div class="kv-row"><span class="kv-k">Service tier</span><span class="kv-v">' + esc(t.tier) + "</span></div>" +
            '<div class="kv-row"><span class="kv-k">' + esc(t.vcpu_unit) + '</span><span class="kv-v num">' + fmtInt(t.vcpus) + "</span></div>" +
            '<div class="kv-row"><span class="kv-k">Memory (GiB)</span><span class="kv-v num">' + esc(t.ram_gib) + "</span></div>" +
            '<div class="kv-row"><span class="kv-k">Storage (GiB)</span><span class="kv-v num">' + fmtInt(t.storage_gib) + "</span></div>" +
            '<div class="kv-row"><span class="kv-k">Effective IOPS</span><span class="kv-v num">' + fmtInt(t.effective_iops) + "</span></div>" +
            '<div class="kv-row"><span class="kv-k">Processor</span><span class="kv-v">' + esc(t.processor || "—") + "</span></div>" +
            "</div></td>"
          )
        }
      ]
    );

    const tbl = document.getElementById("cmp-table");
    tbl.innerHTML = colsHtml + "<tbody>" + rows + "</tbody>";

    // Bind events
    tbl.querySelectorAll("tr.group-row").forEach(tr => {
      tr.addEventListener("click", () => {
        const g = tr.getAttribute("data-group");
        state.collapsed[g] = !state.collapsed[g];
        renderOverviewTable();
      });
    });
    tbl.querySelectorAll("[data-detail]").forEach(btn => {
      btn.addEventListener("click", () => openDetail(btn.getAttribute("data-detail"), "servers"));
    });
    tbl.querySelectorAll("[data-open-findings]").forEach(btn => {
      btn.addEventListener("click", () => openDetail(btn.getAttribute("data-open-findings"), "findings"));
    });
    tbl.querySelectorAll("[data-why]").forEach(btn => {
      btn.addEventListener("click", () => openWhyModal(btn.getAttribute("data-why")));
    });

    const modelLbl = { payg: "Pay as you go", "1y": "1 year reserved", "3y": "3 year reserved" }[state.model] || state.model;
    document.getElementById("ov-disclaimer").textContent =
      "Estimate (" + DATA.region + ", CAD, " + modelLbl + ") based on live Azure Retail Prices & Oracle Pricelist APIs using " +
      DATA.n_measured_inputs + " of 6 measured workload inputs. Counts compute, storage, paid extra IOPS, and HA configuration. " +
      "Excludes backup storage, enterprise agreements, and taxes.";
  }

  /* ---------------- DETAILED VIEW RENDER ---------------- */
  function openDetail(targetId, tab) {
    state.targetId = targetId;
    state.tab = tab || "servers";
    state.view = "detail";
    renderAll();
    window.scrollTo({ top: 0, behavior: "instant" });
  }

  function closeDetail() {
    state.view = "overview";
    renderAll();
    window.scrollTo({ top: 0, behavior: "instant" });
  }

  function renderDetail() {
    const t = targetById(state.targetId);
    if (!t) return;
    const p = getPrice(t);

    document.getElementById("topbar-title").textContent = DATA.app_num + " Assessment Report";
    document.getElementById("bc-target").textContent = t.short_name;
    document.getElementById("detail-icon").textContent = iconBadgeFor(t.id);
    document.getElementById("detail-switcher").value = t.id;
    document.getElementById("detail-deploy-chip").textContent = t.deployment_type;
    document.getElementById("detail-rec-chip").classList.toggle("view-hidden", !t.is_recommended);

    // KPI Banner
    document.getElementById("detail-kpi").innerHTML =
      '<div><div class="kpi-label">Sizing readiness</div><div class="kpi-val">' + statusHtml(t.readiness) + "</div></div>" +
      '<div><div class="kpi-label">Monthly cost estimate (CAD)</div><div class="kpi-val num">' + esc(p ? cad(p.total) : "Unavailable") + "</div></div>" +
      '<div><div class="kpi-label">Minimum target configuration</div><div class="kpi-val">' + esc(t.sku) + ' <span style="font-weight:400;color:var(--text-muted);font-size:13px;">(' + esc(t.tier) + ")</span></div></div>" +
      '<div><div class="kpi-label">Processor &amp; cores</div><div class="kpi-val">' + esc(t.processor || t.cpu_arch || "—") + "</div></div>";

    // Active tab highlight
    document.querySelectorAll(".tab-btn").forEach(btn => {
      btn.classList.toggle("active", btn.getAttribute("data-tab") === state.tab);
    });
    document.querySelectorAll(".tab-panel").forEach(pnl => {
      pnl.classList.toggle("active", pnl.id === "tab-" + state.tab);
    });

    renderServersTab(t);
    renderFindingsTab(t);
    renderConfigTab(t, p);
  }

  function renderServersTab(t) {
    document.getElementById("srv-summary").innerHTML =
      '<span>Ready: <span class="icon-ok">&#10003;</span> <strong class="num">' + String(t.servers_ready).padStart(2, "0") + "</strong></span>" +
      '<span style="color:#ccc;">|</span>' +
      '<span>Ready with conditions: <span class="icon-warn">!</span> <strong class="num">' + String(t.servers_cond).padStart(2, "0") + "</strong></span>" +
      '<span style="color:#ccc;">|</span>' +
      '<span>Source rollup: <strong class="num">' + fmtInt(DATA.total_vcpus) + " vCPUs · " + esc(DATA.total_ram_gb) + " GB RAM · " + fmtInt(DATA.total_disk_gb) + " GB disk</strong></span>";

    const q = (document.getElementById("srv-search").value || "").trim().toLowerCase();
    const sf = document.getElementById("srv-status-filter").value;
    const filtered = (t.servers || []).filter(s => {
      if (sf !== "all" && s.status !== sf) return false;
      if (!q) return true;
      return (s.fqdn + " " + s.os + " " + s.sku + " " + s.environment).toLowerCase().includes(q);
    });

    const tbody = document.getElementById("srv-tbody");
    if (!filtered.length) {
      tbody.innerHTML = '<tr><td colspan="9" class="empty-row">No servers match the current filter.</td></tr>';
    } else {
      tbody.innerHTML = filtered.map(s =>
        "<tr>" +
        "<td><strong>" + esc(s.fqdn) + "</strong></td>" +
        "<td>" + esc(s.environment) + "</td>" +
        "<td>" + esc(s.os) + "</td>" +
        '<td class="num">' + fmtInt(s.source_vcpus) + "</td>" +
        '<td class="num">' + esc(s.source_ram_gb) + " GB</td>" +
        '<td class="num">' + fmtInt(s.source_disk_gb) + " GB</td>" +
        "<td><strong>" + esc(s.sku) + '</strong><div style="font-size:11.5px;color:var(--text-muted);">' + esc(s.specs) + "</div></td>" +
        '<td class="num">' + fmtInt(s.storage_gib) + " GiB</td>" +
        '<td><div style="display:flex;align-items:center;gap:6px;">' + statusHtml(s.status) + "</div></td>" +
        "</tr>"
      ).join("");
    }

    document.getElementById("srv-footer-note").textContent =
      "Sizing uses " + DATA.n_measured_inputs + " of 6 measured workload inputs (remaining inputs use conservative baseline defaults). Catalog source: " + t.catalog_source + ".";
  }

  function renderFindingsTab(t) {
    document.getElementById("find-summary").innerHTML =
      '<span>Warnings: <span class="icon-warn">!</span> <strong class="num">' + t.warn_count + "</strong></span>" +
      '<span style="color:#ccc;">|</span>' +
      '<span>Informational notes: <span class="icon-info">i</span> <strong class="num">' + t.info_count + "</strong></span>";

    const q = (document.getElementById("find-search").value || "").trim().toLowerCase();
    const tf = document.getElementById("find-type-filter").value;
    const list = (t.findings || []).filter(f => {
      if (tf !== "all" && f.severity !== tf) return false;
      if (!q) return true;
      return (f.title + " " + f.category).toLowerCase().includes(q);
    });

    const tbody = document.getElementById("find-tbody");
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="empty-row">No sizing warnings or findings for this target.</td></tr>';
    } else {
      tbody.innerHTML = list.map(f => {
        const ic = f.severity === "Warning" ? '<span class="icon-warn">!</span>' : '<span class="icon-info">i</span>';
        return "<tr>" +
          '<td><div style="display:flex;align-items:flex-start;gap:8px;">' + ic + "<span>" + esc(f.title) + "</span></div></td>" +
          "<td>" + esc(f.category) + "</td>" +
          "<td>" + esc(f.severity) + "</td>" +
          '<td class="num">' + fmtInt(f.impact) + "</td>" +
          "</tr>";
      }).join("");
    }

    // Processor & hardware sizing rationale
    const cr = t.cpu_recommendation || {};
    let rHtml = '<h3 class="rationale-title">Processor &amp; core recommendation</h3>' +
      '<p class="rationale-sub"><strong>' + esc(cr.processor || "—") + "</strong> &mdash; " + esc(cr.cores_summary || "") + "</p>";
    if (cr.rationale) {
      rHtml += '<p style="margin:0 0 10px;font-size:13px;">' + esc(cr.rationale) + "</p>";
    }
    if (cr.source_note) {
      rHtml += '<p style="margin:0 0 10px;font-size:12.5px;color:var(--text-muted);">&#9432; ' + esc(cr.source_note) + "</p>";
    }
    if (t.reasoning && t.reasoning.length) {
      rHtml += '<div style="border-top:1px solid var(--border-light);padding-top:10px;margin-top:10px;">' +
        t.reasoning.map(r => '<div class="reason-item"><strong>' + esc(r.title) + ":</strong> " + esc(r.text) + "</div>").join("") +
        "</div>";
    }
    document.getElementById("rationale-card").innerHTML = rHtml;
  }

  function renderConfigTab(t, p) {
    const main = document.getElementById("config-main");
    let htmlStr =
      '<div class="config-price-head">' +
      '<div class="config-price-big num">' + esc(p ? cad(p.total) : "Unavailable") + "</div>" +
      '<div style="color:var(--text-muted);font-size:13px;">Average per month</div>' +
      "</div>" +
      '<div class="config-chips">' +
      '<span class="chip">Deployment: ' + esc(t.deployment_type) + "</span>" +
      '<span class="chip">Servers: ' + fmtInt(DATA.servers_selected) + "</span>" +
      '<span class="chip">SKU: ' + esc(t.sku) + "</span>" +
      '<span class="chip">Region: ' + esc(DATA.region) + "</span>" +
      '<span class="chip">Currency: CAD</span>' +
      '<span class="chip">HA: ' + esc(t.ha_mode) + "</span>" +
      "</div>";

    htmlStr += '<div class="cost-section-title">Compute</div>' +
      '<div class="cost-card"><div><div class="cost-card-title">Configuration details</div>' +
      '<div class="cost-card-sub">' + esc(t.tier + " · " + t.vcpus + " " + t.vcpu_unit + " · " + t.ram_gib + " GiB RAM") +
      (t.processor ? " · " + esc(t.processor) : "") + "</div></div>" +
      '<div class="cost-card-amt num">Total : ' + esc(p ? cad(p.compute) : "—") + "</div></div>";

    htmlStr += '<div class="cost-section-title">Storage</div>' +
      '<div class="cost-card"><div><div class="cost-card-title">Configuration details</div>' +
      '<div class="cost-card-sub">Cost calculated based on ' + fmtInt(t.storage_gib) + " GiB provisioned storage (" + fmtInt(t.effective_iops) + " effective IOPS).</div></div>" +
      '<div class="cost-card-amt num">Total : ' + esc(p ? cad(p.storage) : "—") + "</div></div>";

    if (p && p.iops > 0) {
      htmlStr += '<div class="cost-section-title">Extra IOPS</div>' +
        '<div class="cost-card"><div><div class="cost-card-title">Additional provisioned IOPS</div>' +
        '<div class="cost-card-sub">Billed above included free IOPS baseline.</div></div>' +
        '<div class="cost-card-amt num">Total : ' + esc(cad(p.iops)) + "</div></div>";
    }

    if (t.id === "sql_mi" || t.id === "sql_db") {
      const licLabels = { payg: "Pay as you go", ahb: "Azure Hybrid Benefit", failover_rights: "Hybrid failover rights" };
      htmlStr += '<div class="cost-section-title">License costs</div>' +
        '<div class="cost-card"><div><div class="cost-card-title">License (SQL)</div>' +
        '<div class="cost-card-sub">Mode: ' + esc(licLabels[state.sqlLicense] || state.sqlLicense) + "</div></div>" +
        '<div class="cost-card-amt num">' + esc(p ? cad(p.license) : "—") + "</div></div>";
    }

    // Main Configuration Card (like GWRASDBP1-MSSQLSERVER-Pool1)
    htmlStr += '<div class="pool-card">' +
      '<div class="pool-card-head">' + esc(DATA.app_num + " — " + t.full_name) + "</div>" +
      '<div class="pool-grid">' +
      '<div><div class="pool-k">Servers Consolidated</div><div class="pool-v">' + fmtInt(DATA.servers_selected) + " Server(s)</div></div>" +
      '<div><div class="pool-k">Recommended Compute</div><div class="pool-v">' + esc(t.sku + " (" + t.vcpus + " " + t.vcpu_unit + ")") + "</div></div>" +
      '<div><div class="pool-k">Recommended Storage</div><div class="pool-v num">' + fmtInt(t.storage_gib) + " GiB</div></div>" +
      '<div><div class="pool-k">Compute Cost (CAD)</div><div class="pool-v num">' + esc(p ? cad(p.compute) : "—") + "</div></div>" +
      '<div><div class="pool-k">Storage Cost (CAD)</div><div class="pool-v num">' + esc(p ? cad(p.storage) : "—") + "</div></div>" +
      '<div><div class="pool-k">' + ((t.id === "sql_mi" || t.id === "sql_db") ? "License (SQL)" : "Annual Estimate (CAD)") + '</div><div class="pool-v num">' +
        esc(p ? ((t.id === "sql_mi" || t.id === "sql_db") ? cad(p.license) : cad(p.annual)) : "—") + "</div></div>" +
      "</div>" +
      '<button class="link-btn" id="toggle-reason-btn">View recommendation reason</button>' +
      '<div class="reason-box" id="reason-box">' +
      (t.cpu_recommendation && t.cpu_recommendation.rationale
        ? '<div class="reason-item"><strong>Processor &amp; series:</strong> ' + esc(t.cpu_recommendation.rationale) + "</div>"
        : "") +
      (t.reasoning || []).map(r => '<div class="reason-item"><strong>' + esc(r.title) + ":</strong> " + esc(r.text) + "</div>").join("") +
      (p && p.notes && p.notes.length
        ? '<div class="reason-item"><strong>Pricing notes:</strong> ' + esc(p.notes.join(" ")) + "</div>"
        : "") +
      "</div></div>";

    // Optional Conservative / Balanced / Lean comparison if Peak CPU % was provided
    if (t.sizing_options && t.sizing_options.length > 1) {
      htmlStr += '<div class="cost-section-title" style="margin-top:20px;">Headroom options (based on Peak CPU %)</div>' +
        '<div class="data-table-wrap"><table class="data-table" style="min-width:520px;"><thead><tr>' +
        "<th>Profile</th><th>SKU</th><th>Compute</th><th>Storage</th><th>Monthly (CAD)</th></tr></thead><tbody>" +
        t.sizing_options.map(o => {
          const op = getPrice(t, o.prices);
          return "<tr><td><strong>" + esc(o.label) + '</strong><div style="font-size:11.5px;color:var(--text-muted);">' + esc(o.note) + "</div></td>" +
            "<td>" + esc(o.sku) + "</td>" +
            '<td class="num">' + fmtInt(o.vcpus) + " " + esc(t.vcpu_unit) + " · " + esc(o.ram_gib) + " GiB</td>" +
            '<td class="num">' + fmtInt(o.storage_gib) + " GiB</td>" +
            '<td class="num"><strong>' + esc(op ? cad(op.total) : "—") + "</strong></td></tr>";
        }).join("") + "</tbody></table></div>";
    }

    main.innerHTML = htmlStr;

    const rBtn = document.getElementById("toggle-reason-btn");
    const rBox = document.getElementById("reason-box");
    rBtn.addEventListener("click", () => {
      const open = rBox.classList.toggle("open");
      rBtn.textContent = open ? "Hide recommendation reason" : "View recommendation reason";
    });

    // Right Sidebar: SKU Preferences
    const panel = document.getElementById("prefs-panel");
    let pHtml =
      '<h3 class="prefs-title">SKU Preferences</h3>' +
      '<div class="prefs-row"><span>Region</span><span class="prefs-badge">' + esc(DATA.region) + "</span></div>" +
      '<div class="prefs-row"><span>Currency</span><span class="prefs-badge">CAD</span></div>' +
      '<div class="prefs-group-title">Compute</div>' +
      '<div class="prefs-sub-title">Compute Savings</div>' +
      '<label class="radio-label"><input type="radio" name="pref-model" value="payg"' + (state.model === "payg" ? " checked" : "") + "> Pay as you go</label>" +
      '<div class="prefs-sub-title">Reservations</div>' +
      '<label class="radio-label"><input type="radio" name="pref-model" value="1y"' + (state.model === "1y" ? " checked" : "") + "> 1 year reserved</label>" +
      '<label class="radio-label"><input type="radio" name="pref-model" value="3y"' + (state.model === "3y" ? " checked" : "") + "> 3 year reserved</label>";

    if (t.id === "sql_mi" || t.id === "sql_db") {
      pHtml += '<div class="prefs-group-title">SQL License</div>' +
        '<label class="radio-label"><input type="radio" name="pref-sql" value="payg"' + (state.sqlLicense === "payg" ? " checked" : "") + "> Pay as you go</label>" +
        '<label class="radio-label"><input type="radio" name="pref-sql" value="ahb"' + (state.sqlLicense === "ahb" ? " checked" : "") + "> Azure Hybrid Benefit</label>" +
        '<label class="radio-label"><input type="radio" name="pref-sql" value="failover_rights"' + (state.sqlLicense === "failover_rights" ? " checked" : "") + "> Hybrid failover rights</label>";
    } else if (t.id === "oracle_db_azure") {
      pHtml += '<div class="prefs-group-title">Oracle License</div>' +
        '<label class="radio-label"><input type="radio" name="pref-ora" value="li"' + (state.oracleLicense === "li" ? " checked" : "") + "> License Included</label>" +
        '<label class="radio-label"><input type="radio" name="pref-ora" value="byol"' + (state.oracleLicense === "byol" ? " checked" : "") + "> Bring Your Own License (BYOL)</label>";
    }

    const noteText = state.model === "payg"
      ? "Billed hourly with no commitment. Stop or resize at any time."
      : "Reserved capacity pricing amortised monthly over the selected commitment term.";
    pHtml += '<div class="prefs-note">&#9432; ' + esc(noteText) + "</div>";

    panel.innerHTML = pHtml;

    panel.querySelectorAll('input[name="pref-model"]').forEach(el => {
      el.addEventListener("change", () => {
        state.model = el.value;
        document.getElementById("ov-model").value = state.model;
        renderAll();
      });
    });
    panel.querySelectorAll('input[name="pref-sql"]').forEach(el => {
      el.addEventListener("change", () => {
        state.sqlLicense = el.value;
        document.getElementById("ov-sql-lic").value = state.sqlLicense;
        renderAll();
      });
    });
    panel.querySelectorAll('input[name="pref-ora"]').forEach(el => {
      el.addEventListener("change", () => {
        state.oracleLicense = el.value;
        document.getElementById("ov-ora-lic").value = state.oracleLicense;
        renderAll();
      });
    });
  }

  /* ---------------- DRAWER & MODAL ---------------- */
  function openDrawer() {
    document.getElementById("drawer-backdrop").classList.add("open");
    document.getElementById("details-drawer").classList.add("open");
    document.getElementById("details-drawer").setAttribute("aria-hidden", "false");
  }
  function closeDrawer() {
    document.getElementById("drawer-backdrop").classList.remove("open");
    document.getElementById("details-drawer").classList.remove("open");
    document.getElementById("details-drawer").setAttribute("aria-hidden", "true");
  }

  function openWhyModal(targetId) {
    const t = targetById(targetId);
    if (!t) return;
    const q = t.qualitative;
    const hl = q.why_highlight_col;
    document.getElementById("modal-title").textContent = q.why_title;
    document.getElementById("modal-sub").textContent = q.why_subtitle;

    let thead = "<thead><tr><th>Feature</th>" + q.why_columns.map((c, idx) =>
      '<th class="' + (idx === hl ? "hl" : "") + '">' + esc(c) + (idx === hl ? " (Recommended)" : "") + "</th>"
    ).join("") + "</tr></thead>";

    let tbody = "<tbody>" + q.why_rows.map(r =>
      "<tr><td><strong>" + esc(r[0]) + "</strong></td>" +
      r.slice(1).map((cell, idx) =>
        '<td class="' + (idx === hl ? "hl" : "") + '">' + (idx === hl ? '<span class="chk">&#10003;</span>' : "") + esc(cell) + "</td>"
      ).join("") + "</tr>"
    ).join("") + "</tbody>";

    document.getElementById("modal-table").innerHTML = thead + tbody;
    document.getElementById("modal-backdrop").classList.add("open");
    document.getElementById("tier-modal").classList.add("open");
    document.getElementById("tier-modal").setAttribute("aria-hidden", "false");
  }
  function closeWhyModal() {
    document.getElementById("modal-backdrop").classList.remove("open");
    document.getElementById("tier-modal").classList.remove("open");
    document.getElementById("tier-modal").setAttribute("aria-hidden", "true");
  }

  /* ---------------- MASTER RENDER ---------------- */
  function renderAll() {
    const isOv = state.view === "overview";
    document.getElementById("view-overview").classList.toggle("view-hidden", !isOv);
    document.getElementById("view-detail").classList.toggle("view-hidden", isOv);
    if (isOv) {
      document.getElementById("topbar-title").textContent = "Azure migration assessment report";
      renderOverviewTable();
    } else {
      renderDetail();
    }
  }

  // Global event listeners
  document.getElementById("bc-back").addEventListener("click", closeDetail);
  document.getElementById("detail-close").addEventListener("click", closeDetail);
  document.getElementById("drawer-close").addEventListener("click", closeDrawer);
  document.getElementById("drawer-backdrop").addEventListener("click", closeDrawer);
  document.getElementById("modal-close").addEventListener("click", closeWhyModal);
  document.getElementById("modal-backdrop").addEventListener("click", closeWhyModal);
  document.addEventListener("keydown", e => {
    if (e.key === "Escape") { closeDrawer(); closeWhyModal(); }
  });

  document.querySelectorAll(".tab-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      state.tab = btn.getAttribute("data-tab");
      renderDetail();
    });
  });

  document.getElementById("srv-search").addEventListener("input", () => renderServersTab(targetById(state.targetId)));
  document.getElementById("srv-status-filter").addEventListener("change", () => renderServersTab(targetById(state.targetId)));
  document.getElementById("find-search").addEventListener("input", () => renderFindingsTab(targetById(state.targetId)));
  document.getElementById("find-type-filter").addEventListener("change", () => renderFindingsTab(targetById(state.targetId)));

  initOverviewStatic();
  renderAll();
})();
</script>
</body>
</html>
"""
