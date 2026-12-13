"""Automated Streamlit multipage workflow tests using Streamlit AppTest."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

try:
    from streamlit.testing.v1 import AppTest
except ImportError:  # pragma: no cover
    AppTest = None

from src.config import REPO_ROOT
from src.data.init_db import init_db


@unittest.skipIf(AppTest is None, "streamlit is not installed in this Python interpreter")
class StreamlitMultipageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "st_test.db"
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

    def test_step1_ledger_overview(self) -> None:
        at = AppTest.from_file(str(REPO_ROOT / "src/ui/pages/1_ledger_overview.py")).run(timeout=30)
        self.assertFalse(at.exception)
        self.assertEqual(at.title[0].value, "Step 1: Ledger Overview & Case Selection")
        self.assertEqual(len(at.metric), 4)

    def test_step2_agent_investigation_action(self) -> None:
        at = AppTest.from_file(str(REPO_ROOT / "src/ui/pages/2_agent_investigation.py")).run(timeout=30)
        self.assertFalse(at.exception)
        run_btn = next(b for b in at.button if b.label == "Run 5-Stage Audit")
        run_btn.click().run(timeout=30)
        self.assertFalse(at.exception)
        self.assertGreaterEqual(len(at.metric), 4)

    def test_step3_rule_sandbox_action(self) -> None:
        at = AppTest.from_file(str(REPO_ROOT / "src/ui/pages/3_rule_sandbox.py")).run(timeout=30)
        self.assertFalse(at.exception)
        run_btn = next(b for b in at.button if b.label == "Compile Rule & Execute in Sandbox")
        run_btn.click().run(timeout=30)
        self.assertFalse(at.exception)
        self.assertGreaterEqual(len(at.metric), 4)

    def test_step4_sql_and_grounding_actions(self) -> None:
        at = AppTest.from_file(str(REPO_ROOT / "src/ui/pages/4_sql_and_grounding.py")).run(timeout=30)
        self.assertFalse(at.exception)
        for label in ("Verify Grounding", "Execute Guarded SQL"):
            btn = next(b for b in at.button if b.label == label)
            btn.click().run(timeout=30)
            self.assertFalse(at.exception)

    def test_step5_mcp_and_export(self) -> None:
        at = AppTest.from_file(str(REPO_ROOT / "src/ui/pages/5_mcp_and_export.py")).run(timeout=30)
        self.assertFalse(at.exception)
        btn = next(b for b in at.button if b.label == "Invoke MCP Tool")
        btn.click().run(timeout=30)
        self.assertFalse(at.exception)


if __name__ == "__main__":
    unittest.main()
