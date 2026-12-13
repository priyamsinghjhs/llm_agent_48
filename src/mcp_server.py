"""Model Context Protocol (MCP) server for AuditStack 48 (HTTP JSON-RPC + stdio)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from src.agents.pipeline import run_investigation
from src.data.init_db import fetch_settlements
from src.tools.ledger_tools import query_ledger_sql, retrieve_fee_policies
from src.tools.symbolic_auditor import audit_transactions_in_sandbox, compile_contract_to_rule
from src.verification.grounding import verify_numbers_and_ids

SERVER_INFO = {
    "name": "auditstack-48-mcp",
    "version": "1.0.0",
}

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_settlements",
        "description": "List synthetic treasury settlement batches, optionally filtered by status (all, settled, fee_variance, delayed, mismatch).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status_filter": {
                    "type": "string",
                    "description": "Filter by status: all, settled, fee_variance, delayed, or mismatch",
                    "default": "all",
                }
            },
        },
    },
    {
        "name": "query_ledger_sql",
        "description": "Execute a guarded read-only SELECT or WITH SQL query against settlements, transactions, fee_documents, or compiled_rules.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "Read-only SQL SELECT/WITH query"},
                "limit": {"type": "integer", "description": "Max rows to return (1-500)", "default": 50},
            },
            "required": ["sql"],
        },
    },
    {
        "name": "compile_and_audit_rule",
        "description": "Compile a natural-language payment fee contract into a guarded SQL CASE rule and execute a DECIMAL leakage audit inside BoxLite, Sandcovery, or an isolated local sandbox.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "contract_text": {"type": "string", "description": "Fee contract clauses in markdown or plain text"},
                "settlement_id": {"type": "string", "description": "Optional settlement ID (e.g. SET0004) to audit"},
                "csv_text": {"type": "string", "description": "Optional raw CSV string with columns txn_id,payment_rail,card_segment,txn_amount,actual_fee"},
                "preferred_sandbox": {"type": "string", "description": "Optional sandbox override: auto, boxlite, sandcovery, local"},
            },
            "required": ["contract_text"],
        },
    },
    {
        "name": "investigate_settlement",
        "description": "Run the 5-stage Specialized AI Agent investigation (Detect -> Investigate -> Synthesize -> Recommend -> Audit+Prove) on a settlement ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "settlement_id": {"type": "string", "description": "Settlement ID such as SET0004, SET0019, or SET0020"},
                "preferred_provider": {"type": "string", "description": "Optional LLM provider override: auto, gemini, openai, anthropic, ollama, deterministic"},
                "preferred_sandbox": {"type": "string", "description": "Optional sandbox override: auto, boxlite, sandcovery, local"},
            },
            "required": ["settlement_id"],
        },
    },
    {
        "name": "verify_grounding",
        "description": "Run zero-LLM deterministic verification checking that all numbers and domain IDs in claim_text are mathematically grounded in context_text.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "claim_text": {"type": "string", "description": "Agent output or financial claim to verify"},
                "context_text": {"type": "string", "description": "Authoritative SQL/ledger source context"},
            },
            "required": ["claim_text", "context_text"],
        },
    },
]

MCP_RESOURCES: list[dict[str, str]] = [
    {
        "uri": "ledger://schema",
        "name": "Ledger Database Schema",
        "description": "Tables and canonical columns exposed by AuditStack 48.",
        "mimeType": "application/json",
    },
    {
        "uri": "ledger://policies",
        "name": "Contract & Fee Policies",
        "description": "Reference fee schedules, caps, and SLA tolerances stored in fee_documents.",
        "mimeType": "application/json",
    },
]


def _call_tool_sync(name: str, arguments: dict[str, Any], db_path: Path | None = None) -> dict[str, Any]:
    if name == "list_settlements":
        rows = fetch_settlements(str(arguments.get("status_filter", "all")), path=db_path)
        return {"count": len(rows), "settlements": rows}

    if name == "query_ledger_sql":
        sql = str(arguments.get("sql", ""))
        limit = int(arguments.get("limit", 50))
        return query_ledger_sql(sql, db_path=db_path, limit=limit)

    if name == "compile_and_audit_rule":
        contract_text = str(arguments.get("contract_text", ""))
        if not contract_text.strip():
            raise ValueError("contract_text is required")
        rule = compile_contract_to_rule(contract_text)
        audit = audit_transactions_in_sandbox(
            rule["sql_expression"],
            settlement_id=arguments.get("settlement_id"),
            csv_text=arguments.get("csv_text"),
            preferred_sandbox=arguments.get("preferred_sandbox"),
            db_path=db_path,
        )
        return {"compiled_rule": rule, "sandbox_audit": audit}

    if name == "investigate_settlement":
        sid = str(arguments.get("settlement_id", "")).strip()
        if not sid:
            raise ValueError("settlement_id is required")
        return run_investigation(
            sid,
            preferred_provider=arguments.get("preferred_provider"),
            preferred_sandbox=arguments.get("preferred_sandbox"),
            db_path=db_path,
        )

    if name == "verify_grounding":
        return verify_numbers_and_ids(
            str(arguments.get("claim_text", "")),
            str(arguments.get("context_text", "")),
        )

    raise KeyError(f"Unknown MCP tool: {name}")


def _read_resource_sync(uri: str, db_path: Path | None = None) -> dict[str, Any]:
    if uri == "ledger://schema":
        return {
            "tables": {
                "settlements": [
                    "settlement_id", "merchant_id", "payment_rail", "card_segment",
                    "gross_amount", "refund_amount", "fee_rate", "expected_fee",
                    "actual_fee", "expected_amount", "settled_amount", "settlement_date", "status",
                ],
                "transactions": [
                    "txn_id", "settlement_id", "payment_rail", "card_segment",
                    "txn_amount", "actual_fee", "txn_date", "type",
                ],
                "fee_documents": ["id", "title", "text"],
                "compiled_rules": ["rule_id", "rule_name", "contract_citation", "sql_expression"],
            }
        }
    if uri == "ledger://policies":
        return {"policies": retrieve_fee_policies("", db_path=db_path)}
    raise KeyError(f"Unknown MCP resource: {uri}")


def handle_mcp_jsonrpc(payload: dict[str, Any], *, db_path: Path | None = None) -> dict[str, Any] | None:
    """Process a single MCP JSON-RPC 2.0 request and return the JSON-RPC response dict."""
    req_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params") or {}

    if method == "notifications/initialized":
        return None if req_id is None else {"jsonrpc": "2.0", "id": req_id, "result": {}}

    try:
        if method == "initialize":
            result = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": SERVER_INFO,
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": MCP_TOOLS}
        elif method == "tools/call":
            tool_name = params.get("name", "")
            args = params.get("arguments") or {}
            tool_out = _call_tool_sync(tool_name, args, db_path=db_path)
            result = {
                "content": [{"type": "text", "text": json.dumps(tool_out, indent=2)}],
                "structuredContent": tool_out,
                "isError": False,
            }
        elif method == "resources/list":
            result = {"resources": MCP_RESOURCES}
        elif method == "resources/read":
            uri = params.get("uri", "")
            data = _read_resource_sync(uri, db_path=db_path)
            result = {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": json.dumps(data, indent=2),
                    }
                ]
            }
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        return {"jsonrpc": "2.0", "id": req_id, "result": result}
    except KeyError as exc:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32602, "message": str(exc)},
        }
    except Exception as exc:  # noqa: BLE001
        if method == "tools/call":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Tool execution error: {exc}"}],
                    "isError": True,
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32603, "message": str(exc)},
        }


def run_stdio_server() -> None:
    """Run MCP over stdio (supports mcp v2 MCPServer, mcp v1 FastMCP, or JSON-RPC stdio)."""
    mcp_cls = None
    try:
        from mcp.server.mcpserver import MCPServer as mcp_cls  # type: ignore
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP as mcp_cls  # type: ignore
        except ImportError:
            mcp_cls = None

    if mcp_cls is not None:
        mcp = mcp_cls("auditstack-48-mcp")

        @mcp.tool()
        def list_settlements(status_filter: str = "all") -> dict[str, Any]:
            return _call_tool_sync("list_settlements", {"status_filter": status_filter})

        @mcp.tool()
        def query_ledger_sql(sql: str, limit: int = 50) -> dict[str, Any]:
            return _call_tool_sync("query_ledger_sql", {"sql": sql, "limit": limit})

        @mcp.tool()
        def compile_and_audit_rule(
            contract_text: str,
            settlement_id: str | None = None,
            csv_text: str | None = None,
            preferred_sandbox: str | None = None,
        ) -> dict[str, Any]:
            return _call_tool_sync(
                "compile_and_audit_rule",
                {
                    "contract_text": contract_text,
                    "settlement_id": settlement_id,
                    "csv_text": csv_text,
                    "preferred_sandbox": preferred_sandbox,
                },
            )

        @mcp.tool()
        def investigate_settlement(
            settlement_id: str,
            preferred_provider: str | None = None,
            preferred_sandbox: str | None = None,
        ) -> dict[str, Any]:
            return _call_tool_sync(
                "investigate_settlement",
                {
                    "settlement_id": settlement_id,
                    "preferred_provider": preferred_provider,
                    "preferred_sandbox": preferred_sandbox,
                },
            )

        @mcp.tool()
        def verify_grounding(claim_text: str, context_text: str) -> dict[str, Any]:
            return _call_tool_sync(
                "verify_grounding",
                {"claim_text": claim_text, "context_text": context_text},
            )

        mcp.run(transport="stdio")
        return

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue
        resp = handle_mcp_jsonrpc(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


def main() -> None:
    run_stdio_server()


if __name__ == "__main__":
    main()
