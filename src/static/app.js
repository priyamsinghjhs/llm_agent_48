/* AuditStack 48 PWA & Interactive Dashboard Client */
(function () {
  "use strict";

  const state = {
    settlements: [],
    statusFilter: "all",
    searchQuery: "",
    selectedId: null,
    activeInvestigation: null,
    activeSubtab: "summary",
    lastCompiledSql: "",
    deferredInstallPrompt: null,
  };

  const CONTRACT_PRESETS = {
    scheduleA: [
      "### Schedule A: Payment Processing & Fee Agreement",
      "",
      "1. UPI P2M Transactions: Zero (0.00) MDR fee for all transaction values.",
      "2. Commercial Credit Cards: 0.35% of transaction value for amounts strictly greater than 10,000.00, capped at 150.00 per transaction. Amounts <= 10,000.00 incur a flat fee of 25.00.",
    ].join("\n"),
    tier22: [
      "### Volume Tier Schedule",
      "1. UPI P2M Transactions: Zero (0.00) MDR fee.",
      "2. Standard Merchants: 2.2% MDR on gross volume.",
    ].join("\n"),
  };

  const SAMPLE_CSV_TEXT = [
    "txn_id,payment_rail,card_segment,txn_amount,actual_fee",
    "TXN001,UPI,NA,5000.00,0.00",
    "TXN002,UPI,NA,12000.00,18.00",
    "TXN003,CARD,COMMERCIAL_CREDIT,50000.00,175.00",
    "TXN004,CARD,COMMERCIAL_CREDIT,50000.00,150.00",
    "TXN005,CARD,COMMERCIAL_CREDIT,10000.00,25.00",
    "TXN006,CARD,COMMERCIAL_CREDIT,10000.01,35.00",
  ].join("\n");

  const SQL_PRESETS = {
    flagged: "SELECT settlement_id, merchant_id, payment_rail, expected_amount, settled_amount, status FROM settlements WHERE status != 'settled' ORDER BY settlement_id;",
    upi: "SELECT txn_id, settlement_id, txn_amount, actual_fee, type FROM transactions WHERE payment_rail = 'UPI' ORDER BY actual_fee DESC LIMIT 20;",
    policies: "SELECT id, title, text FROM fee_documents ORDER BY id;",
    blocked: "DROP TABLE settlements;",
  };

  const GROUNDING_PRESETS = {
    valid: {
      claim: "Settlement SET0020 at merchant MER005 has expected_amount 10265.25 and settled_amount 10130.25, leaving shortfall 135.00.",
      context: "Settlement SET0020 merchant MER005 expected_amount=10265.25 settled_amount=10130.25",
    },
    hallucinated: {
      claim: "Settlement SET9999 at merchant MER005 lost 88420.00 due to an unapproved 4.9% fee surcharge.",
      context: "Settlement SET0020 merchant MER005 expected_amount=10265.25 settled_amount=10130.25 fee_rate=0.022",
    },
  };

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtMoney(num) {
    const n = Number(num || 0);
    return n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function showToast(message) {
    const el = document.getElementById("toast");
    el.textContent = message;
    el.classList.add("show");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  function statusBadge(status) {
    if (status === "settled") return '<span class="badge badge-ok">settled</span>';
    if (status === "fee_variance") return '<span class="badge badge-warn">fee variance</span>';
    if (status === "delayed") return '<span class="badge badge-warn">delayed</span>';
    if (status === "mismatch") return '<span class="badge badge-bad">mismatch</span>';
    return `<span class="badge badge-info">${esc(status)}</span>`;
  }

  function updateNetworkIndicator() {
    const dot = document.getElementById("netDot");
    const label = document.getElementById("netLabel");
    if (navigator.onLine) {
      dot.classList.remove("offline");
      label.textContent = "Online";
    } else {
      dot.classList.add("offline");
      label.textContent = "Offline (PWA Cache)";
    }
  }

  async function initPwa() {
    updateNetworkIndicator();
    window.addEventListener("online", updateNetworkIndicator);
    window.addEventListener("offline", updateNetworkIndicator);

    if ("serviceWorker" in navigator) {
      try {
        await navigator.serviceWorker.register("/sw.js", { scope: "/" });
      } catch (err) {
        console.warn("Service worker registration skipped:", err);
      }
    }

    const installBtn = document.getElementById("installBtn");
    window.addEventListener("beforeinstallprompt", (e) => {
      e.preventDefault();
      state.deferredInstallPrompt = e;
      installBtn.classList.remove("hidden");
    });

    installBtn.addEventListener("click", async () => {
      if (!state.deferredInstallPrompt) return;
      state.deferredInstallPrompt.prompt();
      await state.deferredInstallPrompt.userChoice;
      state.deferredInstallPrompt = null;
      installBtn.classList.add("hidden");
    });
  }

  function setupNavigation() {
    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const view = btn.getAttribute("data-view");
        document.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        document.querySelectorAll(".view-panel").forEach((panel) => {
          panel.classList.toggle("active", panel.id === `view-${view}`);
        });
      });
    });
  }

  async function loadHealthAndLedger() {
    try {
      const [health, ledger] = await Promise.all([
        fetch("/api/health").then((r) => r.json()),
        fetch("/api/settlements").then((r) => r.json()),
      ]);

      document.getElementById("llmStatus").textContent = `${health.llm.provider}`;
      document.getElementById("sandboxStatus").textContent = health.sandbox_backends[0] || "local";

      document.getElementById("kpiTotal").textContent = ledger.count;
      document.getElementById("kpiFlagged").textContent = ledger.flagged_count;
      document.getElementById("kpiExpected").textContent = fmtMoney(ledger.total_expected);
      document.getElementById("kpiVariance").textContent = fmtMoney(ledger.net_variance);

      state.settlements = ledger.settlements || [];
      renderLedgerTable();
    } catch (err) {
      showToast(`Failed to load ledger: ${err.message}`);
    }
  }

  function renderLedgerTable() {
    const tbody = document.getElementById("ledgerTbody");
    const q = state.searchQuery.trim().toLowerCase();
    const filtered = state.settlements.filter((row) => {
      if (state.statusFilter === "flagged" && row.status === "settled") return false;
      if (state.statusFilter !== "all" && state.statusFilter !== "flagged" && row.status !== state.statusFilter) {
        return false;
      }
      if (q) {
        const hay = `${row.settlement_id} ${row.merchant_id} ${row.payment_rail} ${row.status}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (filtered.length === 0) {
      tbody.innerHTML = '<tr><td colspan="6" class="muted">No settlements match your filter.</td></tr>';
      return;
    }

    tbody.innerHTML = filtered
      .map((row) => {
        const variance = Number(row.expected_amount) - Number(row.settled_amount);
        const isSelected = state.selectedId === row.settlement_id;
        return `
          <tr class="clickable ${isSelected ? "selected" : ""}" data-sid="${esc(row.settlement_id)}">
            <td><strong>${esc(row.settlement_id)}</strong></td>
            <td>${esc(row.merchant_id)}</td>
            <td>${esc(row.payment_rail)}</td>
            <td>${fmtMoney(variance)}</td>
            <td>${statusBadge(row.status)}</td>
            <td><button class="btn btn-secondary btn-sm" type="button" data-audit-sid="${esc(row.settlement_id)}">Audit</button></td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("tr[data-sid]").forEach((tr) => {
      tr.addEventListener("click", () => {
        const sid = tr.getAttribute("data-sid");
        investigateById(sid);
      });
    });
  }

  async function investigateById(sid) {
    if (!sid) return;
    state.selectedId = sid;
    renderLedgerTable();

    document.getElementById("invTitle").textContent = `Investigation: ${sid}`;
    document.getElementById("invSubtitle").textContent = "Running 5-stage pipeline + sandbox verification...";
    document.getElementById("invEmpty").classList.add("hidden");
    document.getElementById("invResult").classList.remove("hidden");
    document.getElementById("invBanner").innerHTML = '<div class="muted">Running agents &amp; grounding checks...</div>';
    document.getElementById("invSubtabContent").innerHTML = "";

    try {
      const res = await fetch("/api/investigate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ settlement_id: sid }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `HTTP ${res.status}`);
      }
      const data = await res.json();
      state.activeInvestigation = data;
      document.getElementById("rerunInvBtn").classList.remove("hidden");
      renderInvestigation();
    } catch (err) {
      document.getElementById("invBanner").innerHTML = `<span class="badge badge-bad">Error</span> ${esc(err.message)}`;
    }
  }

  function renderInvestigation() {
    const d = state.activeInvestigation;
    if (!d) return;

    const auditor = d.stages.auditor || {};
    const rec = d.stages.recommendation || {};
    const grounding = d.verification.grounding || {};
    const sandbox = d.sandbox_audit || {};
    const verdict = auditor.verdict || "needs_review";
    const verdictBadge =
      verdict === "approved"
        ? '<span class="badge badge-ok">Approved</span>'
        : '<span class="badge badge-warn">Needs Review</span>';
    const groundingBadge =
      grounding.score === 1
        ? `<span class="badge badge-ok">100% Grounded (${grounding.supported_count}/${grounding.claims_total} claims)</span>`
        : `<span class="badge badge-warn">Grounding ${(Number(grounding.score || 0) * 100).toFixed(0)}%</span>`;

    document.getElementById("invSubtitle").textContent =
      `${d.settlement.merchant_id} · ${d.settlement.payment_rail} · Root cause: ${d.root_cause_code || "—"} · Sandbox: ${sandbox.sandbox.backend_used} (${sandbox.sandbox.duration_ms} ms)`;

    document.getElementById("invBanner").innerHTML = `
      <div style="display:flex; flex-wrap:wrap; gap:8px; align-items:center; justify-content:space-between;">
        <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
          ${verdictBadge}
          <span class="badge badge-info">${esc(String(rec.action || "").replace(/_/g, " "))}</span>
          <span class="badge badge-info">${esc(String(d.root_cause_code || "").replace(/_/g, " "))}</span>
          ${groundingBadge}
        </div>
        <div class="muted">Confidence: <strong>${esc(rec.confidence ?? auditor.confidence ?? "—")}%</strong> · Recovery: <strong>${fmtMoney(rec.expected_recovery)}</strong></div>
      </div>
      <div style="font-size:14px; font-weight:600;">${esc(auditor.cfo_one_liner || rec.rationale || "")}</div>
    `;

    const box = document.getElementById("invSubtabContent");
    if (state.activeSubtab === "tools") {
      const calls = d.tool_trace || [];
      box.innerHTML = `
        <div class="table-wrap">
          <table>
            <thead><tr><th>Tool</th><th>Arguments</th><th>Result Summary</th></tr></thead>
            <tbody>
              ${calls.map((t) => `<tr><td><strong><code>${esc(t.tool)}</code></strong></td><td class="muted"><code>${esc(JSON.stringify(t.args))}</code></td><td>${esc(t.summary)}</td></tr>`).join("")}
            </tbody>
          </table>
        </div>
      `;
    } else if (state.activeSubtab === "dispute") {
      const draft = d.dispute_draft || {};
      box.innerHTML = `
        <div class="step-item">
          <div class="step-head"><span>${esc(draft.subject || "")}</span><span class="badge badge-info">${esc(draft.recipient || "")}</span></div>
          <pre class="code-block" style="margin-top:8px;">${esc(draft.body || "")}</pre>
        </div>
      `;
    } else if (state.activeSubtab === "summary") {
      const checks = auditor.checks || [];
      const suggestions = auditor.suggestions || [];
      box.innerHTML = `
        <div class="table-wrap">
          <table>
            <thead><tr><th>Audit Check</th><th>Result</th><th>Evidence</th><th>Source</th></tr></thead>
            <tbody>
              ${checks
                .map(
                  (c) => `
                  <tr>
                    <td><strong>${esc(String(c.name).replace(/_/g, " "))}</strong></td>
                    <td>${c.result === "pass" ? '<span class="badge badge-ok">pass</span>' : '<span class="badge badge-bad">fail</span>'}</td>
                    <td>${esc(c.evidence)}</td>
                    <td class="muted">${esc(c.source)}</td>
                  </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
        ${
          suggestions.length
            ? `<div class="step-list">${suggestions
                .map(
                  (s) => `
                  <div class="step-item">
                    <div class="step-head"><span>Recommended Action: ${esc(s.title)}</span><span class="badge badge-info">${esc(s.owner_team)} · ${esc(s.priority)}</span></div>
                    <div class="step-body">${esc(s.rationale)} (Expected recovery: ${fmtMoney(s.expected_recovery)})</div>
                  </div>`
                )
                .join("")}</div>`
            : ""
        }
      `;
    } else if (state.activeSubtab === "pipeline") {
      const stages = [
        ["1. Anomaly Detector", d.stages.anomaly],
        ["2. Investigator", d.stages.investigation],
        ["3. Evidence Synthesizer", d.stages.evidence],
        ["4. Recommendation Agent", JSON.stringify(rec, null, 2)],
        ["5. Grounded Auditor", JSON.stringify(auditor, null, 2)],
      ];
      box.innerHTML = `<div class="step-list">${stages
        .map(
          ([title, body]) => `
          <div class="step-item">
            <div class="step-head"><span>${esc(title)}</span><span class="badge badge-ok">Completed</span></div>
            <div class="step-body">${esc(body)}</div>
          </div>`
        )
        .join("")}</div>`;
    } else if (state.activeSubtab === "sandbox") {
      const rows = sandbox.all_rows || [];
      box.innerHTML = `
        <div class="muted" style="margin-bottom:10px;">
          Backend: <strong>${esc(sandbox.sandbox.backend_used)}</strong> (${esc(sandbox.sandbox.duration_ms)} ms) ·
          Rows checked: <strong>${esc(sandbox.total_rows)}</strong> ·
          Leaking rows: <strong>${esc(sandbox.leaking_count)}</strong> ·
          Total leakage: <strong>${fmtMoney(sandbox.total_leakage)}</strong>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>TXN ID</th><th>Rail</th><th>Amount</th><th>Actual Fee</th><th>Expected Fee</th><th>Leakage</th></tr></thead>
            <tbody>
              ${rows
                .map(
                  (r) => `
                  <tr>
                    <td><strong>${esc(r.txn_id)}</strong></td>
                    <td>${esc(r.payment_rail)}</td>
                    <td>${fmtMoney(r.txn_amount)}</td>
                    <td>${fmtMoney(r.actual_fee)}</td>
                    <td>${fmtMoney(r.expected_fee)}</td>
                    <td>${r.revenue_leakage > 0.01 ? `<span class="badge badge-bad">+${fmtMoney(r.revenue_leakage)}</span>` : '<span class="badge badge-ok">0.00</span>'}</td>
                  </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      `;
    } else if (state.activeSubtab === "grounding") {
      box.innerHTML = `
        <div class="step-list">
          <div class="step-item">
            <div class="step-head"><span>Numeric &amp; ID Grounding Proof</span>${groundingBadge}</div>
            <div class="step-body">Checked ${esc(grounding.claims_total)} extracted numeric/ID claims against authoritative SQL &amp; sandbox outputs. Unsupported numbers: ${esc(JSON.stringify(grounding.unsupported_numbers))}. Unsupported IDs: ${esc(JSON.stringify(grounding.unsupported_ids))}.</div>
          </div>
          <div class="step-item">
            <div class="step-head"><span>Auditor Schema Completeness</span><span class="badge ${d.verification.auditor_schema.valid ? "badge-ok" : "badge-warn"}">${d.verification.auditor_schema.valid ? "Valid" : "Incomplete"}</span></div>
            <div class="step-body">Missing checks: ${esc(JSON.stringify(d.verification.auditor_schema.missing_checks))}</div>
          </div>
        </div>
      `;
    } else {
      box.innerHTML = `<pre class="code-block">${esc(JSON.stringify(d, null, 2))}</pre>`;
    }
  }

  async function runRuleAudit() {
    const btn = document.getElementById("runRuleBtn");
    const box = document.getElementById("ruleResultBox");
    const target = document.getElementById("ruleTargetSelect").value;
    const contractText = document.getElementById("contractText").value.trim();
    if (!contractText) {
      showToast("Please enter contract clauses first.");
      return;
    }

    const payload = { contract_text: contractText };
    if (target === "custom_csv") {
      payload.csv_text = document.getElementById("customCsvInput").value;
    }

    btn.disabled = true;
    box.className = "";
    box.innerHTML = '<div class="muted">Compiling SQL CASE rule and executing in sandbox...</div>';

    try {
      const res = await fetch("/api/audit-rule", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);

      const rule = data.compiled_rule;
      const audit = data.sandbox_audit;
      state.lastCompiledSql = rule.sql_expression;
      document.getElementById("copySqlBtn").classList.remove("hidden");

      const rows = audit.all_rows || [];
      box.innerHTML = `
        <div class="verdict-banner" style="margin-bottom:12px;">
          <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap; justify-content:space-between;">
            <strong>${esc(rule.rule_name)}</strong>
            <span class="badge badge-info">${esc(audit.sandbox.backend_used)} · ${esc(audit.sandbox.duration_ms)} ms</span>
          </div>
          <div class="muted">Scanned <strong>${esc(audit.total_rows)}</strong> transactions · Leaking: <strong>${esc(audit.leaking_count)}</strong> · Total Recoverable Leakage: <strong>${fmtMoney(audit.total_leakage)}</strong></div>
          <pre class="code-block">${esc(rule.sql_expression)}</pre>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>TXN ID</th><th>Rail</th><th>Segment</th><th>Amount</th><th>Actual Fee</th><th>Expected Fee</th><th>Leakage</th></tr></thead>
            <tbody>
              ${rows
                .map(
                  (r) => `
                  <tr>
                    <td><strong>${esc(r.txn_id)}</strong></td>
                    <td>${esc(r.payment_rail)}</td>
                    <td>${esc(r.card_segment)}</td>
                    <td>${fmtMoney(r.txn_amount)}</td>
                    <td>${fmtMoney(r.actual_fee)}</td>
                    <td>${fmtMoney(r.expected_fee)}</td>
                    <td>${r.revenue_leakage > 0.01 ? `<span class="badge badge-bad">+${fmtMoney(r.revenue_leakage)}</span>` : '<span class="badge badge-ok">0.00</span>'}</td>
                  </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      `;
    } catch (err) {
      box.innerHTML = `<div class="step-item"><span class="badge badge-bad">Error</span> ${esc(err.message)}</div>`;
    } finally {
      btn.disabled = false;
    }
  }

  async function runSqlQuery() {
    const out = document.getElementById("sqlResultBox");
    const sql = document.getElementById("sqlInput").value;
    out.innerHTML = '<div class="muted">Running validated query...</div>';
    try {
      const res = await fetch("/api/query", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sql, limit: 50 }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);

      if (!data.rows || data.rows.length === 0) {
        out.innerHTML = '<div class="muted">Query returned 0 rows.</div>';
        return;
      }
      const cols = data.columns;
      out.innerHTML = `
        <div class="muted" style="margin-bottom:6px;">Returned ${esc(data.row_count)} rows</div>
        <div class="table-wrap" style="max-height:280px; overflow:auto;">
          <table>
            <thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
            <tbody>
              ${data.rows.map((r) => `<tr>${cols.map((c) => `<td>${esc(r[c])}</td>`).join("")}</tr>`).join("")}
            </tbody>
          </table>
        </div>
      `;
    } catch (err) {
      out.innerHTML = `<div class="step-item"><span class="badge badge-bad">Blocked / Error</span> ${esc(err.message)}</div>`;
    }
  }

  async function runGroundingCheck() {
    const out = document.getElementById("groundingResultBox");
    const claim_text = document.getElementById("groundClaim").value;
    const context_text = document.getElementById("groundContext").value;
    try {
      const res = await fetch("/api/verify-grounding", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ claim_text, context_text }),
      }).then((r) => r.json());
      const badge = res.score === 1 ? '<span class="badge badge-ok">100% Grounded</span>' : `<span class="badge badge-bad">Flagged (${(res.score * 100).toFixed(0)}%)</span>`;
      out.innerHTML = `
        <div class="step-item">
          <div class="step-head"><span>Verification Result</span>${badge}</div>
          <div class="step-body">
            Supported: ${esc(res.supported_count)} / ${esc(res.claims_total)} claims<br />
            Unsupported numbers: <strong>${esc(JSON.stringify(res.unsupported_numbers))}</strong><br />
            Unsupported IDs: <strong>${esc(JSON.stringify(res.unsupported_ids))}</strong>
          </div>
        </div>
      `;
    } catch (err) {
      out.innerHTML = `<div class="step-item"><span class="badge badge-bad">Error</span> ${esc(err.message)}</div>`;
    }
  }

  async function runMcpTest() {
    const choice = document.getElementById("mcpMethodSelect").value;
    const out = document.getElementById("mcpResponseBox");
    let body;
    if (choice === "tools/list") {
      body = { jsonrpc: "2.0", id: 1, method: "tools/list", params: {} };
    } else if (choice === "resources/list") {
      body = { jsonrpc: "2.0", id: 2, method: "resources/list", params: {} };
    } else if (choice === "resources/read:schema") {
      body = { jsonrpc: "2.0", id: 3, method: "resources/read", params: { uri: "ledger://schema" } };
    } else if (choice === "tools/call:list") {
      body = { jsonrpc: "2.0", id: 4, method: "tools/call", params: { name: "list_settlements", arguments: { status_filter: "fee_variance" } } };
    } else {
      body = { jsonrpc: "2.0", id: 5, method: "tools/call", params: { name: "investigate_settlement", arguments: { settlement_id: "SET0020" } } };
    }
    out.textContent = "Calling POST /mcp ...";
    const res = await fetch("/mcp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then((r) => r.json());
    out.textContent = JSON.stringify(res, null, 2);
  }

  function wireControls() {
    document.querySelectorAll("#statusFilters .chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        document.querySelectorAll("#statusFilters .chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
        state.statusFilter = chip.getAttribute("data-status");
        renderLedgerTable();
      });
    });

    document.getElementById("ledgerSearch").addEventListener("input", (e) => {
      state.searchQuery = e.target.value;
      renderLedgerTable();
    });

    document.getElementById("refreshLedgerBtn").addEventListener("click", loadHealthAndLedger);
    document.getElementById("rerunInvBtn").addEventListener("click", () => investigateById(state.selectedId));

    document.querySelectorAll("#invSubtabs .chip").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll("#invSubtabs .chip").forEach((t) => t.classList.remove("active"));
        tab.classList.add("active");
        state.activeSubtab = tab.getAttribute("data-subtab");
        renderInvestigation();
      });
    });

    document.getElementById("contractText").value = CONTRACT_PRESETS.scheduleA;
    document.getElementById("customCsvInput").value = SAMPLE_CSV_TEXT;
    document.getElementById("ruleTargetSelect").addEventListener("change", (e) => {
      document.getElementById("customCsvWrap").classList.toggle("hidden", e.target.value !== "custom_csv");
    });

    document.getElementById("csvFileInput").addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      const text = await file.text();
      document.getElementById("customCsvInput").value = text;
      document.getElementById("ruleTargetSelect").value = "custom_csv";
      document.getElementById("customCsvWrap").classList.remove("hidden");
      showToast(`Loaded ${file.name}`);
    });

    document.getElementById("runRuleBtn").addEventListener("click", runRuleAudit);
    document.getElementById("copySqlBtn").addEventListener("click", () => {
      navigator.clipboard.writeText(state.lastCompiledSql || "");
      showToast("Compiled SQL copied!");
    });

    document.getElementById("runSqlBtn").addEventListener("click", runSqlQuery);
    document.getElementById("runGroundingBtn").addEventListener("click", runGroundingCheck);
    document.getElementById("runMcpBtn").addEventListener("click", runMcpTest);

    window.investigateById = investigateById;
    window.loadContractPreset = (key) => {
      document.getElementById("contractText").value = CONTRACT_PRESETS[key] || CONTRACT_PRESETS.scheduleA;
      showToast("Loaded contract preset");
    };
    window.setSqlPreset = (key) => {
      document.getElementById("sqlInput").value = SQL_PRESETS[key] || SQL_PRESETS.flagged;
      runSqlQuery();
    };
    window.loadGroundingPreset = (key) => {
      const p = GROUNDING_PRESETS[key] || GROUNDING_PRESETS.valid;
      document.getElementById("groundClaim").value = p.claim;
      document.getElementById("groundContext").value = p.context;
      runGroundingCheck();
    };
    window.copyMcpConfig = () => {
      navigator.clipboard.writeText(document.getElementById("mcpSnippet").textContent);
      showToast("MCP config copied!");
    };

    window.loadGroundingPreset("valid");
  }

  document.addEventListener("DOMContentLoaded", () => {
    setupNavigation();
    wireControls();
    initPwa();
    loadHealthAndLedger();
  });
})();
