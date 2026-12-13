# AuditStack 48 — Neuro-Symbolic Financial Audit Agent & MCP Toolkit

Built for **[AGENT STACK 48 — AI Agents & Tools Hackathon](https://lablab.build/ai-hackathons/agent-stack-48-ai-agents-hackathon)** (MIT Licensed, Open-Stack).

**AuditStack 48** is a specialized multi-agent financial ledger auditor and **Model Context Protocol (MCP)** toolkit that lets AI agents compile natural-language payment contracts into guarded SQL rules, execute precision `DECIMAL` audits inside isolated sandboxes (**BoxLite**, **Sandcovery**, or isolated local subprocesses), and verify every numeric claim with zero-LLM mathematical grounding.

---

## Hackathon Track Alignment

* **Track 01 — Specialized AI Agents:** A focused 5-stage Revenue Assurance pipeline (`Anomaly Detector -> Investigator -> Evidence Synthesizer -> Recommendation -> Grounded Auditor`) tailored to payment settlement reconciliation and fee-leakage recovery.
* **Track 02 — Tools & Toolkits for AI Agents:** Standalone **MCP Server** (`stdio` & HTTP `POST /mcp`), **Wellknown** discovery manifests (`/.well-known/mcp.json`, `/.well-known/agent.json`, `wellknown.json`), and sandboxed SQL rule compiler usable by any external agent framework.

## How It Implements the 4 Pillars

1. **01 Reason:** Multi-stage investigation (`src/agents/pipeline.py`) powered by open-stack LLMs (`src/llm.py`) supporting **Google Gemini** (`GEMINI_API_KEY` / Google AI Studio), **OpenAI**, **Anthropic Claude**, **Ollama** (local), and an offline **Deterministic Symbolic** mode.
2. **02 Connect:** Native **MCP** server (`src/mcp_server.py`) exposing 5 tools and 2 resources over both `stdio` and `POST /mcp` JSON-RPC 2.0, plus live **Wellknown** discovery manifests.
3. **03 Act:** Isolated sandbox execution (`src/sandbox/runner.py`) with pluggable support for **BoxLite** (`boxlite` SDK / BoxLite Cloud), **Sandcovery** (`SANDCOVERY_API_KEY`), and isolated `python -I` local sandboxes, guarded by read-only SQL validation (`src/tools/ledger_tools.py`).
4. **04 Prove:** Zero-LLM mathematical & identifier grounding verification (`src/verification/grounding.py`) that verifies every figure and transaction/settlement ID emitted by the agents against raw SQL and sandbox outputs.

---

## Architecture

```text
External AI Agent (Claude / Cursor / Antigravity / ADK / LangGraph)
   │  MCP (stdio or POST /mcp) + /.well-known/mcp.json
   ▼
AuditStack 48 FastAPI + MCP Server (app.py / src/server.py / src/mcp_server.py)
   ├── 5-Stage Agent Pipeline (src/agents/pipeline.py, src/graph.py)
   │     └── Open-Stack LLM Adapter: Gemini | OpenAI | Anthropic | Ollama | Deterministic (src/llm.py)
   ├── Neuro-Symbolic Rule Compiler & Guardrails (src/tools/symbolic_auditor.py, ledger_tools.py)
   ├── Isolated Sandbox Runner: BoxLite | Sandcovery | Local Isolated (src/sandbox/runner.py)
   ├── Cross-Platform SQLite Ledger & Contract Store (src/data/init_db.py)
   └── Deterministic Grounding & Schema Verifier (src/verification/grounding.py)
```

---

## Quick Start

### 1. Install Dependencies

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

> **Zero cloud lock-in:** AuditStack 48 runs immediately with SQLite (Python stdlib) and deterministic neuro-symbolic fallback even when no external API keys are configured.

### 2. Configure Environment (Optional)

Copy `.env.example` to `.env` and add whichever providers you want to enable:

```bash
cp .env.example .env
```

Supported providers (`AUDITSTACK_LLM_PROVIDER=auto`):
* **Google Gemini API** (`GEMINI_API_KEY` or `GOOGLE_API_KEY`)
* **OpenAI / Compatible** (`OPENAI_API_KEY`)
* **Anthropic Claude** (`ANTHROPIC_API_KEY`)
* **Ollama Local** (`OLLAMA_BASE_URL`, `OLLAMA_MODEL`)
* **Deterministic Fallback** (automatic when no LLM key/server is configured)

Supported sandboxes (`AUDITSTACK_SANDBOX=auto`):
* **BoxLite** (`boxlite` Python SDK or `BOXLITE_API_KEY`)
* **Sandcovery** (`SANDCOVERY_API_KEY`)
* **Local Isolated Subprocess** (`python -I` in an ephemeral temp directory — always available)

### 3. Run the UI (Multipage Streamlit or Installable PWA)

**Option A — 5-Step Multipage Streamlit Workflow (Python 3.12 `.venv`):**

```powershell
# Windows (uses .venv automatically):
.\run_streamlit.bat
# Or directly:
.venv\Scripts\python.exe -m streamlit run streamlit_app.py
```

Pages walk sequentially through:
1. **1. Ledger & Triage** — Inspect settlements, filter variances, pick a target case.
2. **2. Agent Investigation** — Run the 5-stage AI audit + sandbox check.
3. **3. Contract Rule Sandbox** — Compile contract clauses to SQL and audit CSVs/settlements.
4. **4. Grounding & SQL Proof** — Verify numeric grounding and test read-only SQL guardrails.
5. **5. MCP & Export** — Test MCP tools live and download JSON audit reports.

**Option B — Installable PWA + REST API + HTTP MCP Server:**

```powershell
.\run_pwa.bat
# Or: .venv\Scripts\python.exe app.py --host 127.0.0.1 --port 8080
```

Open `http://127.0.0.1:8080` to use or install the PWA (`manifest.webmanifest` + `sw.js`) and connect via `POST /mcp` or `/.well-known/mcp.json`.

### 4. Connect as an MCP Server (`stdio` or HTTP)

**Option A — `stdio` transport (Claude Desktop / Cursor / MCP Inspector):**

```json
{
  "mcpServers": {
    "auditstack-48": {
      "command": "python",
      "args": ["-m", "src.mcp_server"]
    }
  }
}
```

**Option B — Streamable HTTP / JSON-RPC (`POST /mcp`):**

```bash
curl -X POST http://localhost:8080/mcp \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

**Exposed MCP Tools:**
* `list_settlements` — List settlement batches filtered by status (`all`, `fee_variance`, `delayed`, `mismatch`, `settled`).
* `query_ledger_sql` — Execute read-only validated SQL (`SELECT` / `WITH`) over `settlements`, `transactions`, `fee_documents`, and `compiled_rules`.
* `compile_and_audit_rule` — Compile natural-language fee clauses into a guarded SQL `CASE` expression and audit transactions inside BoxLite / Sandcovery / local sandbox.
* `investigate_settlement` — Run the full 5-stage agent investigation with sandbox verification and grounding check.
* `verify_grounding` — Run zero-LLM number & domain-ID grounding verification on arbitrary agent outputs.

**Discovery Endpoints (Wellknown & A2A):**
* `GET /.well-known/mcp.json`
* `GET /.well-known/agent.json`
* `GET /api/health`

---

## Tests

Run the full automated verification suite (`unittest`):

```bash
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## Project Structure

```text
├── LICENSE                        # MIT License
├── README.md
├── .env.example
├── .streamlit/config.toml         # Dark theme & headless server settings
├── Dockerfile
├── pyproject.toml
├── requirements.txt
├── wellknown.json                 # Wellknown MCP & A2A manifest
├── app.py                         # Main server (--streamlit / --mcp-stdio / PWA HTTP)
├── streamlit_app.py               # Multipage Streamlit entrypoint (5-step workflow)
├── run_streamlit.bat              # Windows 1-click Streamlit launcher (.venv)
├── run_pwa.bat                    # Windows 1-click PWA + MCP server launcher (.venv)
├── samples/
│   ├── sample_contract.md         # Sample Schedule A processing fee clauses
│   └── sample_settlement.csv      # Sample settlement ledger CSV
├── src/
│   ├── config.py                  # Environment settings
│   ├── llm.py                     # Open-stack LLM client + deterministic fallback
│   ├── graph.py                   # LangGraph-compatible pipeline wrapper
│   ├── mcp_server.py              # MCP server (stdio + JSON-RPC 2.0)
│   ├── server.py                  # FastAPI PWA Web UI, REST API, /mcp, /.well-known/*
│   ├── static/                    # Installable PWA frontend (HTML, CSS, JS, manifest, SW, icons)
│   ├── ui/                        # Multipage Streamlit pages (Steps 1 -> 5) & shared state
│   ├── agents/pipeline.py         # 5-stage specialized audit agent pipeline
│   ├── data/init_db.py            # Cross-platform SQLite ledger initialization
│   ├── sandbox/runner.py          # BoxLite, Sandcovery & isolated local sandbox runner
│   ├── tools/ledger_tools.py      # Read-only SQL guardrail & policy retrieval
│   ├── tools/symbolic_auditor.py  # Contract-to-SQL compiler & sandbox DECIMAL audit
│   └── verification/grounding.py  # Zero-LLM mathematical & ID grounding verifier
└── tests/
    ├── fixtures/goldens/          # Grounding & auditor schema golden fixtures
    └── test_auditstack.py         # End-to-end test suite
```

## License

MIT License — see [LICENSE](LICENSE).
