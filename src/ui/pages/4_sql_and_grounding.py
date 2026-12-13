"""Step 4: Zero-LLM Grounding Proof & Guarded SQL Explorer."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.tools.ledger_tools import query_ledger_sql
from src.ui.shared import render_sidebar_status, render_step_footer, render_step_header
from src.verification.grounding import verify_numbers_and_ids

render_sidebar_status("4_grounding")
render_step_header(
    4,
    "Grounding Verification & Safe SQL",
    "Verify that AI outputs contain zero hallucinated numbers or IDs, and run guarded read-only SQL queries.",
)

col_g, col_s = st.columns(2)

with col_g:
    st.subheader("Zero-LLM Grounding Verifier")
    g1, g2 = st.columns(2)
    with g1:
        if st.button("Load Grounded Demo", width="stretch"):
            st.session_state["g_claim"] = "Settlement SET0020 at merchant MER005 has expected_amount 10265.25 and settled_amount 10130.25, leaving shortfall 135.00."
            st.session_state["g_ctx"] = "Settlement SET0020 merchant MER005 expected_amount=10265.25 settled_amount=10130.25"
    with g2:
        if st.button("Load Hallucination Demo", width="stretch"):
            st.session_state["g_claim"] = "Settlement SET9999 at merchant MER005 lost 88420.00 due to an unapproved fee."
            st.session_state["g_ctx"] = "Settlement SET0020 merchant MER005 expected_amount=10265.25 settled_amount=10130.25"

    inv = st.session_state.get("last_investigation")
    default_claim = (
        inv["stages"]["investigation"]
        if inv
        else "Settlement SET0020 at merchant MER005 has expected_amount 10265.25 and settled_amount 10130.25, leaving shortfall 135.00."
    )
    default_ctx = (
        f"Settlement {inv['settlement']['settlement_id']} {inv['settlement']['merchant_id']} "
        f"gross_amount={inv['settlement']['gross_amount']:.2f} refund_amount={inv['settlement']['refund_amount']:.2f} "
        f"expected_fee={inv['settlement']['expected_fee']:.2f} actual_fee={inv['settlement']['actual_fee']:.2f} "
        f"expected_amount={inv['settlement']['expected_amount']:.2f} settled_amount={inv['settlement']['settled_amount']:.2f}"
        if inv
        else "Settlement SET0020 merchant MER005 expected_amount=10265.25 settled_amount=10130.25"
    )

    claim = st.text_area("AI Claim Text", value=st.session_state.get("g_claim", default_claim), height=110)
    context = st.text_area("Authoritative Source Context", value=st.session_state.get("g_ctx", default_ctx), height=110)

    if st.button("Verify Grounding", type="primary"):
        res = verify_numbers_and_ids(claim, context)
        if res["score"] == 1.0:
            st.success(f"100% Grounded — {res['supported_count']}/{res['claims_total']} numeric & ID claims verified.")
        else:
            st.error(
                f"Grounding Warning ({res['score'] * 100:.0f}%) — "
                f"Unsupported numbers: {res['unsupported_numbers']}, Unsupported IDs: {res['unsupported_ids']}"
            )
        st.json(res)

with col_s:
    st.subheader("Read-Only SQL Guardrail Explorer")
    sql_presets = {
        "Flagged Settlements": "SELECT settlement_id, merchant_id, payment_rail, expected_amount, settled_amount, status FROM settlements WHERE status != 'settled' ORDER BY settlement_id;",
        "UPI Transactions": "SELECT txn_id, settlement_id, txn_amount, actual_fee, type FROM transactions WHERE payment_rail = 'UPI' ORDER BY actual_fee DESC LIMIT 20;",
        "Fee Policies": "SELECT id, title, text FROM fee_documents ORDER BY id;",
        "Blocked Mutation Test (DROP)": "DROP TABLE settlements;",
    }
    preset_choice = st.selectbox("SQL Preset", list(sql_presets.keys()))
    sql_query = st.text_area("SQL Query", value=sql_presets[preset_choice], height=120)
    if st.button("Execute Guarded SQL", type="primary"):
        try:
            q_res = query_ledger_sql(sql_query, limit=50)
            st.success(f"Returned {q_res['row_count']} rows safely.")
            st.dataframe(pd.DataFrame(q_res["rows"]), width="stretch", hide_index=True)
        except ValueError as exc:
            st.warning(f"Blocked by SQL Guardrail: {exc}")

render_step_footer(
    prev_page="src/ui/pages/3_rule_sandbox.py",
    next_page="src/ui/pages/5_mcp_and_export.py",
    next_label="Next: MCP Server & Export →",
)
