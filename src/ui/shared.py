"""Shared helpers, session-state workflow tracker, and styling for Streamlit multipage UI."""
from __future__ import annotations

import streamlit as st

from src.config import get_settings
from src.data.init_db import ensure_db, fetch_settlements
from src.llm import resolve_provider
from src.sandbox.runner import available_sandbox_backends

WORKFLOW_STEPS = [
    ("1_ledger", "1. Ledger & Triage"),
    ("2_investigate", "2. Agent Investigation"),
    ("3_sandbox", "3. Contract Rule Sandbox"),
    ("4_grounding", "4. Grounding & SQL Proof"),
    ("5_mcp", "5. MCP & Export"),
]


def init_shared_state() -> None:
    """Initialize database and shared Streamlit session state keys."""
    ensure_db()
    if "selected_settlement_id" not in st.session_state:
        rows = fetch_settlements("all")
        default_sid = next((r["settlement_id"] for r in rows if r["status"] != "settled"), "SET0020")
        st.session_state["selected_settlement_id"] = default_sid
    st.session_state.setdefault("last_investigation", None)
    st.session_state.setdefault("last_rule_audit", None)
    st.session_state.setdefault("preferred_provider", "auto")
    st.session_state.setdefault("preferred_sandbox", "auto")


def inject_theme_css() -> None:
    """Apply clean responsive styling and compact spacing."""
    st.markdown(
        """
        <style>
        .block-container { padding-top: 3.6rem; padding-bottom: 2.5rem; max-width: 1280px; }
        .step-pill { display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; background: #182342; border: 1px solid #2d3e72; color: #b8c7f5; margin-right: 6px; }
        .step-pill.done { background: rgba(45,212,191,0.16); border-color: #2dd4bf; color: #2dd4bf; }
        .step-pill.active { background: rgba(79,124,255,0.22); border-color: #4f7cff; color: #ffffff; }
        [data-testid="stMetricValue"],
        [data-testid="stMetricValue"] > div {
            font-size: 1.35rem !important;
            white-space: normal !important;
            overflow: visible !important;
            text-overflow: unset !important;
            overflow-wrap: break-word !important;
            line-height: 1.25 !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_sidebar_status(current_key: str) -> None:
    """Render runtime settings, workflow checklist, and active case in sidebar."""
    init_shared_state()
    cfg = get_settings()
    provider, model = resolve_provider(settings=cfg)
    sandboxes = available_sandbox_backends(cfg)

    with st.sidebar:
        st.markdown("### AuditStack 48")
        st.caption("Agent Stack 48 · Reason · Connect · Act · Prove")
        st.divider()

        st.markdown("**Active Case**")
        st.info(f"Settlement: `{st.session_state.get('selected_settlement_id', 'SET0020')}`")

        st.markdown("**Workflow Sequence**")
        inv_done = st.session_state.get("last_investigation") is not None
        rule_done = st.session_state.get("last_rule_audit") is not None
        for idx, (key, label) in enumerate(WORKFLOW_STEPS, start=1):
            is_curr = key == current_key
            done = (
                (idx == 1)
                or (idx == 2 and inv_done)
                or (idx == 3 and rule_done)
            )
            prefix = "▶" if is_curr else ("✅" if done else "○")
            st.write(f"{prefix} {label}")

        st.divider()
        st.markdown("**Runtime Overrides**")
        st.session_state["preferred_provider"] = st.selectbox(
            "LLM Provider",
            ["auto", "gemini", "openai", "anthropic", "ollama", "deterministic"],
            index=["auto", "gemini", "openai", "anthropic", "ollama", "deterministic"].index(
                st.session_state.get("preferred_provider", "auto")
            ),
            help=f"Auto currently resolves to: {provider} ({model})",
        )
        st.session_state["preferred_sandbox"] = st.selectbox(
            "Sandbox Backend",
            ["auto", "boxlite", "sandcovery", "local"],
            index=["auto", "boxlite", "sandcovery", "local"].index(
                st.session_state.get("preferred_sandbox", "auto")
            ),
            help=f"Available: {', '.join(sandboxes)}",
        )
        st.caption(f"Detected LLM: `{provider}` | Sandboxes: `{', '.join(sandboxes)}`")


def render_step_header(step_num: int, title: str, subtitle: str) -> None:
    """Render a consistent numbered header across every page."""
    badges = []
    for idx, (_, label) in enumerate(WORKFLOW_STEPS, start=1):
        cls = "active" if idx == step_num else ("done" if idx < step_num else "")
        badges.append(f'<span class="step-pill {cls}">{label}</span>')
    st.markdown("".join(badges), unsafe_allow_html=True)
    st.title(f"Step {step_num}: {title}")
    st.caption(subtitle)


def render_step_footer(prev_page: str | None = None, next_page: str | None = None, next_label: str = "Next Step →") -> None:
    """Render Previous / Next navigation buttons to enforce clean sequence."""
    st.divider()
    col_l, _, col_r = st.columns([1, 2, 1])
    with col_l:
        if prev_page and st.button("← Previous Step", width="stretch"):
            st.switch_page(prev_page)
    with col_r:
        if next_page and st.button(next_label, type="primary", width="stretch"):
            st.switch_page(next_page)
