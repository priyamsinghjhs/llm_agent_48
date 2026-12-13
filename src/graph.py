"""Workflow entrypoint exposing a LangGraph-compatible interface over the AuditStack 48 pipeline."""
from __future__ import annotations

from typing import Any, TypedDict

from src.agents.pipeline import run_investigation

try:
    from langgraph.graph import END, StateGraph
except ImportError:  # pragma: no cover
    END = None
    StateGraph = None


class AgentState(TypedDict, total=False):
    settlement_id: str
    preferred_provider: str | None
    preferred_sandbox: str | None
    result: dict[str, Any]


class _CompiledPipeline:
    """Minimal LangGraph-compatible wrapper when `langgraph` is not installed."""

    def invoke(self, state: AgentState) -> AgentState:
        sid = state["settlement_id"]
        res = run_investigation(
            sid,
            preferred_provider=state.get("preferred_provider"),
            preferred_sandbox=state.get("preferred_sandbox"),
        )
        return {**state, "result": res}


def build_graph():
    """Return a compiled LangGraph StateGraph when installed, or a lightweight compatible runner."""
    if StateGraph is None:
        return _CompiledPipeline()

    def _run_node(state: AgentState) -> AgentState:
        res = run_investigation(
            state["settlement_id"],
            preferred_provider=state.get("preferred_provider"),
            preferred_sandbox=state.get("preferred_sandbox"),
        )
        return {**state, "result": res}

    workflow = StateGraph(AgentState)
    workflow.add_node("auditstack_pipeline", _run_node)
    workflow.set_entry_point("auditstack_pipeline")
    workflow.add_edge("auditstack_pipeline", END)
    return workflow.compile()


graph = build_graph()
