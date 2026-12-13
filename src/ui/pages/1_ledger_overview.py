"""Step 1: Ledger Overview & Exception Triage."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.data.init_db import fetch_settlements
from src.ui.shared import render_sidebar_status, render_step_footer, render_step_header

render_sidebar_status("1_ledger")
render_step_header(
    1,
    "Ledger Overview & Case Selection",
    "Review synthetic settlement batches, spot variances, and select a target case for the 5-stage AI audit.",
)

rows = fetch_settlements("all")
df = pd.DataFrame(rows)
df["variance"] = (df["expected_amount"] - df["settled_amount"]).round(2)

flagged_df = df[df["status"] != "settled"]
c1, c2, c3, c4 = st.columns(4)
c1.metric("Total Settlements", len(df))
c2.metric("Flagged Exceptions", len(flagged_df))
c3.metric("Expected Net", f"{df['expected_amount'].sum():,.2f}")
c4.metric("Recoverable Variance", f"{df['variance'].sum():,.2f}")

st.subheader("Filter & Inspect Settlements")
col_f1, col_f2 = st.columns([1, 2])
with col_f1:
    status_filter = st.selectbox(
        "Status Filter",
        ["needs_action", "all", "fee_variance", "mismatch", "delayed", "settled"],
    )
with col_f2:
    search = st.text_input("Search by Settlement ID, Merchant, or Rail", placeholder="e.g. SET0020, MER005, UPI")

view_df = df.copy()
if status_filter == "needs_action":
    view_df = view_df[view_df["status"] != "settled"]
elif status_filter != "all":
    view_df = view_df[view_df["status"] == status_filter]

if search.strip():
    q = search.strip().lower()
    mask = (
        view_df["settlement_id"].str.lower().str.contains(q)
        | view_df["merchant_id"].str.lower().str.contains(q)
        | view_df["payment_rail"].str.lower().str.contains(q)
    )
    view_df = view_df[mask]

display_cols = [
    "settlement_id",
    "merchant_id",
    "payment_rail",
    "card_segment",
    "expected_amount",
    "settled_amount",
    "variance",
    "status",
    "settlement_date",
]
st.dataframe(view_df[display_cols], width="stretch", hide_index=True)

st.subheader("Select Settlement for Step 2")
selectable_ids = view_df["settlement_id"].tolist() if not view_df.empty else df["settlement_id"].tolist()
current = st.session_state.get("selected_settlement_id", selectable_ids[0])
default_idx = selectable_ids.index(current) if current in selectable_ids else 0

selected = st.selectbox("Target Settlement ID", selectable_ids, index=default_idx)
if selected != st.session_state.get("selected_settlement_id"):
    st.session_state["selected_settlement_id"] = selected
    st.session_state["last_investigation"] = None

render_step_footer(
    next_page="src/ui/pages/2_agent_investigation.py",
    next_label="Next: Run 5-Stage Agent Investigation →",
)
