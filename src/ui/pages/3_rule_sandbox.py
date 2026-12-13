"""Step 3: Neuro-Symbolic Contract-to-SQL Sandbox Auditor."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from src.config import REPO_ROOT
from src.tools.symbolic_auditor import audit_transactions_in_sandbox, compile_contract_to_rule
from src.ui.shared import render_sidebar_status, render_step_footer, render_step_header

render_sidebar_status("3_sandbox")
render_step_header(
    3,
    "Neuro-Symbolic Contract Rule Sandbox",
    "Compile natural-language fee contracts into guarded SQL CASE rules and audit transactions inside BoxLite, Sandcovery, or isolated Python.",
)

sample_contract = (REPO_ROOT / "samples" / "sample_contract.md").read_text(encoding="utf-8")
sample_csv = (REPO_ROOT / "samples" / "sample_settlement.csv").read_text(encoding="utf-8")

preset_col1, preset_col2 = st.columns(2)
with preset_col1:
    if st.button("Load Schedule A Preset", width="stretch"):
        st.session_state["contract_draft"] = sample_contract
with preset_col2:
    if st.button("Load Volume Tier 2.2% Preset", width="stretch"):
        st.session_state["contract_draft"] = (
            "1. UPI P2M Transactions: Zero (0.00) MDR fee.\n"
            "2. Standard Merchants: 2.2% MDR on gross volume."
        )

contract_text = st.text_area(
    "Contract Policy Clauses",
    value=st.session_state.get("contract_draft", sample_contract),
    height=150,
)
st.session_state["contract_draft"] = contract_text

target_mode = st.radio(
    "Transactions to Audit",
    [
        "Bundled Sample CSV (samples/sample_settlement.csv)",
        f"Selected Settlement ({st.session_state.get('selected_settlement_id', 'SET0020')})",
        "Upload Custom CSV",
    ],
    horizontal=True,
)

csv_payload: str | None = None
target_sid: str | None = None
if target_mode.startswith("Bundled"):
    csv_payload = sample_csv
elif target_mode.startswith("Selected"):
    target_sid = st.session_state.get("selected_settlement_id", "SET0020")
else:
    uploaded = st.file_uploader("Upload CSV (`txn_id,payment_rail,card_segment,txn_amount,actual_fee`)", type=["csv"])
    if uploaded is not None:
        csv_payload = uploaded.getvalue().decode("utf-8")
    else:
        csv_payload = st.text_area("Or paste CSV directly", value=sample_csv, height=120)

if st.button("Compile Rule & Execute in Sandbox", type="primary"):
    compiled = compile_contract_to_rule(
        contract_text,
        preferred_provider=st.session_state.get("preferred_provider", "auto"),
    )
    audit = audit_transactions_in_sandbox(
        compiled["sql_expression"],
        settlement_id=target_sid,
        csv_text=csv_payload,
        preferred_sandbox=st.session_state.get("preferred_sandbox", "auto"),
    )
    st.session_state["last_rule_audit"] = {"compiled_rule": compiled, "sandbox_audit": audit}

rule_res = st.session_state.get("last_rule_audit")
if rule_res:
    compiled = rule_res["compiled_rule"]
    audit = rule_res["sandbox_audit"]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Sandbox Backend", audit["sandbox"]["backend_used"])
    c2.metric("Rows Scanned", audit["total_rows"])
    c3.metric("Leaking Transactions", audit["leaking_count"])
    c4.metric("Total Leakage", f"{audit['total_leakage']:,.2f}")

    st.markdown(f"**Compiled Rule:** `{compiled['rule_name']}` (`{compiled['compiler_mode']}`)")
    st.code(compiled["sql_expression"], language="sql")

    if audit.get("all_rows"):
        st.dataframe(pd.DataFrame(audit["all_rows"]), width="stretch", hide_index=True)

render_step_footer(
    prev_page="src/ui/pages/2_agent_investigation.py",
    next_page="src/ui/pages/4_sql_and_grounding.py",
    next_label="Next: Grounding & SQL Proof →",
)
