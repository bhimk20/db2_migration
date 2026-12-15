# Multi-Target Sizing & API Architecture (Developer Overview)

A concise technical guide to how authentication, regional SKU discovery, multi-target sizing, pricing, and UI wiring fit together.

---

## 1. High-Level Flow

```mermaid
flowchart LR
    UI["app.py & app_pages/app_sizing.py"] --> Auth["core/azure_auth.py<br/>(In-app Entra ID OAuth2)"]
    UI --> Lookup["core/app_lookup.py<br/>(Inventory + CPU signals)"]
    UI --> Catalog["core/azure_catalog.py<br/>(Regional SKU discovery)"]
    Auth -->|Bearer token| Catalog
    Catalog --> Rec["core/target_recommender.py<br/>(CPU profile + Target sizing)"]
    Rec --> PG["core/azure_recommender.py<br/>(PostgreSQL rules)"]
    Rec --> Pricing["core/azure_pricing.py<br/>(Azure Retail + Oracle Pricelist)"]
    Pricing --> UI
```

All HTTP calls use Python stdlib (`urllib.request`) and `http.server` — **no local `az` CLI and no Azure SDK packages** are required (`requirements.txt` stays limited to `streamlit`, `pandas`, `openpyxl`, `xlsxwriter`).

---

## 2. Core Modules

### `core/azure_auth.py` — In-App Microsoft Entra ID OAuth 2.0
- Implements two OAuth 2.0 v2.0 flows directly against `login.microsoftonline.com/{tenant}/oauth2/v2.0/...` requesting `https://management.azure.com/user_impersonation offline_access`:
  1. **Browser PKCE (`start_browser_login` / `poll_browser_login`):** Spins up a one-shot `127.0.0.1:<ephemeral_port>` callback server in a daemon thread, opens Microsoft login, validates `state`, and exchanges the code with `code_verifier`.
  2. **Device Code (`start_device_code_login` / `poll_device_code_login`):** Displays `user_code` and `verification_uri` in the sidebar and polls `/token` non-blockingly via `@st.fragment(run_every=2)`.
- Defaults to `tenant="organizations"` and Microsoft's first-party public client ID (`04b07795-8ddb-461a-bbee-02f9e1bf7b46`), with optional user override.
- `get_valid_token(auth_state)` refreshes expired tokens silently via `refresh_token`. Tokens stay strictly in `st.session_state` (never written to disk).

### `core/azure_catalog.py` — 3-Tier Regional SKU Catalog
`load_catalog(target, region, auth_state=None)` returns `(skus, source)` where every SKU follows a normalized dict schema:
`{target, sku, tier, family, vcpus, memory_gib, max_iops, max_storage_gib, ha_supported, zone_redundant, source, cpu_arch, series_gen, processor, meta}`.

Resolution order (cached 24h in `~/.db2_migration/catalog/`):
1. **`arm` (when signed in):** Calls ARM Capabilities / SKUs endpoints directly:
   - PostgreSQL: `Microsoft.DBforPostgreSQL/locations/{region}/capabilities`
   - SQL MI: `Microsoft.Sql/locations/{region}/capabilities`
   - Oracle VMs: `Microsoft.Compute/skus?$filter=location eq '{region}'`
   - Oracle Database@Azure: `Oracle.Database/locations/{region}/dbSystemShapes`
2. **`retail_api` (zero-login fallback):** Discovers regional families/SKUs from `prices.azure.com/api/retail/prices` (PostgreSQL, SQL MI, D/E/Eb v5 VMs) and `apexapps.oracle.com/pls/apex/cetools/api/v1/products/` (Oracle Database@Azure).
3. **`fallback` (offline):** Built-in minimal catalog per target so the app never fails offline.

Also provides `enrich_catalog_cpu_meta()`, `available_cpu_options()`, and `filter_catalog_by_cpu_pref()` (with graceful relaxation if a requested arch/series isn't offered in the region).

### `core/target_recommender.py` & `core/azure_recommender.py` — Sizing Engine
- **`TARGETS`** defines the 4 target IDs (`postgresql`, `sql_mi`, `oracle_db_azure`, `oracle_vm`), display labels, and compute units (`vCores`, `ECPUs`, `Active vCPUs`).
- **`recommend_cpu_profile(...)`** inspects workload targets (vCPUs, RAM:vCPU ratio, `peak_iops * 1.3`, production flag), `source_cpu_profile` (from `core/app_lookup.py:summarize_source_cpu_profile`), and the fetched regional catalog to pick `(recommended_arch, recommended_series, rationale, source_note)`.
- **`recommend_target(...)` / `recommend_target_options(...)`**:
  - Applies auto or user-overridden `(cpu_arch, series_gen)` filter to the regional catalog.
  - Dispatches to `recommend_azure_postgresql` (passing `catalog=...`), `_recommend_sql_mi`, `_recommend_oracle_paas`, or `_recommend_oracle_vm`.
  - Returns a uniform recommendation dict (including `recommended_sku`, `target_storage_gib`, `effective_iops`, `reasoning`, `cpu_recommendation`, and `cpu_pref_note`) across Conservative (50%), Balanced (65%), and Lean (80%) CPU targets.

### `core/azure_pricing.py` — Multi-Target Pricing
- Caches API responses on disk for 24h under `~/.db2_migration/pricing/` (stale copy used offline).
- `load_target_prices(target, region)` and `estimate_target_cost(target, rec, prices, model, ahb, oracle_byol)` normalize all 4 targets into the same cost breakdown dict (`compute`, `storage`, `iops`, `egress`, `monthly`, `annual`, `savings_pct`, `notes`).
- `family_key(sku)` maps both Intel (`Ddsv5`) and AMD (`Dadsv5`) PostgreSQL SKUs to their Retail API meter keys.

---

## 3. UI & Export Integration

- **`app.py`:** Sidebar **Azure connection** expander manages sign-in, subscription selection, and cache refresh.
- **`app_pages/pricing_ui.py`:** Shared `@st.cache_data` wrappers (`_prices`, `get_regional_catalog`), `catalog_source_badge()`, `cost_for()`, and `render_recommendation_cards()`. Defaults to `target="postgresql"` so `app_pages/db2_assessment.py` stays backwards-compatible.
- **`app_pages/app_sizing.py`:**
  - Step 1: Target resource dropdown (`st.selectbox`) + target-specific toggles (SQL MI tier / AHB, Oracle BYOL).
  - Step 2: Region & pricing controls → regional catalog load → `CPU architecture` & `Series / generation` dropdowns (formatted as `Auto (Recommended: ...)` with manual override) → 3-option cards → **Processor & core recommendation** card → per-server breakdown → Excel (`core/app_lookup.py:generate_app_excel_bytes`) & Markdown (`core/azure_recommender.py:generate_azure_markdown_report`) exports.

---

## 4. Adding a New Target Resource

To add another Azure database target (e.g., Azure Cosmos DB or MySQL Flexible Server):
1. Add a `TARGET_*` constant, ARM parser, Retail API builder, offline fallback, and `infer_cpu_meta` / `infer_processor_name` branch in `core/azure_catalog.py`.
2. Add a `TARGETS` entry, `recommend_cpu_profile` branch, and `_recommend_*` function in `core/target_recommender.py`.
3. Add a pricing parser and `estimate_target_cost` branch in `core/azure_pricing.py`.
4. Add any target-specific Step 1 controls in `app_pages/app_sizing.py` (Step 2 cards, processor summary, and exports work automatically).

---

## 5. Tests

Unit tests run offline with mocked HTTP payloads (`pytest`):
- `tests/test_azure_auth.py` — PKCE, JWT parsing, token refresh, subscriptions, device code states.
- `tests/test_azure_catalog.py` — ARM parsers, 3-tier fallback order, CPU/series metadata & filtering.
- `tests/test_target_recommender.py` — Sizing, CPU/series auto-recommendation, overrides, and multi-target pricing.
- `tests/test_azure_pricing.py` — Existing PostgreSQL pricing regression suite.
