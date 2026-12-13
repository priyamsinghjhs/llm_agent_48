"""Step 5: MCP Server Tester, Wellknown Manifests & Report Export."""
from __future__ import annotations

import json

import streamlit as st

from src.config import REPO_ROOT
from src.mcp_server import handle_mcp_jsonrpc
from src.ui.shared import render_sidebar_status, render_step_footer, render_step_header

render_sidebar_status("5_mcp")
render_step_header(
    5,
    "MCP Integration, Discovery & Export",
    "Test the Model Context Protocol (MCP) tools live, copy client configs, or export your verified audit report.",
)

col_left, col_right = st.columns(2)

with col_left:
    st.subheader("Interactive MCP JSON-RPC Tester")
    call_choice = st.selectbox(
        "MCP Method",
        [
            "tools/list",
            "resources/list",
            "resources/read (ledger://schema)",
            "tools/call: list_settlements (fee_variance)",
            f"tools/call: investigate_settlement ({st.session_state.get('selected_settlement_id', 'SET0020')})",
        ],
    )
    if st.button("Invoke MCP Tool", type="primary"):
        if call_choice == "tools/list":
            req = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        elif call_choice == "resources/list":
            req = {"jsonrpc": "2.0", "id": 2, "method": "resources/list", "params": {}}
        elif call_choice.startswith("resources/read"):
            req = {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "ledger://schema"}}
        elif "list_settlements" in call_choice:
            req = {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "list_settlements", "arguments": {"status_filter": "fee_variance"}},
            }
        else:
            req = {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "investigate_settlement",
                    "arguments": {"settlement_id": st.session_state.get("selected_settlement_id", "SET0020")},
                },
            }
        st.json(handle_mcp_jsonrpc(req))

with col_right:
    st.subheader("Connect External AI Agents & PWA")
    st.markdown("**Claude Desktop / Cursor (`stdio` MCP config):**")
    st.code(
        json.dumps(
            {
                "mcpServers": {
                    "auditstack-48": {
                        "command": "python",
                        "args": [str(REPO_ROOT / "app.py"), "--mcp-stdio"],
                    }
                }
            },
            indent=2,
        ),
        language="json",
    )
    st.markdown("**Wellknown Manifest (`wellknown.json`):**")
    st.json(json.loads((REPO_ROOT / "wellknown.json").read_text(encoding="utf-8")))

    st.subheader("Export Audit Report")
    export_payload = {
        "selected_settlement_id": st.session_state.get("selected_settlement_id"),
        "investigation": st.session_state.get("last_investigation"),
        "rule_audit": st.session_state.get("last_rule_audit"),
    }
    st.download_button(
        "Download Audit Report (JSON)",
        data=json.dumps(export_payload, indent=2),
        file_name=f"auditstack48_{st.session_state.get('selected_settlement_id', 'report')}.json",
        mime="application/json",
        width="stretch",
    )

render_step_footer(prev_page="src/ui/pages/4_sql_and_grounding.py")
