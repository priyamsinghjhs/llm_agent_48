"""End-to-end test suite for AuditStack 48."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch

from fastapi.testclient import TestClient

from src.agents.pipeline import _complete_with_grounding_repair, run_investigation
from src.config import REPO_ROOT
from src.data.init_db import db_is_ready, fetch_settlement_bundle, fetch_settlements, init_db
from src.graph import graph
from src.llm import LLMResponse
from src.mcp_server import handle_mcp_jsonrpc
from src.sandbox.runner import run_in_sandbox
from src.server import app
from src.tools.ledger_tools import query_ledger_sql, validate_readonly_sql
from src.tools.symbolic_auditor import (
    audit_transactions_in_sandbox,
    compile_contract_to_rule,
    validate_sql_expression,
)
from src.verification.grounding import validate_auditor_payload, verify_numbers_and_ids


class AuditStackTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_auditstack.db"
        init_db(self.db_path, force=True)
        self._prev_db = os.environ.get("AUDITSTACK_DB_PATH")
        self._prev_llm = os.environ.get("AUDITSTACK_LLM_PROVIDER")
        self._prev_sbx = os.environ.get("AUDITSTACK_SANDBOX")
        os.environ["AUDITSTACK_DB_PATH"] = str(self.db_path)
        os.environ["AUDITSTACK_LLM_PROVIDER"] = "deterministic"
        os.environ["AUDITSTACK_SANDBOX"] = "local"

    def tearDown(self) -> None:
        for key, prev in (
            ("AUDITSTACK_DB_PATH", self._prev_db),
            ("AUDITSTACK_LLM_PROVIDER", self._prev_llm),
            ("AUDITSTACK_SANDBOX", self._prev_sbx),
        ):
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev
        self._tmp.cleanup()

    def test_db_initialization_and_bundle(self) -> None:
        self.assertTrue(db_is_ready(self.db_path))
        rows = fetch_settlements(path=self.db_path)
        self.assertEqual(len(rows), 20)
        bundle = fetch_settlement_bundle("SET0020", path=self.db_path)
        self.assertEqual(bundle["settlement"]["status"], "mismatch")
        self.assertGreater(len(bundle["transactions"]), 0)
        self.assertGreaterEqual(len(bundle["fee_documents"]), 4)

    def test_sql_guardrails(self) -> None:
        self.assertEqual(
            validate_readonly_sql("SELECT settlement_id FROM settlements;"),
            "SELECT settlement_id FROM settlements",
        )
        for bad in (
            "DROP TABLE settlements",
            "DELETE FROM settlements",
            "SELECT * FROM settlements; DROP TABLE settlements",
            "SELECT * FROM settlements -- comment",
            "PRAGMA table_info(settlements)",
        ):
            with self.assertRaises(ValueError):
                validate_readonly_sql(bad)

        with self.assertRaises(ValueError):
            validate_sql_expression("SELECT 1")
        with self.assertRaises(ValueError):
            validate_sql_expression("CASE WHEN 1=1 THEN DROP TABLE settlements END")

        res = query_ledger_sql(
            "SELECT settlement_id, status FROM settlements WHERE status != 'settled' ORDER BY settlement_id",
            db_path=self.db_path,
        )
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["row_count"], 5)

    def test_neuro_symbolic_compile_and_sandbox_audit(self) -> None:
        contract_md = (REPO_ROOT / "samples" / "sample_contract.md").read_text(encoding="utf-8")
        sample_csv = (REPO_ROOT / "samples" / "sample_settlement.csv").read_text(encoding="utf-8")
        rule = compile_contract_to_rule(contract_md, preferred_provider="deterministic")
        self.assertIn("CASE ", rule["sql_expression"])

        audit = audit_transactions_in_sandbox(
            rule["sql_expression"],
            csv_text=sample_csv,
            preferred_sandbox="local",
        )
        self.assertEqual(audit["sandbox"]["backend_used"], "local-isolated")
        self.assertEqual(audit["total_rows"], 6)
        self.assertEqual(audit["leaking_count"], 2)
        self.assertAlmostEqual(audit["total_leakage"], 43.0, places=2)
        leaking_ids = [r["txn_id"] for r in audit["leaking_rows"]]
        self.assertEqual(leaking_ids, ["TXN002", "TXN003"])

    def test_sandbox_isolation_and_error_handling(self) -> None:
        ok_res = run_in_sandbox('import json; print(json.dumps({"hello": "sandbox"}))', preferred_backend="local")
        self.assertTrue(ok_res.ok)
        self.assertEqual(ok_res.output_json, {"hello": "sandbox"})

        err_res = run_in_sandbox("raise RuntimeError('boom')", preferred_backend="local")
        self.assertFalse(err_res.ok)
        self.assertNotEqual(err_res.exit_code, 0)

    def test_grounding_and_golden_fixtures(self) -> None:
        inv_goldens = json.loads((REPO_ROOT / "tests" / "fixtures" / "goldens" / "investigator.json").read_text())
        for item in inv_goldens:
            res = verify_numbers_and_ids(item["expected_output"], item["context"])
            self.assertEqual(res["score"], 1.0, msg=f"Failed golden {item['name']}: {res}")

        aud_goldens = json.loads((REPO_ROOT / "tests" / "fixtures" / "goldens" / "auditor.json").read_text())
        for item in aud_goldens:
            schema_res = validate_auditor_payload(item["expected_output"])
            self.assertTrue(schema_res["valid"], msg=f"Failed schema golden {item['name']}: {schema_res}")

        hallucinated = verify_numbers_and_ids(
            "Settlement SET9999 lost 99999.00 at merchant MER999.",
            "Settlement SET0020 at MER005 had shortfall 135.00.",
        )
        self.assertLess(hallucinated["score"], 1.0)
        self.assertIn(99999.0, hallucinated["unsupported_numbers"])
        self.assertIn("SET9999", hallucinated["unsupported_ids"])

    def test_five_stage_pipeline_and_graph(self) -> None:
        expected_cases = {
            "SET0001": ("approved", "no_action_required", "clean_reconciliation", 0),
            "SET0004": ("needs_review", "raise_dispute", "fee_overcharge", 2),
            "SET0006": ("needs_review", "raise_dispute", "upi_zero_mdr_breach", 2),
            "SET0017": ("needs_review", "raise_dispute", "commercial_card_cap_breach", 1),
            "SET0019": ("needs_review", "escalate_to_treasury", "settlement_sla_delay", 0),
            "SET0020": ("needs_review", "raise_dispute", "short_settlement_with_fee_variance", 2),
        }
        for sid, (verdict, action, root_code, expected_leaks) in expected_cases.items():
            res = run_investigation(sid, preferred_provider="deterministic", preferred_sandbox="local", db_path=self.db_path)
            self.assertEqual(res["settlement_id"], sid)
            self.assertEqual(len(res["audit_trail"]), 5)
            self.assertEqual(len(res["tool_trace"]), 5)
            self.assertEqual(res["root_cause_code"], root_code)
            self.assertEqual(res["sandbox_audit"]["leaking_count"], expected_leaks, msg=f"Unexpected leaks on {sid}")
            self.assertEqual(res["verification"]["grounding"]["score"], 1.0, msg=f"Grounding failed on {sid}: {res['verification']['grounding']}")
            self.assertTrue(res["verification"]["auditor_schema"]["valid"], msg=f"Schema failed on {sid}")
            self.assertEqual(res["stages"]["auditor"]["verdict"], verdict)
            self.assertEqual(res["stages"]["recommendation"]["action"], action)
            self.assertIn("subject", res["dispute_draft"])

        graph_res = graph.invoke(
            {"settlement_id": "SET0004", "preferred_provider": "deterministic", "preferred_sandbox": "local"}
        )
        self.assertEqual(graph_res["result"]["settlement_id"], "SET0004")
        self.assertEqual(graph_res["result"]["verification"]["grounding"]["score"], 1.0)

    def test_self_correction_grounding_repair(self) -> None:
        responses = [
            LLMResponse(text="Settlement SET0020 lost 99999.00 at MER999.", provider="gemini", model="gemini-test", fallback_used=False),
            LLMResponse(text="Settlement SET0020 at MER005 had shortfall 135.00.", provider="gemini", model="gemini-test", fallback_used=False),
        ]
        with patch("src.agents.pipeline.complete_text", side_effect=responses):
            resp, repairs = _complete_with_grounding_repair(
                stage_name="investigator",
                system_prompt="sys",
                user_prompt="usr",
                context_text="Settlement SET0020 merchant MER005 expected 10265.25 settled 10130.25 shortfall 135.00",
                fallback_text="fallback",
                preferred_provider="gemini",
            )
        self.assertEqual(repairs, 1)
        self.assertIn("135.00", resp.text)
        self.assertEqual(resp.provider, "gemini")

    def test_mcp_jsonrpc_protocol(self) -> None:
        init_resp = handle_mcp_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, db_path=self.db_path)
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "auditstack-48-mcp")

        tools_resp = handle_mcp_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, db_path=self.db_path)
        tool_names = [t["name"] for t in tools_resp["result"]["tools"]]
        self.assertEqual(
            tool_names,
            ["list_settlements", "query_ledger_sql", "compile_and_audit_rule", "investigate_settlement", "verify_grounding"],
        )

        call_resp = handle_mcp_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_settlements", "arguments": {"status_filter": "delayed"}},
            },
            db_path=self.db_path,
        )
        self.assertFalse(call_resp["result"]["isError"])
        self.assertEqual(call_resp["result"]["structuredContent"]["count"], 1)

        res_read = handle_mcp_jsonrpc(
            {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "ledger://schema"}},
            db_path=self.db_path,
        )
        self.assertIn("settlements", res_read["result"]["contents"][0]["text"])

        unknown = handle_mcp_jsonrpc({"jsonrpc": "2.0", "id": 5, "method": "unknown/method"}, db_path=self.db_path)
        self.assertEqual(unknown["error"]["code"], -32601)

        rule_call = handle_mcp_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "compile_and_audit_rule",
                    "arguments": {
                        "contract_text": "UPI P2M Transactions: Zero (0.00) MDR fee.",
                        "csv_text": (REPO_ROOT / "samples" / "sample_settlement.csv").read_text(encoding="utf-8"),
                    },
                },
            },
            db_path=self.db_path,
        )
        self.assertFalse(rule_call["result"]["isError"])
        self.assertGreaterEqual(rule_call["result"]["structuredContent"]["sandbox_audit"]["leaking_count"], 1)

        inv_call = handle_mcp_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "investigate_settlement", "arguments": {"settlement_id": "SET0019"}},
            },
            db_path=self.db_path,
        )
        self.assertFalse(inv_call["result"]["isError"])
        self.assertEqual(inv_call["result"]["structuredContent"]["verification"]["grounding"]["score"], 1.0)

    def test_fastapi_endpoints(self) -> None:
        with TestClient(app) as client:
            home = client.get("/")
            self.assertEqual(home.status_code, 200)
            self.assertIn('/manifest.webmanifest', home.text)
            self.assertIn('/static/app.js', home.text)

            manifest_resp = client.get("/manifest.webmanifest")
            self.assertEqual(manifest_resp.status_code, 200)
            manifest = manifest_resp.json()
            self.assertEqual(manifest["display"], "standalone")
            self.assertEqual(manifest["start_url"], "/")
            self.assertEqual(len(manifest["icons"]), 3)
            self.assertEqual(client.get("/manifest.json").status_code, 200)

            sw_resp = client.get("/sw.js")
            self.assertEqual(sw_resp.status_code, 200)
            self.assertEqual(sw_resp.headers.get("service-worker-allowed"), "/")

            for asset in (
                "/static/styles.css",
                "/static/app.js",
                "/static/icon-192.png",
                "/static/icon-512.png",
                "/static/icon.svg",
                "/favicon.ico",
            ):
                self.assertEqual(client.get(asset).status_code, 200, msg=f"Missing static asset {asset}")

            health = client.get("/api/health").json()
            self.assertEqual(health["status"], "ok")
            self.assertIn("local-isolated", health["sandbox_backends"])

            settlements = client.get("/api/settlements").json()
            self.assertEqual(settlements["count"], 20)

            inv = client.post("/api/investigate", json={"settlement_id": "SET0020"}).json()
            self.assertEqual(inv["verification"]["grounding"]["score"], 1.0)

            audit = client.post(
                "/api/audit-rule",
                json={"contract_text": (REPO_ROOT / "samples" / "sample_contract.md").read_text(encoding="utf-8")},
            ).json()
            self.assertEqual(audit["sandbox_audit"]["leaking_count"], 2)

            bad_q = client.post("/api/query", json={"sql": "DROP TABLE settlements"})
            self.assertEqual(bad_q.status_code, 400)

            mcp_wellknown = client.get("/.well-known/mcp.json").json()
            self.assertEqual(len(mcp_wellknown["tools"]), 5)

            agent_wellknown = client.get("/.well-known/agent.json").json()
            self.assertTrue(agent_wellknown["capabilities"]["mcp"])

            mcp_http = client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {
                        "name": "verify_grounding",
                        "arguments": {"claim_text": "SET0020 lost 135.00", "context_text": "SET0020 expected 1000 settled 865"},
                    },
                },
            ).json()
            self.assertEqual(mcp_http["result"]["structuredContent"]["score"], 1.0)


if __name__ == "__main__":
    unittest.main()
