"""Step 2: 5-Stage Specialized AI Agent Investigation."""
from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from src.agents.pipeline import run_investigation
from src.data.init_db import fetch_settlements
from src.ui.shared import render_sidebar_status, render_step_footer, render_step_header

render_sidebar_status("2_investigate")
render_step_header(
    2,
    "5-Stage Agent Investigation",
    "Run Anomaly Detector → Investigator (+ Sandbox) → Evidence Synthesizer → Recommendation → Grounded Auditor.",
)

all_ids = [r["settlement_id"] for r in fetch_settlements("all")]
current_sid = st.session_state.get("selected_settlement_id", "SET0020")
idx = all_ids.index(current_sid) if current_sid in all_ids else 0

col_sel, col_btn = st.columns([2, 1])
with col_sel:
    sid = st.selectbox("Settlement Case", all_ids, index=idx)
    st.session_state["selected_settlement_id"] = sid
with col_btn:
    st.write("")
    st.write("")
    trigger = st.button("Run 5-Stage Audit", type="primary", width="stretch")

if trigger:
    with st.status(f"Auditing {sid}...", expanded=True) as status:
        st.write("Executing 5-stage pipeline and sandbox transaction check...")
        res = run_investigation(
            sid,
            preferred_provider=st.session_state.get("preferred_provider", "auto"),
            preferred_sandbox=st.session_state.get("preferred_sandbox", "auto"),
        )
        st.session_state["last_investigation"] = res
        status.update(label=f"Completed investigation for {sid}", state="complete", expanded=False)

result = st.session_state.get("last_investigation")
if result and result.get("settlement_id") == sid:
    auditor = result["stages"]["auditor"]
    rec = result["stages"]["recommendation"]
    grounding = result["verification"]["grounding"]
    sandbox = result["sandbox_audit"]

    m1, m2, m3, m4 = st.columns([1.0, 1.4, 0.9, 1.1])
    action_label = str(rec.get("action", "review")).replace("_", " ").title()
    m1.metric("Auditor Verdict", str(auditor.get("verdict", "needs_review")).replace("_", " ").upper())
    m2.metric("Recommended Action", action_label)
    m3.metric("Expected Recovery", f"{float(rec.get('expected_recovery', 0)):,.2f}")
    m4.metric("Grounding Score", f"{grounding['score'] * 100:.0f}% ({grounding['supported_count']}/{grounding['claims_total']})")

    st.success(auditor.get("cfo_one_liner", rec.get("rationale", "")))
    st.caption(
        f"Root Cause: `{result.get('root_cause_code', 'unknown')}` · "
        f"LLM: `{result['llm_runtime']['provider']} ({result['llm_runtime']['model']})` · "
        f"Sandbox: `{sandbox['sandbox']['backend_used']}` ({sandbox['sandbox']['duration_ms']} ms) · "
        f"Self-Corrections: `{grounding.get('self_correction_attempts', 0)}`"
    )

    tabs = st.tabs(["Checks & Actions", "Tool Call Trace", "5-Agent Trace", "Sandbox Audit Rows", "Dispute Draft", "Grounding Proof", "Raw JSON"])
    with tabs[0]:
        st.dataframe(pd.DataFrame(auditor.get("checks", [])), width="stretch", hide_index=True)
        for sug in auditor.get("suggestions", []):
            st.info(f"**{sug['title']}** ({sug['owner_team']} · priority: {sug['priority']}) — {sug['rationale']}")
    with tabs[1]:
        st.dataframe(pd.DataFrame(result.get("tool_trace", [])), width="stretch", hide_index=True)
    with tabs[2]:
        st.markdown("#### 1. Anomaly Detector")
        st.code(result["stages"]["anomaly"])
        st.markdown("#### 2. Investigator")
        st.write(result["stages"]["investigation"])
        st.markdown("#### 3. Evidence Synthesizer")
        st.markdown(result["stages"]["evidence"])
        st.markdown("#### 4. Recommendation & 5. Auditor")
        st.json({"recommendation": rec, "auditor": auditor})
    with tabs[3]:
        st.write(
            f"Checked **{sandbox['total_rows']}** transactions in `{sandbox['sandbox']['backend_used']}` — "
            f"Leaking rows: **{sandbox['leaking_count']}**, Total leakage: **{sandbox['total_leakage']:.2f}**"
        )
        if sandbox.get("all_rows"):
            st.dataframe(pd.DataFrame(sandbox["all_rows"]), width="stretch", hide_index=True)
    with tabs[4]:
        draft = result.get("dispute_draft", {})
        st.markdown(f"**Recipient:** `{draft.get('recipient', '')}`")
        st.markdown(f"**Subject:** `{draft.get('subject', '')}`")
        st.code(draft.get("body", ""), language="text")
    with tabs[5]:
        st.json(result["verification"])
    with tabs[6]:
        st.code(json.dumps(result, indent=2), language="json")
else:
    st.info("Click **Run 5-Stage Audit** above to inspect this settlement.")

render_step_footer(
    prev_page="src/ui/pages/1_ledger_overview.py",
    next_page="src/ui/pages/3_rule_sandbox.py",
    next_label="Next: Contract Rule Sandbox →",
)
