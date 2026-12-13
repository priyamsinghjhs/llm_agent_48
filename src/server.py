"""FastAPI server, PWA Web UI, REST API, Wellknown manifests, and MCP HTTP endpoint."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.agents.pipeline import run_investigation
from src.config import REPO_ROOT, get_settings
from src.data.init_db import ensure_db, fetch_settlements
from src.llm import resolve_provider
from src.mcp_server import MCP_RESOURCES, MCP_TOOLS, SERVER_INFO, handle_mcp_jsonrpc
from src.sandbox.runner import available_sandbox_backends
from src.tools.ledger_tools import query_ledger_sql
from src.tools.symbolic_auditor import audit_transactions_in_sandbox, compile_contract_to_rule
from src.verification.grounding import verify_numbers_and_ids

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def _lifespan(_: FastAPI):
    ensure_db()
    yield


app = FastAPI(
    title="AuditStack 48 — Neuro-Symbolic Financial Audit Agent & MCP Toolkit",
    version="1.0.0",
    description="Open-stack specialized AI agent & MCP server built for AGENT STACK 48.",
    lifespan=_lifespan,
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class InvestigateRequest(BaseModel):
    settlement_id: str = Field(..., min_length=1)
    preferred_provider: str | None = None
    preferred_sandbox: str | None = None


class AuditRuleRequest(BaseModel):
    contract_text: str = Field(..., min_length=1)
    settlement_id: str | None = None
    csv_text: str | None = None
    preferred_provider: str | None = None
    preferred_sandbox: str | None = None


class QueryRequest(BaseModel):
    sql: str = Field(..., min_length=1)
    limit: int = Field(default=50, ge=1, le=500)


class GroundingRequest(BaseModel):
    claim_text: str
    context_text: str


@app.get("/api/health")
def health() -> dict[str, Any]:
    cfg = get_settings()
    provider, model = resolve_provider(settings=cfg)
    return {
        "status": "ok",
        "service": SERVER_INFO["name"],
        "version": SERVER_INFO["version"],
        "db_backend": cfg.db_backend,
        "llm": {"provider": provider, "model": model},
        "sandbox_backends": available_sandbox_backends(cfg),
        "endpoints": {
            "mcp": "/mcp",
            "wellknown_mcp": "/.well-known/mcp.json",
            "wellknown_agent": "/.well-known/agent.json",
            "manifest": "/manifest.webmanifest",
            "service_worker": "/sw.js",
        },
    }


@app.get("/api/settlements")
def list_settlements_api(status: str = "all") -> dict[str, Any]:
    rows = fetch_settlements(status)
    total_expected = round(sum(float(r["expected_amount"]) for r in rows), 2)
    total_settled = round(sum(float(r["settled_amount"]) for r in rows), 2)
    flagged = sum(1 for r in rows if r["status"] != "settled")
    return {
        "count": len(rows),
        "flagged_count": flagged,
        "total_expected": total_expected,
        "total_settled": total_settled,
        "net_variance": round(total_expected - total_settled, 2),
        "settlements": rows,
    }


@app.post("/api/investigate")
def investigate_api(req: InvestigateRequest) -> dict[str, Any]:
    try:
        return run_investigation(
            req.settlement_id,
            preferred_provider=req.preferred_provider,
            preferred_sandbox=req.preferred_sandbox,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/audit-rule")
def audit_rule_api(req: AuditRuleRequest) -> dict[str, Any]:
    try:
        compiled = compile_contract_to_rule(
            req.contract_text,
            preferred_provider=req.preferred_provider,
        )
        csv_text = req.csv_text
        if csv_text is None and req.settlement_id is None:
            sample_csv = REPO_ROOT / "samples" / "sample_settlement.csv"
            if sample_csv.exists():
                csv_text = sample_csv.read_text(encoding="utf-8")
        audit = audit_transactions_in_sandbox(
            compiled["sql_expression"],
            settlement_id=req.settlement_id,
            csv_text=csv_text,
            preferred_sandbox=req.preferred_sandbox,
        )
        return {"compiled_rule": compiled, "sandbox_audit": audit}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/query")
def query_api(req: QueryRequest) -> dict[str, Any]:
    try:
        return query_ledger_sql(req.sql, limit=req.limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/verify-grounding")
def verify_grounding_api(req: GroundingRequest) -> dict[str, Any]:
    return verify_numbers_and_ids(req.claim_text, req.context_text)


@app.post("/mcp")
def mcp_endpoint(payload: dict[str, Any]) -> JSONResponse:
    resp = handle_mcp_jsonrpc(payload)
    if resp is None:
        return JSONResponse(status_code=202, content={"accepted": True})
    return JSONResponse(content=resp)


@app.get("/.well-known/mcp.json")
def wellknown_mcp() -> dict[str, Any]:
    cfg = get_settings()
    return {
        "schema_version": "1.0",
        "name": SERVER_INFO["name"],
        "version": SERVER_INFO["version"],
        "description": "MCP server for neuro-symbolic financial ledger auditing, sandboxed SQL verification, and zero-hallucination numeric grounding.",
        "endpoint": f"{cfg.base_url}/mcp",
        "transport": "streamable-http",
        "stdio_command": "python -m src.mcp_server",
        "license": "MIT",
        "tools": MCP_TOOLS,
        "resources": MCP_RESOURCES,
    }


@app.get("/.well-known/agent.json")
def wellknown_agent() -> dict[str, Any]:
    cfg = get_settings()
    return {
        "name": "AuditStack 48 Financial Audit Agent",
        "description": "5-stage Specialized AI Agent + MCP Toolkit that reasons over ledger anomalies, connects via MCP, acts inside BoxLite/Sandcovery sandboxes, and proves zero-hallucination numeric grounding.",
        "url": cfg.base_url,
        "version": SERVER_INFO["version"],
        "license": "MIT",
        "capabilities": {"streaming": False, "mcp": True, "sandboxes": available_sandbox_backends(cfg)},
        "skills": [
            {"id": t["name"], "name": t["name"], "description": t["description"]}
            for t in MCP_TOOLS
        ],
    }


@app.get("/")
def dashboard() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")


@app.get("/manifest.webmanifest")
@app.get("/manifest.json")
def pwa_manifest() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "manifest.webmanifest",
        media_type="application/manifest+json",
    )


@app.get("/sw.js")
def pwa_service_worker() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


@app.get("/favicon.ico")
def favicon() -> FileResponse:
    return FileResponse(STATIC_DIR / "icon-192.png", media_type="image/png")
