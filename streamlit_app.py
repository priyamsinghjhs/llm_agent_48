"""Multipage Streamlit entrypoint for AuditStack 48 (sequential 5-step workflow)."""
from __future__ import annotations

import streamlit as st

from src.ui.shared import init_shared_state, inject_theme_css

st.set_page_config(
    page_title="AuditStack 48 — AI Financial Audit Agent & MCP Toolkit",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)

init_shared_state()
inject_theme_css()

pages = [
    st.Page("src/ui/pages/1_ledger_overview.py", title="1. Ledger & Triage", icon="📊", default=True),
    st.Page("src/ui/pages/2_agent_investigation.py", title="2. Agent Investigation", icon="🤖"),
    st.Page("src/ui/pages/3_rule_sandbox.py", title="3. Contract Rule Sandbox", icon="🧪"),
    st.Page("src/ui/pages/4_sql_and_grounding.py", title="4. Grounding & SQL Proof", icon="✅"),
    st.Page("src/ui/pages/5_mcp_and_export.py", title="5. MCP & Export", icon="🔌"),
]

pg = st.navigation(pages)
pg.run()
