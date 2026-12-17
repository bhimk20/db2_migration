"""
Application lookup and hardware rollup logic.
Allows looking up an application by Application Number across all uploaded datasets.
"""

import re
import pandas as pd


def normalize_str(val):
    if pd.isna(val):
        return ""
    return str(val).strip()


def parse_ram_to_gb(val):
    """Converts various RAM representations (e.g. 16384 MB, '64 GB', 16) into numeric GB."""
    if pd.isna(val):
        return 0.0
    val_str = str(val).strip().lower()
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)", val_str)
    if not m:
        return 0.0
    num = float(m.group(1))
    if "mb" in val_str or "mib" in val_str or num > 1024:
        # Treat as MB
        return round(num / 1024.0, 1)
    return round(num, 1)


def parse_disk_to_gb(val, is_mib=False):
    """Converts disk capacity (MiB or GB) to numeric GB."""
    if pd.isna(val):
        return 0.0
    val_str = str(val).strip().lower()
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)", val_str)
    if not m:
        return 0.0
    num = float(m.group(1))
    if is_mib or "mib" in val_str or "mb" in val_str or num > 10000:
        return round(num / 1024.0, 1)
    return round(num, 1)


def extract_app_numbers(datasets):
    """Collects all unique application numbers from ARM and BA datasets."""
    app_numbers = set()

    for meta in datasets.values():
        df = meta["df"]
        schema = meta.get("detected_schema", "")

        # Check ARM
        if schema == "ARM SERVICE NOW FILE" or "Number" in df.columns:
            for col in ["Number", "number", "u_number"]:
                if col in df.columns:
                    app_numbers.update(df[col].dropna().astype(str).str.strip().unique())

        # Check BA-AS-A-SERVER
        if schema == "BA-AS-A-SERVER" or "u_business_application_1.number" in df.columns:
            for col in ["u_business_application_1.number", "number"]:
                if col in df.columns:
                    app_numbers.update(df[col].dropna().astype(str).str.strip().unique())

    # Filter out empty or whitespace strings
    return sorted([a for a in app_numbers if a])


def lookup_application(app_number, datasets):
    """
    Given an app_number and the loaded datasets, returns:
    - app_info: dict of application metadata from ARM
    - servers_df: DataFrame of linked servers with matched hardware specs
    - rollup: summary dict of total servers, vCPU, RAM (GB), Allocated Storage (GB), Consumed Storage (GB)
    """
    app_number_clean = str(app_number).strip().lower()

    # 1. Identify dataset DataFrames
    arm_df = None
    ba_df = None
    rv_df = None
    cmdb_df = None
    axonius_df = None

    for meta in datasets.values():
        schema = meta.get("detected_schema")
        df = meta["df"]
        if schema == "ARM SERVICE NOW FILE":
            arm_df = df
        elif schema == "BA-AS-A-SERVER":
            ba_df = df
        elif schema == "RV_TOOLS":
            rv_df = df
        elif schema == "CMDB-CI-SERVER":
            cmdb_df = df
        elif schema == "AXONIUS DEVICES":
            axonius_df = df

    # Fallback to column matching if schema detection didn't set the exact name
    if arm_df is None:
        for meta in datasets.values():
            if "Number" in meta["df"].columns and "Install Status" in meta["df"].columns:
                arm_df = meta["df"]
                break

    if ba_df is None:
        for meta in datasets.values():
            if "u_business_application_1.number" in meta["df"].columns:
                ba_df = meta["df"]
                break

    # 2. Get Application Info from ARM
    app_info = {"Application Number": app_number}
    if arm_df is not None:
        # Match on Number column
        col_candidates = [c for c in arm_df.columns if c.strip().lower() in ["number", "u_number"]]
        if col_candidates:
            match = arm_df[arm_df[col_candidates[0]].astype(str).str.strip().str.lower() == app_number_clean]
            if not match.empty:
                row = match.iloc[0]
                for col in arm_df.columns:
                    if pd.notna(row[col]):
                        app_info[col] = str(row[col])

    # 3. Find Servers from BA-AS-A-SERVER
    servers_list = []
    if ba_df is not None:
        col_app_num = None
        for c in ["u_business_application_1.number", "Number", "number"]:
            if c in ba_df.columns:
                col_app_num = c
                break

        if col_app_num:
            matched_ba = ba_df[ba_df[col_app_num].astype(str).str.strip().str.lower() == app_number_clean]
            for _, row in matched_ba.iterrows():
                fqdn = normalize_str(row.get("u_server_1.fqdn", row.get("fqdn", "")))
                ip = normalize_str(row.get("u_server_1.ip_address", row.get("ip_address", "")))
                app_name = normalize_str(row.get("u_business_application_1", app_info.get("Name", "")))
                is_virt = normalize_str(row.get("u_server_1.virtual", row.get("virtual", "")))
                env = normalize_str(row.get("u_server_1.environment", row.get("environment", "")))
                os_name = normalize_str(row.get("u_server_1.os", row.get("os", "")))

                servers_list.append({
                    "Server FQDN": fqdn,
                    "Hostname": fqdn.split(".")[0] if fqdn else "",
                    "IP Address": ip,
                    "Virtual": is_virt,
                    "Environment": env,
                    "OS": os_name,
                    "Application Name": app_name
                })

    # If BA is not provided but RV/CMDB is, we don't have mapping, but let's check
    if not servers_list and "Name" in app_info and not ba_df:
        # No BA mapping uploaded
        pass

    # 4. Enrich Servers with Hardware Specs (RV_TOOLS primary for VMs, CMDB for physical/fallback)
    enriched_servers = []

    # Pre-index RV_Tools by lowercase FQDN/DNS Name and VM name
    rv_map = {}
    if rv_df is not None:
        for _, r in rv_df.iterrows():
            dns = normalize_str(r.get("DNS Name", "")).lower()
            vm = normalize_str(r.get("VM", "")).lower()
            if dns:
                rv_map[dns] = r
            if vm:
                rv_map[vm] = r

    # Pre-index CMDB by lowercase FQDN and Name
    cmdb_map = {}
    if cmdb_df is not None:
        for _, r in cmdb_df.iterrows():
            fqdn = normalize_str(r.get("fqdn", "")).lower()
            name = normalize_str(r.get("name", "")).lower()
            if fqdn:
                cmdb_map[fqdn] = r
            if name:
                cmdb_map[name] = r

    for s in servers_list:
        fqdn = s["Server FQDN"].lower()
        host = s["Hostname"].lower()

        cpus = 0
        ram_gb = 0.0
        alloc_disk_gb = 0.0
        in_use_disk_gb = 0.0
        hardware_source = "None (Unmatched)"

        # Check RV_Tools first
        rv_match = rv_map.get(fqdn)
        if rv_match is None:
            rv_match = rv_map.get(host)

        if rv_match is not None:
            hardware_source = "RV_TOOLS (VMware)"
            try:
                cpus = int(pd.to_numeric(rv_match.get("CPUs", 0), errors="coerce") or 0)
            except Exception:
                cpus = 0
            ram_gb = parse_ram_to_gb(rv_match.get("Memory", 0))
            alloc_disk_gb = parse_disk_to_gb(rv_match.get("Total disk capacity MiB", 0), is_mib=True)
            in_use_disk_gb = parse_disk_to_gb(rv_match.get("In Use MiB", 0), is_mib=True)
            if not s["OS"] and pd.notna(rv_match.get("OS according to the configuration file")):
                s["OS"] = str(rv_match.get("OS according to the configuration file"))
            s["Virtual"] = "true"
        else:
            # Check CMDB-CI-SERVER
            cmdb_match = cmdb_map.get(fqdn)
            if cmdb_match is None:
                cmdb_match = cmdb_map.get(host)

            if cmdb_match is not None:
                hardware_source = "CMDB-CI-SERVER"
                try:
                    cpus = int(pd.to_numeric(cmdb_match.get("cpu_core_count", 0), errors="coerce") or 0)
                except Exception:
                    cpus = 0
                ram_gb = parse_ram_to_gb(cmdb_match.get("ram", 0))
                alloc_disk_gb = parse_disk_to_gb(cmdb_match.get("disk_space", 0), is_mib=False)
                in_use_disk_gb = alloc_disk_gb  # In-use usually not reported in CMDB
                if not s["OS"] and pd.notna(cmdb_match.get("os")):
                    s["OS"] = str(cmdb_match.get("os"))
                cpu_parts = [
                    normalize_str(cmdb_match.get(col, ""))
                    for col in ("cpu_manufacturer", "cpu_name", "cpu_type", "manufacturer", "model_id")
                    if col in cmdb_match and normalize_str(cmdb_match.get(col, ""))
                ]
                s["CPU Model"] = " ".join(dict.fromkeys(cpu_parts))

        enriched_servers.append({
            "Server FQDN": s["Server FQDN"],
            "IP Address": s["IP Address"],
            "Environment": s["Environment"],
            "Virtual": s["Virtual"],
            "OS": s["OS"],
            "CPU Model": s.get("CPU Model", ""),
            "vCPUs": cpus,
            "RAM (GB)": ram_gb,
            "Allocated Disk (GB)": alloc_disk_gb,
            "In-Use Disk (GB)": in_use_disk_gb,
            "Hardware Source": hardware_source
        })

    servers_df = pd.DataFrame(enriched_servers)

    # 5. Compute Rollup Metrics
    if not servers_df.empty:
        rollup = {
            "Total Servers": len(servers_df),
            "Total vCPUs": int(servers_df["vCPUs"].sum()),
            "Total RAM (GB)": round(servers_df["RAM (GB)"].sum(), 1),
            "Total Allocated Disk (GB)": round(servers_df["Allocated Disk (GB)"].sum(), 1),
            "Total In-Use Disk (GB)": round(servers_df["In-Use Disk (GB)"].sum(), 1),
            "Virtual Servers": int((servers_df["Virtual"].str.lower() == "true").sum()),
            "Physical Servers": int((servers_df["Virtual"].str.lower() != "true").sum()),
            "Source CPU Profile": summarize_source_cpu_profile(servers_df),
        }
    else:
        rollup = {
            "Total Servers": 0,
            "Total vCPUs": 0,
            "Total RAM (GB)": 0.0,
            "Total Allocated Disk (GB)": 0.0,
            "Total In-Use Disk (GB)": 0.0,
            "Virtual Servers": 0,
            "Physical Servers": 0,
            "Source CPU Profile": summarize_source_cpu_profile(servers_df),
        }

    return app_info, servers_df, rollup


def summarize_source_cpu_profile(servers_df: pd.DataFrame) -> dict:
    """Extracts source CPU platform signals (IBM Power/AIX, SPARC, x86_64, physical count, models)."""
    if servers_df is None or servers_df.empty:
        return {"detected_platform": "Unknown", "models": [], "physical_count": 0}
    os_vals = servers_df["OS"].fillna("").astype(str).tolist() if "OS" in servers_df.columns else []
    model_vals = servers_df["CPU Model"].fillna("").astype(str).tolist() if "CPU Model" in servers_df.columns else []
    virt_vals = servers_df["Virtual"].fillna("").astype(str).str.lower().tolist() if "Virtual" in servers_df.columns else []
    combined = " ".join(os_vals + model_vals).lower()
    if any(k in combined for k in ("aix", "power7", "power8", "power9", "power10", "ppc64", "ibm power", "pseries")):
        platform = "IBM Power / AIX"
    elif any(k in combined for k in ("sparc", "solaris")):
        platform = "SPARC"
    elif any(k in combined for k in ("x86", "x64", "xeon", "epyc", "intel", "amd", "linux", "rhel", "red hat", "ubuntu", "suse", "windows", "vmware")):
        platform = "x86_64"
    else:
        platform = "Unknown"
    models = sorted({m.strip() for m in model_vals if m.strip()})
    physical_count = sum(1 for v in virt_vals if v and v != "true")
    return {
        "detected_platform": platform,
        "models": models,
        "physical_count": physical_count,
    }


def generate_app_excel_bytes(
    app_info,
    servers_df,
    rollup,
    azure_rec=None,
    cost_info=None,
    options=None,
    option_costs=None,
    region="",
    price_model="",
    target_label="Azure Database for PostgreSQL Flexible Server",
    catalog_source="",
    all_targets_summary=None,
    **kwargs,
):
    """Generates a concise, table-first Excel sizing report matching DB2 assessment."""
    from core.dataset_loader import convert_df_to_excel_bytes

    app_num = str(app_info.get("Application Number", "")).strip()
    app_name = str(app_info.get("Name", "")).strip()
    app_label = f"{app_num} — {app_name}".strip(" —")
    env = str(app_info.get("Environment", "N/A"))
    crit = str(app_info.get("Business criticality", "N/A"))
    loc = region or (cost_info or {}).get("region", "")
    model = price_model or (cost_info or {}).get("model", "")

    export = {}
    opt_map = options or ({"balanced": {"target_cpu_utilization": 0.65, "rec": azure_rec}} if azure_rec else None)
    if opt_map:
        costs = option_costs or {}
        bal_monthly = costs.get("balanced")
        if bal_monthly is None and cost_info and cost_info.get("monthly") is not None:
            bal_monthly = cost_info["monthly"]

        rec_rows = []
        for name, item in opt_map.items():
            o = item["rec"]
            s = o.get("recommended_sku", {})
            monthly = costs.get(name)
            if monthly is None and name == "balanced" and cost_info:
                monthly = cost_info.get("monthly")
            monthly_val = round(monthly, 2) if monthly is not None else None
            if monthly is not None and bal_monthly is not None:
                delta_val = 0.0 if name == "balanced" else round(monthly - bal_monthly, 2)
            else:
                delta_val = None
            row = {
                "Application": app_label,
                "Target Resource": target_label,
                "Catalog Source": catalog_source or "Default",
                "Location": loc,
                "Pricing": model,
                "Option": name.title(),
                "Tier": s.get("tier", ""),
                "HA": (o.get("reasoning", {}).get("high_availability") or {}).get("mode")
                or ("Zone-redundant HA" if o.get("ha_enabled") else "Standalone"),
                "Target peak CPU": f"{item['target_cpu_utilization']:.0%}",
                "SKU": s.get("sku", ""),
                "CPU Architecture": s.get("cpu_arch", ""),
                "Series": s.get("series_gen", ""),
                "Processor": s.get("processor", ""),
                "vCores": s.get("vcpus", 0),
                "RAM (GiB)": s.get("memory_gib", 0),
                "Storage (GiB)": o.get("target_storage_gib", 0),
                "Effective IOPS": o.get("effective_iops", 0),
                "Monthly cost (CAD)": monthly_val,
                "Delta vs Balanced (CAD/mo)": delta_val,
            }
            if o.get("connections"):
                c = o["connections"]
                row["Connections"] = f"{c['clients']:,} / {c['usable']:,} usable"
            if o.get("capacity_warning"):
                row["Warning"] = o["capacity_warning"]
            rec_rows.append(row)
        export["Recommendation"] = pd.DataFrame(rec_rows)

    if all_targets_summary:
        export["All Targets Comparison"] = pd.DataFrame(all_targets_summary)

    export["Servers"] = servers_df if not servers_df.empty else pd.DataFrame([{"Message": "No host servers mapped"}])
    export["App Summary"] = pd.DataFrame([
        {"Property": "Application", "Value": app_label},
        {"Property": "Environment", "Value": env},
        {"Property": "Business Criticality", "Value": crit},
        {"Property": "IT Owner", "Value": app_info.get("IT Application owner", "N/A")},
        {"Property": "Location", "Value": loc or "N/A"},
        {"Property": "Servers (VM / Physical)", "Value": f"{rollup.get('Total Servers', 0)} ({rollup.get('Virtual Servers', 0)} VM / {rollup.get('Physical Servers', 0)} Physical)"},
        {"Property": "Total Source vCPUs", "Value": rollup.get("Total vCPUs", 0)},
        {"Property": "Total Source RAM (GB)", "Value": rollup.get("Total RAM (GB)", 0.0)},
        {"Property": "Allocated Disk (GB)", "Value": rollup.get("Total Allocated Disk (GB)", 0.0)},
        {"Property": "In-Use Disk (GB)", "Value": rollup.get("Total In-Use Disk (GB)", 0.0)},
    ])
    return convert_df_to_excel_bytes(export)

