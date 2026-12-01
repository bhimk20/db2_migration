"""
Shared pricing widgets for the Home and DB2 assessment pages (helper module, not a registered page).
Region and purchase model live in session state, so both pages show the same choice. Currency is CAD.
"""

from typing import Any, Dict, Optional, Tuple

import streamlit as st

from core.azure_pricing import CURRENCY, MODELS, REGIONS, PricingError, estimate_cost, load_prices

REGION_KEY, MODEL_KEY, EGRESS_KEY = "price_region", "price_model", "price_egress_gb"


@st.cache_data(show_spinner="Reading Azure prices...", ttl=3600)
def _prices(region: str) -> Dict[str, Any]:
    return load_prices(region)


def pricing_controls(key: str) -> Tuple[str, str]:
    """Region picker + purchase model. Returns (region, model key 'payg' | '1y' | '3y').
    The choice is kept in plain session keys (widget state is dropped when a page is left), so Home and the
    assessment page show the same values. `key` makes the widget ids unique per page."""
    ss = st.session_state
    c1, c2, c3 = st.columns([2, 3, 2])
    region = c1.selectbox("Azure region", REGIONS, index=REGIONS.index(ss.get(REGION_KEY, REGIONS[0])),
                          key=f"{key}_region", help=f"Prices come live from the Azure Retail Prices API in {CURRENCY}.")
    model = c2.segmented_control("Pricing", list(MODELS), default=ss.get(MODEL_KEY, "Pay-as-you-go"),
                                 key=f"{key}_model", required=True,
                                 help="Reserved = commit to 1 or 3 years for a lower rate. Burstable has no reservations.")
    egress = c3.number_input("Egress (GB / month)", min_value=0.0, step=50.0, value=float(ss.get(EGRESS_KEY, 0.0)),
                             key=f"{key}_egress", help="Data sent from the database out to the internet. The first 100 GB "
                                                       "a month is free. Same-region traffic is not charged here.")
    ss[REGION_KEY], ss[MODEL_KEY], ss[EGRESS_KEY] = region, model, egress
    return region, MODELS[model]


def cost_for(rec: Dict[str, Any], region: str, model: str, warn: bool = True) -> Optional[Dict[str, Any]]:
    """Cost estimate of one recommendation, or None (with a warning) when prices cannot be read."""
    try:
        return estimate_cost(rec, _prices(region), model, st.session_state.get(EGRESS_KEY, 0.0))
    except PricingError as exc:
        if warn:
            st.warning(f"No cost estimate: {exc}", icon=":material/payments:")
        return None


def money(value: float) -> str:
    return f"${value:,.0f} {CURRENCY}"


PRICING_CAPTION = ("Estimate, not a quote. Counts compute, storage, paid extra IOPS, the HA standby and internet egress. "
                   "Backup storage is not included yet. Hybrid Benefit does not apply to PostgreSQL.")
