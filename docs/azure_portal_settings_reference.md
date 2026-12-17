# Azure Portal Configuration, Limits & Pricing Reference (Audited)

Compiled from a **live read-only Azure Portal audit** (`canadacentral` & `canadaeast`) and official **Microsoft Learn / Oracle OCI documentation** to align our App Sizing tool 1:1 with Azure Portal controls, limits, and billing meters.

---

## 1. Azure SQL Managed Instance (`Compute + storage` Blade)

### Service Tiers & Control Visibility
| Control / Feature | General Purpose — Next-gen **Enabled** *(Default)* | General Purpose — Next-gen **Disabled** *(Classic)* | Business Critical |
| :--- | :---: | :---: | :---: |
| **Next-gen GP toggle** | Shown (`Enabled`) | Shown (`Disabled`) | **Hidden** |
| **IOPS slider** | **Shown & active** (`3 IOPS/GB` free; min `300`) | **Hidden** *(per-file Page Blob IOPS)* | **Hidden** *(local NVMe SSD, `4,000 IOPS/vCore`)* |
| **Memory in GB slider** | **Active ONLY on Premium-series** (`7–12 GB/vCore`) | **Disabled on all hardware** (fixed `7 GB/vCore`) | **Active ONLY on Premium-series** (`7–12 GB/vCore`) |
| **Zone redundancy** | Available in AZ regions (`canadacentral`); disabled in `canadaeast` | Available in AZ regions | Available in AZ regions |
| **Storage capacity** | 32 GB – 32 TB (step 32 GB) | 32 GB – 16 TB (step 32 GB) | 32 GB – 4 TB (Gen5) / 16 TB (Premium) |

### Hardware Generations & Exact Portal Slider Ticks
| Hardware Generation (Portal Label) | Pricing SKU Code | RAM / vCore | Exact vCore Ticks | Max RAM |
| :--- | :---: | :---: | :--- | :---: |
| **Standard-series (Gen 5)** — *Intel Broadwell* | `Gen5` | `5.1 GB/vCore` | `4, 8, 16, 24, 32, 40, 64, 80` | 408 GB |
| **Premium-series** — *Intel Ice Lake* | `Gen8IM` | `7–12 GB/vCore` *(slider)* | `4, 6, 8, 10, 12, 16, 20, 24, 32, 40, 48, 56, 64, 80, 96, 128` | 560 GB+ |
| **Premium-series - memory optimized** — *Intel Ice Lake* | `Gen8IH` | `13.6 GB/vCore` | `4, 6, 8, 10, 12, 16, 20, 24, 32, 40, 48, 56, 64, 80, 96, 128` | 870.4 GB+ |

### Slider Bounds by vCore Count (Audited in Portal at 256 GB Storage)
| Tier & Hardware | vCores | Memory Slider | Storage Max (GB) | IOPS Slider (Next-gen GP) |
| :--- | :---: | :--- | :---: | :--- |
| **GP Next-gen — Gen5** | 4 / 8 / 16 | 20 / 40 / 81 GB *(disabled)* | 2,048 / 8,192 / 16,384 | `768–6,400` / `768–12,800` / `768–25,600` (`1,600/vCore`, max 80,000) |
| **GP Next-gen — Premium-series** | 4 / 8 / 16 | **Active:** `28–48` / `56–96` / `112–192` GB | 2,048 / 8,192 / 16,384 | `768–6,400` / `768–12,800` / `768–25,600` |
| **GP Next-gen — Prem-MemOpt** | 8 | 108 GB *(disabled)* | 8,192 | `768–12,800` |
| **Business Critical — Gen5** | 8 / 16 | 40 / 81 GB *(disabled)* | 1,024 / 1,024 *(up to 4 TB on higher vCores)* | *Hidden* (`4,000 IOPS/vCore` local NVMe SSD) |
| **Business Critical — Premium-series** | 8 | **Active:** `56–96` GB | 2,048 *(up to 16 TB)* | *Hidden* |

### Licensing, Zone Redundancy & Pricing Rules (`canadacentral` Portal Verified)
- **SQL Server License (3 options):** `Pay-as-you-go`, `Azure Hybrid Benefit`, `Hybrid failover rights` (same discount as AHB: `-$72.975/vCore/mo` USD GP, `-$273.75/vCore/mo` USD BC).
- **Zone Redundancy:** Requires ZRS or GZRS backup storage. Adds `+$80/vCore/mo` USD (GP Gen5) or `+$160/vCore/mo` USD (BC Gen5) AND **doubles (`2×`) storage cost per GB**.
- **Extra Memory (Premium-series above 7 GB/vCore):** Billed at `$9.29/GB/mo` USD (GP) or `$18.58/GB/mo` USD (BC).
- **Free Credits:** `32 GB` storage included free in all tiers; `3 IOPS/GB` (min 300) included free in Next-gen GP; `7 GB/vCore` memory included in Premium-series; PITR backup up to 100% of data storage included free.

---

## 2. Azure Database for PostgreSQL Flexible Server (`canadacentral`)

### Compute Tiers, Processors & Available VM Series (Audited Live)
- **Cluster options:** `Server` *(default)* vs. `Elastic cluster`.
- **Compute processor options (GP & Memory Optimized):** **`AMD`** *(Portal default!)*, **`Intel`**, `ARM` *(disabled in `canadacentral`)*.
- **Portal default (Production):** `General Purpose`, **`Standard_D4ads_v5`** (4 vCores, 16 GiB, 128 GiB Premium SSD v2, 3,000 IOPS, Zonal resiliency Enabled).

| Tier | Available Families in `canadacentral` | vCore Range | Max IOPS Range | Notes |
| :--- | :--- | :---: | :---: | :--- |
| **Burstable** | `Basv1` (`B1ms` – `B20ms`, 8 SKUs) | 1–20 | 640 – 4,320 | **Disabled when Premium SSD v2 is selected** (requires Premium SSD v1); no HA |
| **General Purpose (AMD)** | `D*ads_v6`, `D*as_v6`, `D*ads_v5`, `D*as_v5` (32 SKUs) | 2–96 | 3,200 – 200,000 | 4 GiB/vCore; **v6 IS available in `canadacentral`** |
| **General Purpose (Intel)** | `D*ds_v6`, `D*s_v6`, `D*ds_v5`, `D*s_v5` (36 SKUs) | 2–192 | 3,750 – 400,400 | 4 GiB/vCore; up to 192 vCores on v6 |
| **Memory Optimized (AMD)** | `E*ads_v6`, `E*as_v6`, `E*ads_v5`, `E*as_v5` (36 SKUs) | 2–96 | 3,750 – 200,000 | 8 GiB/vCore |
| **Memory Optimized (Intel)** | `E*ds_v6`, `E*s_v6`, `E*ds_v5`, `E*s_v5` (42 SKUs) | 2–192 | 3,750 – 400,000 | 8 GiB/vCore (up to ~1.8 TiB RAM on v6) |

### Storage, IOPS, Throughput & HA
- **Storage types:** `Premium SSD v2` *(default for GP/MO)*, `Premium SSD` *(required for Burstable)*, `Ultra Disk`.
- **Premium SSD v2 sliders:**
  - Size: `32 – 65,536 GiB` (continuous; cannot shrink).
  - IOPS: `3,000 – 64,000` (`3,000` free; extra `$0.024/IOPS/mo` USD).
  - Throughput: `125 – 750+ MB/s` (`125 MB/s` free; scales up to `0.25 MB/s` per IOPS; extra `$0.096/MB/s/mo` USD).
- **High Availability (Zonal resiliency):** `Disabled (99.9% SLA)` vs. `Enabled (99.99% SLA, Zone-redundant)` with optional same-zone fallback checkbox. Multiplies **Compute + Storage + Extra IOPS + Extra Throughput by 2×**.
- **Backups:** `7 – 35` days retention (default `7`), optional `Geo-redundancy` (create-time only) and `Immutable`.

---

## 3. Oracle Database@Azure

- **Canadian Regions:** `Canada Central` (Dual-zone / Cross-AZ HA: Autonomous, Base DB, Exadata) and `Canada East` (Single-zone: Autonomous, Exadata).

| Offering | Compute Model & Range | RAM | Storage Range | IOPS Slider? | Licensing & HA |
| :--- | :--- | :--- | :--- | :---: | :--- |
| **Autonomous Database Serverless** | **ECPU**: `2 – 512` (step `1`), Compute Auto-Scaling toggle (up to `3×`) | ~2–2.75 GB/ECPU *(fixed, no slider)* | ATP: `20 GB – 384 TB`<br>ADW: `1 TB – 384 TB` (1 TB steps) + Auto-Scaling toggle | **No** *(scales with ECPU on Exadata RDMA)* | **BYOL** (~75% off ECPU) vs. **License Included**; Local / Cross-region Autonomous Data Guard (2× base ECPU + storage) |
| **Base Database Service** | **ECPU**: `VM.BaseDB.x86` (legacy OCPU retiring mid-2026); 1-node or 2-node RAC | `2 GB/ECPU` | `256 GB – 40 TB` (+ Recovery Area + **205 GB** fixed software storage) | **No** *(Performance Mode: `Balanced` vs. `High Performance`)* | BYOL vs. LI; 2-node RAC (EE Extreme) + Data Guard |
| **Exadata Dedicated (X9M / X11M)** | **X9M** (Intel, OCPU, 2–32 DB / 3–64 Storage)<br>**X11M** (AMD, ECPU, 2–32 DB / 3–64 Storage) | X9M: 1,390 GB/DB server<br>X11M: DDR5 up to 42 TB/rack | ASM High Redundancy (triple mirroring) | **No** *(included with Exadata Storage Servers)* | Dedicated Infrastructure/hr + active VM Cluster OCPU/ECPU/hr (BYOL or LI); native RAC + Data Guard |

---

## 4. Oracle Database on Azure VMs (IaaS)

### Recommended VM Families & Uncached Disk Ceilings (4–64 vCPUs)
| Family | Processor | RAM:vCPU | Uncached IOPS Ceiling (4 → 64 vCPUs) | Best For |
| :--- | :--- | :---: | :---: | :--- |
| **`Ebdsv5`** *(Primary)* | Intel Ice Lake | 8:1 | `20,000 → 230,000` (Prem SSD v2 / Ultra) | I/O-intensive Oracle OLTP (highest remote storage throughput) |
| **`Edsv5`** | Intel Ice Lake | 8:1 | `6,400 → 80,000` | Memory-heavy Oracle with moderate IOPS |
| **`Eadsv5`** | AMD EPYC Milan | 8:1 | `6,400 → 80,000` | Lower-cost memory-optimized Oracle |
| **`Ddsv5`** | Intel Ice Lake | 4:1 | `6,400 → 80,000` | Small / dev-test Oracle |
| **`M-series`** | Intel Xeon | 27:1+ | `5,000 → 40,000` (`M8ms–M64ms`) | Ultra-large RAM Oracle workloads |

### Constrained-Core Licensing & Disk Sliders
- **Constrained-core SKUs** (e.g., `Standard_E32-8bds_v5`): cuts active vCPUs to 1/2 or 1/4 while keeping **100% of parent RAM, max disks, and uncached IOPS/throughput**. Billed at parent Azure VM rate, saving 50%–75% on Oracle Processor licenses (`2 active vCPUs = 1 Oracle EE Processor license`; SE2 capped at `≤ 8 active vCPUs`).
- **Disk Sliders:**
  - **Premium SSD v2:** `1 GiB – 64 TiB`, **`3,000 IOPS` & `125 MB/s` free**, up to `80,000 IOPS` / `1,200–2,000 MB/s` (`Host Caching = None`).
  - **Ultra Disk:** `4 GiB – 64 TiB`, **no free baseline**, up to `400,000 IOPS` / `10,000 MB/s`.
- **HA:** Cross-AZ **Oracle Data Guard** (2 matching VMs + FSFO observer in Zone 3). No native RAC on standard Azure IaaS VMs.
