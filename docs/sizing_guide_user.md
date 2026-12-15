# How Azure Sizing Recommendations Work (User Guide)

This guide explains, in plain language, how the app turns your current server inventory into an Azure database recommendation — including the target service, CPU architecture, hardware series, storage, high availability, and estimated monthly cost.

---

## 1. What Goes In

The app starts from the servers mapped to your selected application (from ServiceNow / CMDB / RVTools):

- **Current hardware:** Total vCPUs, RAM (GB), and disk space (GB) across the servers you select.
- **Target Azure resource:** Your choice of **Azure PostgreSQL**, **Azure SQL Managed Instance**, **Oracle Database@Azure**, or **Oracle on Azure VMs**.
- **Environment & High Availability (HA):** Whether the workload is **Production** (turns on HA by default) or **Non-production** (standalone by default).
- **Optional workload measurements:** If you have real measurements — **Peak CPU %**, **Hot working set (GB)**, **Monthly data growth (GB)**, **Peak IOPS**, or **App connections** — the app uses them instead of conservative defaults.

---

## 2. How Compute, Memory, and Storage Are Sized

### Compute (vCores / vCPUs / ECPUs)
- **With Peak CPU %:** The app sizes cores so your busiest hour sits comfortably around a target utilization instead of running at 100%:
  - **Conservative (50% target):** Most headroom for spikes and growth.
  - **Balanced (65% target):** Recommended default.
  - **Lean (80% target):** Lowest cost, least headroom.
- **Without Peak CPU %:** Sizes **1:1** to your currently allocated source cores (only showing the Balanced baseline).

### Memory (RAM)
- **With Hot Working Set:** Sizes RAM to **1.5×** your active working set so hot tables and indexes stay cached in memory.
- **Without Hot Working Set:** Sizes RAM to **1.25×** your current source RAM. On PostgreSQL, if that extra 25% alone would force a jump to a much larger SKU, the app holds RAM at **1:1** and notes it so you don't overpay.

### Storage & IOPS
- **Storage:** Takes your current disk + **12 months of expected growth**, then adds a **+30% safety buffer** (for database overhead such as MVCC/WAL, tempdb, or Oracle redo/FRA logs).
- **IOPS:** If you enter Peak IOPS, the app targets **Peak + 30%**. Because actual performance is limited by the *lower* of the disk's IOPS and the VM's IOPS cap, the recommender automatically bumps the VM size or notes extra paid disk IOPS when needed.

---

## 3. How the Target Service, CPU Architecture & Series Are Chosen

First, the app fetches the **live list of SKUs available in your chosen Azure region** (via your signed-in Azure account if connected, or via public Azure/Oracle pricing APIs if not signed in). It only recommends SKUs that actually exist in that region.

When **CPU architecture** and **Series / generation** are left on **Auto**, the app selects the best fit for your workload:

### Azure Database for PostgreSQL Flexible Server
- **Non-production:** Recommends **Burstable (B-Series)** to keep dev/test costs low (can be stopped off-hours; no zone-redundant HA).
- **Production:** Starts with **General Purpose (Intel v5 / Ice Lake, 4 GiB RAM per vCore)**.
  - Automatically switches to **Memory Optimized (E-Series, 8 GiB RAM per vCore)** if your RAM target would otherwise force buying unnecessary vCores.
  - Recommends **Intel v6 (Emerald Rapids)** when available in the region and your workload has high IOPS (> 6,400) or is migrating from IBM Power / AIX.

### Azure SQL Managed Instance (SQL MI)
- **Service tier:** Defaults to **General Purpose**, automatically switching to **Business Critical** when peak IOPS exceed 20,000 (or if you select it manually).
- **Hardware series:**
  - **Standard-series (Gen5, 5.1 GiB/vCore):** Default for balanced OLTP workloads.
  - **Premium-series (7 GiB/vCore, newer Intel Xeon):** Recommended for higher memory ratios, high IOPS (> 15,000), or large Business Critical storage (> 4 TiB).
  - **Premium-series Memory-optimized (13.6 GiB/vCore):** Recommended when RAM-to-vCore exceeds 7:1.
- **Licensing:** Toggle **Azure Hybrid Benefit (AHB)** on if you are bringing existing SQL Server Software Assurance licenses to remove the SQL license cost.

### Oracle on Azure VMs (IaaS)
- Oracle software licenses are billed per active core, so the recommender **minimizes active vCPUs first**:
  - **High IOPS (> 20,000):** Recommends **Intel Ebdsv5 constrained-core VMs** (high remote storage throughput with fewer licensed cores).
  - **Memory-heavy (> 4 GiB/vCPU):** Recommends **Intel Edsv5 constrained-core VMs** (e.g., `E16-4ds_v5` gives 16-core memory/IO while only licensing 4 active vCPUs ≈ 2 Oracle processor licenses).
  - **Balanced CPU & RAM:** Recommends **AMD EPYC v5** when available for strong VM price-performance.

### Oracle Database@Azure (PaaS)
- **Up to 256 ECPUs:** Recommends **Autonomous Database Serverless** for elastic ECPU scaling on managed Exadata infrastructure.
- **Above 256 ECPUs or > 100,000 IOPS:** Recommends **Exadata Database Service**, preferring **Exadata X11M (AMD EPYC)** when available in the region, or **Exadata X9M (Intel Xeon)**.
- **Licensing:** Toggle **BYOL** to switch between Bring Your Own License and License Included rates.

### Source Hardware Check (IBM Power / AIX & Physical Servers)
- If your inventory shows **IBM Power / AIX** servers, the app displays a note reminding you that POWER cores typically have higher single-thread throughput than x86 vCPUs, so newer-generation processors and load testing are recommended.
- If your inventory includes **physical servers**, the app reminds you to confirm Peak CPU % so dedicated physical cores aren't over-provisioned 1:1.

---

## 4. How Costs Are Estimated

- **Live list prices (CAD):** Pulled from the public Azure Retail Prices API (and Oracle's public Pricelist API for Oracle Database@Azure) for the region and commitment model you choose (**Pay-as-you-go**, **1-year reserved**, or **3-year reserved**).
- **What's included:** Compute, provisioned storage, extra paid IOPS (if needed), High Availability standby/uplift, and license toggles (AHB / BYOL).
- **What's not included:** Backup storage beyond the free allowance, network egress, and separate Oracle VM software licenses (BYOL). Estimates are planning figures, not binding quotes.
