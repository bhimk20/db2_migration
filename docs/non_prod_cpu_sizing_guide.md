# Non-Production Azure Sizing & CPU Architecture Guide

This guide explains, in plain language, how the app recommends **CPU architectures, processor series, and target sizes** for **Non-Production** workloads (Dev, Test, QA, UAT, and Staging).

---

## 1. What Makes Non-Production Different

When **Production workload (adds HA)** is switched **off** (the default for non-production apps):
- **Single-instance deployment:** No secondary standby server, no Data Guard standby VM, and no zone-redundant HA cost uplift.
- **Cost-first CPU & tier defaults:** Where Azure offers a lower-cost dev/test tier (such as PostgreSQL **Burstable B-Series**), the recommender selects it automatically.
- **Live regional availability:** Every recommendation is picked from the actual SKUs available in your selected Azure region (via live Azure ARM APIs when signed in, or public Azure/Oracle pricing APIs when not signed in).

---

## 2. How Cores, Memory, and Storage Are Sized

Before picking a CPU family and SKU, the app calculates your target footprint from the servers you selected:

- **Compute (vCores / vCPUs / ECPUs):**
  - *If Peak CPU % is entered:* Sized so your busiest hour runs at **65% target utilization** (Balanced), alongside **50%** (Conservative) and **80%** (Lean) options.
  - *If Peak CPU % is blank:* Sized **1:1** to your currently allocated source cores.
  - Always floored to the smallest SKU offered by that service in the chosen region.
- **Memory (RAM):**
  - *If Hot Working Set is entered:* Sized to **1.5×** your hot working set.
  - *If blank:* Sized to **1.25×** source RAM. On PostgreSQL, if that extra 25% alone would jump to a larger SKU, RAM is held at **1:1** source RAM so you don't overpay.
- **Storage:** Current disk + **12 months of expected growth** + a **+30% buffer** (for database logs, MVCC/WAL, `tempdb`, or Oracle FRA/redo).

---

## 3. CPU Architecture & Series Recommendations by Database Service (Non-Production)

When **CPU architecture** and **Series / generation** are set to **Auto**, here is what the app recommends for each Azure database service and why:

| Database Service | Default Non-Prod Series & Processor | Why It's Recommended | When It Steps Up |
| :--- | :--- | :--- | :--- |
| **Azure PostgreSQL** | **B-Series (Burstable)**<br>Intel Xeon / AMD EPYC (shared burstable cores) | Lowest cost for dev/test (starts at 1 vCore / 2 GiB RAM). Stop the server off-hours to cut compute spend further. | Only if you manually override to **Intel v5** or **AMD v5** (e.g., for a staging environment that must mirror production without CPU credit limits). |
| **Azure SQL Managed Instance** | **Standard-series (`Gen5`)**<br>Intel Xeon (5.1 GiB RAM/vCore) | Lowest baseline vCore cost for standard OLTP. Built-in local HA only (no zone-redundant uplift). | Steps up to **Premium-series** (7 GiB/vCore, newer Intel Ice Lake/Emerald Rapids) or **Premium-series Memory-optimized** (13.6 GiB/vCore) *only* if that series fits your workload in **fewer vCores** than `Gen5`, or if `Gen5` cannot meet your IOPS/storage target. |
| **Oracle on Azure VMs (IaaS)** | **AMD EPYC v5 (Milan)** *(balanced)* or **Intel Ice Lake Constrained-Core (`Edsv5`/`Ebdsv5`)** *(RAM/IOPS-heavy)* | Single VM (no Data Guard standby). Picks **AMD v5** for best VM price-performance on balanced workloads, or **Intel constrained-core VMs** (e.g., `Standard_E16-4ds_v5`) when RAM (> 4 GiB/vCPU) or IOPS (> 20,000) is high — keeping active vCPUs low to minimize Oracle processor licenses. | Steps up to **Intel `Ebdsv5`** for > 20,000 IOPS, or larger constrained-core VMs as RAM/IOPS grow. |
| **Oracle Database@Azure (PaaS)** | **Autonomous Database Serverless**<br>Managed Exadata (ECPU) | Single instance (no cross-AZ Data Guard standby). Starts as low as 2 ECPUs with elastic scaling for dev/test workloads up to 256 ECPUs. | Steps up to **Exadata X11M (AMD EPYC)** — or **Exadata X9M (Intel Xeon)** if X11M isn't in the region — only above 256 ECPUs or > 100,000 IOPS. |

---

## 4. What the CPU Architectures Mean

- **Intel Xeon (Ice Lake `v5` / Emerald Rapids `v6` / `Gen5` / `Premium-series`):** Broadest regional availability across Azure (including Canada Central), strong single-thread performance, and support for **constrained-core VMs** on Oracle IaaS.
- **AMD EPYC (Milan `v5` / Genoa `v6` / Exadata `X11M`):** Strong price-performance for general-purpose OLTP and balanced VM workloads where constrained-core licensing isn't needed.
- **Burstable (`B-Series`, PostgreSQL only):** Earns CPU credits while idle and bursts when active. Ideal for dev/test and demos; not supported for production, HA, or 1y/3y reservations.
- **Managed Exadata (`ECPU`, Oracle Database@Azure):** Abstracts underlying CPUs into elastic ECPUs so you don't manage VM hardware directly.

---

## 5. Source Hardware Notes

The app also checks your source server inventory for hardware patterns that affect sizing:
- **IBM Power / AIX detected:** Displays a note that POWER cores typically deliver higher single-thread throughput than x86 vCPUs, so you should validate performance under test load.
- **Physical servers detected:** Reminds you to enter **Peak CPU %** (if available) so dedicated physical cores aren't over-provisioned 1:1 on cloud vCPUs.

---

## 6. Overriding the Recommendation

- Both **CPU architecture** and **Series / generation** dropdowns show `Auto (Recommended: ...)` by default and only list options available in your chosen Azure region.
- You can pick any other available architecture or series to compare pricing and specs. When overridden, the **Processor & core recommendation** card displays an **Overridden** badge alongside the original auto-recommendation so you can always see the baseline.
- For **SQL MI** and **Oracle Database@Azure**, you can also toggle **Azure Hybrid Benefit (AHB)** or **BYOL** to see licensing savings immediately.
