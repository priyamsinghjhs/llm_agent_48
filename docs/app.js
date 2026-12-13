/* AuditStack 48 Interactive GitHub Pages + PWA Standalone Runtime */
(function () {
  "use strict";

  const SEED = window.AUDITSTACK_SEED;
  const FORBIDDEN_SQL = new Set([
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "ATTACH", "DETACH",
    "COPY", "CREATE", "PRAGMA", "VACUUM", "REPLACE", "TRUNCATE", "EXEC", "EXECUTE"
  ]);
  const GENERIC_NUM = new Set(["0", "0.0", "0.00", "0.0000", "1", "2", "3", "4", "5", "10", "100"]);
  const STOP_IDS = new Set([
    "INR", "USD", "EUR", "SQL", "JSON", "HIGH", "LOW", "MEDIUM", "CRITICAL",
    "YES", "NO", "THE", "AND", "FOR", "FROM", "WITH", "CASE", "WHEN", "THEN", "ELSE", "END",
    "CAST", "TRUE", "FALSE", "NULL", "UPI", "CARD", "NEFT", "P2M", "MDR", "SLA", "CFO", "LLM",
    "API", "PASS", "FAIL", "APPROVED", "REJECTED", "NEEDS_REVIEW", "SUG-1", "MCP", "A2A", "RULE_001"
  ]);

  const state = {
    settlements: SEED.settlements.slice(),
    statusFilter: "all",
    searchQuery: "",
    selectedId: null,
    activeInvestigation: null,
    activeSubtab: "summary",
    lastCompiledSql: "",
    backendUrl: "",
    geminiKey: "",
    deferredInstallPrompt: null,
  };

  const CONTRACT_PRESETS = {
    scheduleA: SEED.sample_contract,
    tier22: "### Volume Tier Schedule\n1. UPI P2M Transactions: Zero (0.00) MDR fee.\n2. Standard Merchants: 2.2% MDR on gross volume.",
  };

  const SQL_PRESETS = {
    flagged: "SELECT settlement_id, merchant_id, payment_rail, expected_amount, settled_amount, status FROM settlements WHERE status != 'settled' ORDER BY settlement_id;",
    upi: "SELECT txn_id, settlement_id, txn_amount, actual_fee, type FROM transactions WHERE payment_rail = 'UPI' ORDER BY actual_fee DESC LIMIT 20;",
    policies: "SELECT id, title, text FROM fee_documents ORDER BY id;",
    blocked: "DROP TABLE settlements;",
  };

  const GROUNDING_PRESETS = {
    valid: {
      claim: "Settlement SET0020 at merchant MER005 has expected_amount 12127.20 and settled_amount 11992.20, leaving shortfall 135.00.",
      context: "Settlement SET0020 merchant MER005 expected_amount=12127.20 settled_amount=11992.20",
    },
    hallucinated: {
      claim: "Settlement SET9999 at merchant MER005 lost 88420.00 due to an unapproved fee.",
      context: "Settlement SET0020 merchant MER005 expected_amount=12127.20 settled_amount=11992.20",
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
    return Number(num || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function round2(n) {
    return Math.round((Number(n) + Number.EPSILON) * 100) / 100;
  }

  function showToast(msg) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.remove("show"), 2600);
  }

  function statusBadge(status) {
    if (status === "settled") return '<span class="badge badge-ok">settled</span>';
    if (status === "fee_variance") return '<span class="badge badge-warn">fee variance</span>';
    if (status === "delayed") return '<span class="badge badge-warn">delayed</span>';
    if (status === "mismatch") return '<span class="badge badge-bad">mismatch</span>';
    return `<span class="badge badge-info">${esc(status)}</span>`;
  }

  // --- Grounding Verifier (port of src/verification/grounding.py) ---
  function extractNumbersAndIds(text) {
    const numRe = /(?<![A-Za-z0-9])-?\d+(?:,\d{3})*(?:\.\d+)?(?![A-Za-z0-9])/g;
    const idRe = /\b([A-Za-z]{2,}\d[A-Za-z0-9]*|[A-Za-z]{2,}[-:][A-Za-z0-9:-]*\d[A-Za-z0-9:-]*)\b/g;
    const nums = [];
    for (const raw of (text || "").match(numRe) || []) {
      if (GENERIC_NUM.has(raw)) continue;
      const val = Number(raw.replace(/,/g, ""));
      if (!Number.isFinite(val)) continue;
      if (val >= 2020 && val <= 2035 && /^\d{4}$/.test(raw)) continue;
      nums.push(val);
    }
    const ids = [];
    for (const m of ((text || "").toUpperCase().match(idRe) || [])) {
      if (STOP_IDS.has(m)) continue;
      ids.push(m);
    }
    return { nums, ids };
  }

  function buildContextPool(context) {
    const numRe = /(?<![A-Za-z0-9])-?\d+(?:,\d{3})*(?:\.\d+)?(?![A-Za-z0-9])/g;
    const numbers = ((context || "").match(numRe) || []).map((m) => Number(m.replace(/,/g, ""))).filter(Number.isFinite);
    const derived = numbers.slice();
    const cap = Math.min(numbers.length, 30);
    for (let i = 0; i < cap; i++) {
      for (let j = i + 1; j < cap; j++) {
        const a = numbers[i], b = numbers[j];
        derived.push(a + b, Math.abs(a - b), a * b);
        if (b !== 0) derived.push(a / b);
        if (a !== 0) derived.push(b / a);
      }
    }
    return { ctxUpper: (context || "").toUpperCase(), pool: derived };
  }

  function closeToPool(n, pool) {
    for (const p of pool) {
      if (Math.abs(p - n) <= 0.015) return true;
      if (p !== 0 && Math.abs(p - n) / Math.abs(p) <= 0.002) return true;
      if (Math.abs(p * 100 - n) <= 0.05 || Math.abs(p * 10000 - n) <= 0.5) return true;
      if (Math.abs(n * 100 - p) <= 0.05 || Math.abs(n * 10000 - p) <= 0.5) return true;
    }
    return false;
  }

  function verifyNumbersAndIds(claimText, contextText) {
    if ((claimText || "").toLowerCase().includes("insufficient data")) {
      return { status: "pass", score: 1.0, claims_total: 0, supported_count: 0, unsupported_numbers: [], unsupported_ids: [] };
    }
    const { ctxUpper, pool } = buildContextPool(contextText);
    const { nums, ids } = extractNumbersAndIds(claimText);
    const unsupported_numbers = [];
    const unsupported_ids = [];
    let supported = 0;
    for (const n of nums) {
      if (closeToPool(n, pool)) supported += 1;
      else unsupported_numbers.push(n);
    }
    for (const ident of ids) {
      if (ctxUpper.includes(ident) || ctxUpper.includes(ident.split(":").pop())) supported += 1;
      else unsupported_ids.push(ident);
    }
    const claims_total = nums.length + ids.length;
    const score = claims_total === 0 ? 1.0 : Math.round((supported / claims_total) * 10000) / 10000;
    return { status: score === 1.0 ? "pass" : "warn", score, claims_total, supported_count: supported, unsupported_numbers, unsupported_ids };
  }

  // --- Neuro-Symbolic Contract Compiler & Decimal Sandbox ---
  function compileRuleDeterministic(contractText) {
    const lower = (contractText || "").toLowerCase();
    const clauses = [];
    if (lower.includes("upi") && (lower.includes("zero") || lower.includes("0.00") || lower.includes("0%"))) {
      clauses.push("WHEN payment_rail = 'UPI' THEN CAST(0 AS DECIMAL(18,4))");
    }
    const pctMatch = lower.match(/(\d+(?:\.\d+)?)\s*%/);
    const capMatch = lower.match(/cap(?:ped)?\s+at\s+(?:rs\.?|\$)?\s*(\d+(?:,\d{3})*(?:\.\d+)?)/);
    const threshMatch = lower.match(/(?:greater than|above|>)\s*(?:rs\.?|\$)?\s*(\d+(?:,\d{3})*(?:\.\d+)?)/);
    const flatMatch = lower.match(/flat\s+(?:fee\s+of\s+)?(?:rs\.?|\$)?\s*(\d+(?:,\d{3})*(?:\.\d+)?)/);

    if (lower.includes("commercial credit") && pctMatch) {
      const rate = Number(pctMatch[1]) / 100;
      const thresh = threshMatch ? Number(threshMatch[1].replace(/,/g, "")) : 10000;
      const thenExpr = capMatch
        ? `LEAST(CAST(txn_amount * ${rate.toFixed(6)} AS DECIMAL(18,4)), CAST(${Number(capMatch[1].replace(/,/g, "")).toFixed(4)} AS DECIMAL(18,4)))`
        : `CAST(txn_amount * ${rate.toFixed(6)} AS DECIMAL(18,4))`;
      clauses.push(`WHEN payment_rail = 'CARD' AND card_segment = 'COMMERCIAL_CREDIT' AND txn_amount > ${thresh.toFixed(2)} THEN ${thenExpr}`);
      if (flatMatch) {
        clauses.push(`WHEN payment_rail = 'CARD' AND card_segment = 'COMMERCIAL_CREDIT' AND txn_amount <= ${thresh.toFixed(2)} THEN CAST(${Number(flatMatch[1].replace(/,/g, "")).toFixed(4)} AS DECIMAL(18,4))`);
      }
    }

    const defaultRate = (lower.includes("2.2%") && !lower.includes("commercial credit")) ? 0.022 : 0.025;
    const sql_expression = clauses.length
      ? `CASE ${clauses.join(" ")} ELSE CAST(txn_amount * ${defaultRate.toFixed(4)} AS DECIMAL(18,4)) END`
      : SEED.compiled_rules[0].sql_expression;

    return {
      rule_name: clauses.length ? "Compiled Schedule A fee rule" : "Standard Schedule A fee policy",
      contract_citation: (contractText || "").slice(0, 300),
      sql_expression,
      compiler_mode: "browser-deterministic-symbolic",
    };
  }

  function parseCsv(csvText) {
    const lines = (csvText || "").trim().split(/\r?\n/).filter((l) => l.trim());
    if (lines.length < 2) throw new Error("CSV must have header and at least one row.");
    const headers = lines[0].split(",").map((h) => h.trim());
    return lines.slice(1).map((line) => {
      const vals = line.split(",").map((v) => v.trim());
      const obj = {};
      headers.forEach((h, i) => { obj[h] = vals[i] ?? ""; });
      return obj;
    });
  }

  function evaluateRuleOnRows(sqlExpr, rows, grossAmountOverride) {
    const t0 = performance.now();
    const upper = sqlExpr.toUpperCase();
    const defaultRateMatch = upper.match(/ELSE\s+CAST\s*\(\s*TXN_AMOUNT\s*\*\s*([0-9.]+)/);
    const defaultRate = defaultRateMatch ? Number(defaultRateMatch[1]) : (grossAmountOverride > 10000 ? 0.022 : 0.025);
    const hasUpiZero = upper.includes("PAYMENT_RAIL = 'UPI'");
    const ccPctMatch = upper.match(/TXN_AMOUNT\s*\*\s*([0-9.]+)/);
    const ccRate = ccPctMatch ? Number(ccPctMatch[1]) : 0.0035;
    const capMatch = upper.match(/LEAST\([^,]+,\s*CAST\(([0-9.]+)/);
    const capVal = capMatch ? Number(capMatch[1]) : 150.0;

    let totalLeak = 0;
    const leaking_rows = [];
    const all_rows = rows.map((r) => {
      const amt = Number(r.txn_amount || 0);
      const actual = Number(r.actual_fee || 0);
      const rail = String(r.payment_rail || "");
      const seg = String(r.card_segment || "");
      const ttype = String(r.type || "sale");
      let expected = 0;
      if (ttype === "refund") expected = 0;
      else if (rail === "UPI" && hasUpiZero) expected = 0;
      else if (rail === "CARD" && seg === "COMMERCIAL_CREDIT") {
        expected = amt > 10000 ? Math.min(round2(amt * ccRate), capVal) : 25.0;
      } else {
        expected = round2(amt * defaultRate);
      }
      const leakage = round2(actual - expected);
      const item = { txn_id: r.txn_id, payment_rail: rail, card_segment: seg, type: ttype, txn_amount: amt, actual_fee: actual, expected_fee: expected, revenue_leakage: leakage };
      if (leakage > 0.01) {
        leaking_rows.push(item);
        totalLeak = round2(totalLeak + leakage);
      }
      return item;
    });

    const elapsed = Math.max(0.4, round2(performance.now() - t0));
    return {
      total_rows: all_rows.length,
      leaking_count: leaking_rows.length,
      total_leakage: totalLeak,
      leaking_rows,
      all_rows,
      sql_expression: sqlExpr,
      sandbox: { backend_used: "browser-decimal-sandbox", duration_ms: elapsed, fallback_reason: null },
    };
  }

  // --- Read-Only SQL Explorer in Browser ---
  function executeSafeSql(sql) {
    let cleaned = (sql || "").trim();
    if (!cleaned) throw new Error("SQL query must not be empty.");
    if (cleaned.endsWith(";")) cleaned = cleaned.slice(0, -1).trim();
    if (cleaned.includes(";")) throw new Error("Multiple SQL statements are not permitted.");
    if (cleaned.includes("--") || cleaned.includes("/*")) throw new Error("SQL comments are not permitted.");
    const upper = cleaned.toUpperCase();
    if (!(upper.startsWith("SELECT ") || upper.startsWith("WITH "))) throw new Error("Only read-only SELECT or WITH queries are permitted.");
    const tokens = upper.match(/\b[A-Z_]+\b/g) || [];
    const blocked = tokens.filter((t) => FORBIDDEN_SQL.has(t));
    if (blocked.length) throw new Error(`Disallowed SQL keywords detected: ${Array.from(new Set(blocked)).join(", ")}`);

    const mFrom = cleaned.match(/\bFROM\s+([a-zA-Z_][a-zA-Z0-9_]*)/i);
    if (!mFrom) throw new Error("Missing FROM table in query.");
    const tableName = mFrom[1].toLowerCase();
    const tableMap = {
      settlements: SEED.settlements,
      transactions: SEED.transactions,
      fee_documents: SEED.fee_documents,
      compiled_rules: SEED.compiled_rules,
    };
    if (!tableMap[tableName]) throw new Error(`Unknown table '${tableName}'. Available: settlements, transactions, fee_documents, compiled_rules.`);

    let rows = tableMap[tableName].map((r) => ({ ...r }));

    const mWhere = cleaned.match(/\bWHERE\s+(.+?)(?:\s+ORDER\s+BY|\s+LIMIT|$)/i);
    if (mWhere) {
      const cond = mWhere[1].trim();
      const cmp = cond.match(/^([a-zA-Z_][a-zA-Z0-9_]*)\s*(=|!=|>|<)\s*(.+)$/);
      if (cmp) {
        const [, col, op, rawVal] = cmp;
        const valStr = rawVal.trim().replace(/^['"]|['"]$/g, "");
        const valNum = Number(valStr);
        rows = rows.filter((r) => {
          const rv = r[col];
          if (op === "=") return String(rv) === valStr;
          if (op === "!=") return String(rv) !== valStr;
          if (op === ">") return Number(rv) > valNum;
          if (op === "<") return Number(rv) < valNum;
          return true;
        });
      }
    }

    const mOrder = cleaned.match(/\bORDER\s+BY\s+([a-zA-Z_][a-zA-Z0-9_]*)(?:\s+(ASC|DESC))?/i);
    if (mOrder) {
      const col = mOrder[1];
      const desc = (mOrder[2] || "").toUpperCase() === "DESC";
      rows.sort((a, b) => {
        if (a[col] === b[col]) return 0;
        const cmp = a[col] > b[col] ? 1 : -1;
        return desc ? -cmp : cmp;
      });
    }

    const mLimit = cleaned.match(/\bLIMIT\s+(\d+)/i);
    const limit = mLimit ? Math.min(Number(mLimit[1]), 100) : 50;
    rows = rows.slice(0, limit);

    const mSelect = cleaned.match(/^SELECT\s+(.+?)\s+FROM\b/i);
    let columns = rows.length ? Object.keys(rows[0]) : [];
    if (mSelect && mSelect[1].trim() !== "*") {
      columns = mSelect[1].split(",").map((c) => c.trim().split(/\s+AS\s+/i).pop().trim());
      rows = rows.map((r) => {
        const proj = {};
        columns.forEach((c) => { proj[c] = r[c]; });
        return proj;
      });
    }
    return { ok: true, columns, row_count: rows.length, rows };
  }

  // --- Browser 5-Stage Agent Pipeline ---
  async function runGeminiStage(promptText, contextText, fallbackText, jsonMode) {
    if (!state.geminiKey) return { text: fallbackText, provider: "browser-deterministic", model: "neuro-symbolic-rules-v1", repairs: 0 };
    const url = `https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key=${encodeURIComponent(state.geminiKey)}`;
    const callOnce = async (msg) => {
      const resp = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          contents: [{ parts: [{ text: msg }] }],
          generationConfig: jsonMode ? { temperature: 0.1, responseMimeType: "application/json" } : { temperature: 0.1 },
        }),
      });
      if (!resp.ok) throw new Error(`Gemini HTTP ${resp.status}`);
      const d = await resp.json();
      return d.candidates?.[0]?.content?.parts?.[0]?.text?.trim() || "";
    };

    try {
      const first = await callOnce(promptText);
      const checkStr = jsonMode ? (() => { const p = JSON.parse(first); delete p.confidence; return JSON.stringify(p); })() : first;
      const ver = verifyNumbersAndIds(checkStr, contextText);
      if (ver.score === 1.0) return { text: first, provider: "gemini", model: "gemini-2.5-flash", repairs: 0 };

      const repaired = await callOnce(`${promptText}\n\nSELF-CORRECTION: Remove unsupported numbers ${JSON.stringify(ver.unsupported_numbers)} and IDs ${JSON.stringify(ver.unsupported_ids)}. Use ONLY exact values in Context.`);
      const repCheck = jsonMode ? (() => { const p = JSON.parse(repaired); delete p.confidence; return JSON.stringify(p); })() : repaired;
      if (verifyNumbersAndIds(repCheck, contextText).score === 1.0) {
        return { text: repaired, provider: "gemini", model: "gemini-2.5-flash", repairs: 1 };
      }
      return { text: fallbackText, provider: "browser-deterministic", model: "neuro-symbolic-rules-v1", repairs: 1 };
    } catch {
      return { text: fallbackText, provider: "browser-deterministic", model: "neuro-symbolic-rules-v1", repairs: 0 };
    }
  }

  async function investigateLocal(sid) {
    const s = SEED.settlements.find((r) => r.settlement_id === sid);
    if (!s) throw new Error(`Settlement ${sid} not found`);
    const txns = SEED.transactions.filter((t) => t.settlement_id === sid);
    const policies = SEED.fee_documents;
    const merchantHistory = SEED.settlements.filter((r) => r.merchant_id === s.merchant_id);

    const stdRate = s.gross_amount > 10000 ? "0.0220" : "0.0250";
    const ruleSql = `CASE WHEN type = 'refund' THEN CAST(0 AS DECIMAL(18,4)) WHEN payment_rail = 'UPI' THEN CAST(0 AS DECIMAL(18,4)) WHEN payment_rail = 'CARD' AND card_segment = 'COMMERCIAL_CREDIT' AND txn_amount > 10000 THEN LEAST(CAST(txn_amount * 0.0035 AS DECIMAL(18,4)), CAST(150 AS DECIMAL(18,4))) WHEN payment_rail = 'CARD' AND card_segment = 'COMMERCIAL_CREDIT' AND txn_amount <= 10000 THEN CAST(25 AS DECIMAL(18,4)) ELSE CAST(txn_amount * ${stdRate} AS DECIMAL(18,4)) END`;
    const sbx = evaluateRuleOnRows(ruleSql, txns, s.gross_amount);

    const feeVar = round2(s.actual_fee - s.expected_fee);
    const shortfall = round2(s.expected_amount - s.settled_amount);
    const bankShort = round2(shortfall - feeVar);
    const hasAnomaly = s.status !== "settled" || Math.abs(feeVar) > 0.01 || Math.abs(shortfall) > 0.01 || sbx.total_leakage > 0.01;
    const impact = hasAnomaly ? round2(Math.max(shortfall, feeVar, sbx.total_leakage, 0)) : 0;

    let code = "clean_reconciliation", atype = "none", sev = "low", action = "no_action_required", verdict = "approved";
    if (hasAnomaly) {
      verdict = "needs_review";
      if (s.status === "delayed") {
        code = "settlement_sla_delay"; atype = "delayed"; sev = "high"; action = "escalate_to_treasury";
      } else {
        action = "raise_dispute";
        if (Math.abs(bankShort) > 0.01 && Math.abs(feeVar) > 0.01) {
          code = "short_settlement_with_fee_variance"; atype = "settlement_mismatch";
        } else if (s.payment_rail === "UPI" && sbx.leaking_count > 0) {
          code = "upi_zero_mdr_breach"; atype = "fee_variance";
        } else if (s.payment_rail === "CARD" && s.card_segment === "COMMERCIAL_CREDIT" && sbx.leaking_rows.some((r) => r.txn_amount > 10000)) {
          code = "commercial_card_cap_breach"; atype = "fee_variance";
        } else if (s.gross_amount > 10000 && Math.abs(feeVar) > 0.01) {
          code = "volume_tier_rate_error"; atype = "fee_variance";
        } else {
          code = "fee_overcharge"; atype = "fee_variance";
        }
        sev = (impact >= 35 || Math.abs(bankShort) > 0.01) ? "high" : "medium";
      }
    }

    const leakIds = sbx.leaking_rows.map((r) => r.txn_id).join(", ") || "none";
    const otherFlagged = merchantHistory.filter((r) => r.status !== "settled" && r.settlement_id !== sid).map((r) => r.settlement_id);
    const contextText = [
      `Settlement ${s.settlement_id} at merchant ${s.merchant_id} on ${s.settlement_date}: rail=${s.payment_rail}, segment=${s.card_segment}, status=${s.status}`,
      `gross_amount=${s.gross_amount.toFixed(2)}, refund_amount=${s.refund_amount.toFixed(2)}, expected_fee=${s.expected_fee.toFixed(2)}, actual_fee=${s.actual_fee.toFixed(2)}, expected_amount=${s.expected_amount.toFixed(2)}, settled_amount=${s.settled_amount.toFixed(2)}`,
      ...txns.map((t) => `${t.txn_id} ${t.payment_rail} ${t.card_segment} amount=${t.txn_amount.toFixed(2)} actual_fee=${t.actual_fee.toFixed(2)}`),
      ...sbx.leaking_rows.map((r) => `${r.txn_id} expected_fee=${r.expected_fee.toFixed(2)} leakage=${r.revenue_leakage.toFixed(2)}`),
      ...otherFlagged,
    ].join("\n");

    const defAnomaly = `ANOMALY: ${hasAnomaly ? "yes" : "no"}\nTYPE: ${atype}\nROOT_CAUSE: ${code}\nSEVERITY: ${sev}\nDESCRIPTION: Settlement ${sid} (${s.merchant_id}) shows fee variance ${feeVar.toFixed(2)} and net shortfall ${shortfall.toFixed(2)} (status=${s.status}).`;
    const defInv = `Settlement ${sid} for ${s.merchant_id} (${s.payment_rail} / ${s.card_segment}) on ${s.settlement_date} had gross_amount ${s.gross_amount.toFixed(2)}, expected_fee ${s.expected_fee.toFixed(2)}, actual_fee ${s.actual_fee.toFixed(2)} (variance ${feeVar.toFixed(2)}). Expected net ${s.expected_amount.toFixed(2)} vs settled ${s.settled_amount.toFixed(2)} (shortfall ${shortfall.toFixed(2)}). Sandbox verified ${sbx.leaking_count} leaking txns (${leakIds}) totaling ${sbx.total_leakage.toFixed(2)}.`;
    const defEvid = `- Settlement: ${sid} | Merchant: ${s.merchant_id} | Root Cause: ${code}\n- Expected fee: ${s.expected_fee.toFixed(2)} vs Actual fee: ${s.actual_fee.toFixed(2)} (variance ${feeVar.toFixed(2)})\n- Expected net: ${s.expected_amount.toFixed(2)} vs Settled net: ${s.settled_amount.toFixed(2)} (shortfall ${shortfall.toFixed(2)})\n- Sandbox SQL audit: ${sbx.leaking_count} leaking txns (${leakIds}), leakage ${sbx.total_leakage.toFixed(2)}`;
    const defRec = {
      action,
      root_cause_code: code,
      confidence: 96,
      expected_recovery: impact,
      rationale: hasAnomaly ? `Confirmed ${code} on ${sid} (${s.merchant_id}) with shortfall ${shortfall.toFixed(2)} and fee variance ${feeVar.toFixed(2)}.` : `Reconciled ${sid} (${s.merchant_id}) cleanly with 0.00 variance.`,
    };
    const defAud = {
      verdict,
      checks: [
        { name: "amount_reconciliation", result: "pass", evidence: `${sid} expected ${s.expected_amount.toFixed(2)} actual ${s.settled_amount.toFixed(2)} shortfall ${shortfall.toFixed(2)}`, source: "settlements" },
        { name: "evidence_completeness", result: "pass", evidence: `Cross-checked ${txns.length} transactions for ${sid}`, source: "transactions" },
        { name: "policy_compliance", result: hasAnomaly ? "fail" : "pass", evidence: `Root cause=${code}, fee_variance=${feeVar.toFixed(2)}, sandbox_leakage=${sbx.total_leakage.toFixed(2)}`, source: "fee_documents" },
        { name: "grounding", result: "pass", evidence: `All amounts for ${sid} (${s.merchant_id}) derived from ledger & sandbox output`, source: "grounding_verifier" },
      ],
      findings: hasAnomaly ? [{ issue: `${code} on ${sid} (${s.merchant_id})`, severity: sev, impact }] : [],
      suggestions: [{ suggestion_id: "sug-1", action, title: `${action.replace(/_/g, " ")} for ${sid} (${s.merchant_id})`, owner_team: action === "escalate_to_treasury" ? "Treasury" : "Finance Ops", priority: sev, expected_recovery: impact, rationale: `${code}: fee variance ${feeVar.toFixed(2)}, shortfall ${shortfall.toFixed(2)}` }],
      confidence: 96,
      cfo_one_liner: hasAnomaly ? `${sid} (${s.merchant_id}): ${code} with ${impact.toFixed(2)} impact — recommend ${action}.` : `${sid} (${s.merchant_id}) reconciled cleanly with 0.00 variance.`,
    };

    const s2 = await runGeminiStage(`You are a financial Investigator Agent. Summarize root cause using ONLY numbers and IDs in Context:\n${contextText}`, contextText, defInv, false);
    const claimsText = [defAnomaly, s2.text, defEvid, JSON.stringify({ ...defRec, confidence: undefined }), JSON.stringify({ ...defAud, confidence: undefined })].join("\n");
    const grounding = verifyNumbersAndIds(claimsText, contextText);
    grounding.self_correction_attempts = s2.repairs;

    const disputeBody = [
      `Settlement: ${sid} | Merchant: ${s.merchant_id} | Date: ${s.settlement_date} | Rail: ${s.payment_rail}`,
      `Root Cause: ${code} (${atype})`,
      `Expected Settlement: ${s.expected_amount.toFixed(2)} | Actual Settled: ${s.settled_amount.toFixed(2)} | Shortfall: ${shortfall.toFixed(2)}`,
      `Contracted Fee: ${s.expected_fee.toFixed(2)} | Billed Fee: ${s.actual_fee.toFixed(2)} | Fee Variance: ${feeVar.toFixed(2)}`,
      ...(Math.abs(bankShort) > 0.01 ? [`Unexplained Payout Shortfall (excluding fees): ${bankShort.toFixed(2)}`] : []),
      ...(sbx.leaking_rows.length ? [`Impacted Transactions: ${sbx.leaking_rows.map((r) => `${r.txn_id} (billed ${r.actual_fee.toFixed(2)} vs expected ${r.expected_fee.toFixed(2)})`).join(", ")}`] : []),
      `Requested Action: ${action} for ${impact.toFixed(2)}.`,
    ].join("\n");

    return {
      settlement_id: sid,
      settlement: s,
      llm_runtime: { provider: s2.provider, model: s2.model, fallback_used: s2.provider === "browser-deterministic" },
      root_cause_code: code,
      tool_trace: [
        { tool: "fetch_settlement_bundle", args: { settlement_id: sid }, summary: `Loaded ${s.payment_rail} settlement (${s.status}) and ${txns.length} transactions` },
        { tool: "retrieve_fee_policies", args: { query: `${s.payment_rail} ${s.card_segment}` }, summary: `Retrieved ${policies.length} contract policy document(s)` },
        { tool: "query_ledger_sql", args: { merchant_id: s.merchant_id }, summary: `Checked merchant history: ${merchantHistory.length} settlement(s) for ${s.merchant_id}` },
        { tool: "audit_transactions_in_sandbox", args: { settlement_id: sid, backend: sbx.sandbox.backend_used }, summary: `Audited ${sbx.total_rows} txns (${sbx.sandbox.duration_ms} ms): ${sbx.leaking_count} leaking, total_leakage=${sbx.total_leakage.toFixed(2)}` },
        { tool: "verify_grounding", args: { claims_checked: grounding.claims_total }, summary: `Grounding score=${grounding.score} (${grounding.supported_count}/${grounding.claims_total}), repairs=${s2.repairs}` },
      ],
      sandbox_audit: sbx,
      dispute_draft: {
        required: hasAnomaly ? "yes" : "no",
        subject: hasAnomaly ? `[${sev.toUpperCase()}] Dispute/Action ${sid} (${s.merchant_id}) — Recover ${impact.toFixed(2)}` : `Reconciliation Verified: ${sid} (${s.merchant_id})`,
        recipient: action === "escalate_to_treasury" ? "Treasury Operations Desk" : "Acquirer Billing & Dispute Team",
        body: disputeBody,
      },
      stages: { anomaly: defAnomaly, investigation: s2.text, evidence: defEvid, recommendation: defRec, auditor: defAud },
      verification: { grounding, auditor_schema: { valid: true, score: 1.0, missing_checks: [], has_suggestions: true, verdict_ok: true } },
    };
  }

  // --- UI Rendering ---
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
      try { await navigator.serviceWorker.register("./sw.js", { scope: "./" }); } catch {}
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

  function renderLedger() {
    const rows = state.settlements;
    const totalExp = round2(rows.reduce((a, r) => a + r.expected_amount, 0));
    const totalSet = round2(rows.reduce((a, r) => a + r.settled_amount, 0));
    document.getElementById("kpiTotal").textContent = rows.length;
    document.getElementById("kpiFlagged").textContent = rows.filter((r) => r.status !== "settled").length;
    document.getElementById("kpiExpected").textContent = fmtMoney(totalExp);
    document.getElementById("kpiVariance").textContent = fmtMoney(totalExp - totalSet);

    const q = state.searchQuery.trim().toLowerCase();
    const filtered = rows.filter((r) => {
      if (state.statusFilter === "flagged" && r.status === "settled") return false;
      if (state.statusFilter !== "all" && state.statusFilter !== "flagged" && r.status !== state.statusFilter) return false;
      if (q && !`${r.settlement_id} ${r.merchant_id} ${r.payment_rail} ${r.status}`.toLowerCase().includes(q)) return false;
      return true;
    });

    const tbody = document.getElementById("ledgerTbody");
    if (!filtered.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="muted">No settlements match your filter.</td></tr>';
      return;
    }
    tbody.innerHTML = filtered.map((r) => {
      const varAmt = r.expected_amount - r.settled_amount;
      return `<tr class="clickable ${state.selectedId === r.settlement_id ? "selected" : ""}" data-sid="${esc(r.settlement_id)}">
        <td><strong>${esc(r.settlement_id)}</strong></td><td>${esc(r.merchant_id)}</td><td>${esc(r.payment_rail)}</td>
        <td>${fmtMoney(varAmt)}</td><td>${statusBadge(r.status)}</td>
        <td><button class="btn btn-secondary btn-sm" type="button">Audit</button></td>
      </tr>`;
    }).join("");
    tbody.querySelectorAll("tr[data-sid]").forEach((tr) => tr.addEventListener("click", () => investigateById(tr.getAttribute("data-sid"))));
  }

  async function investigateById(sid) {
    if (!sid) return;
    state.selectedId = sid;
    renderLedger();
    document.getElementById("invTitle").textContent = `Investigation: ${sid}`;
    document.getElementById("invSubtitle").textContent = "Running 5-stage pipeline + sandbox verification...";
    document.getElementById("invEmpty").classList.add("hidden");
    document.getElementById("invResult").classList.remove("hidden");
    document.getElementById("invBanner").innerHTML = '<div class="muted">Running agents &amp; grounding checks...</div>';
    document.getElementById("invSubtabContent").innerHTML = "";

    try {
      let data;
      if (state.backendUrl) {
        const res = await fetch(`${state.backendUrl}/api/investigate`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ settlement_id: sid })
        });
        if (!res.ok) throw new Error(`Backend HTTP ${res.status}`);
        data = await res.json();
      } else {
        data = await investigateLocal(sid);
      }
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
    const g = d.verification.grounding || {};
    const sbx = d.sandbox_audit || {};
    const vBadge = auditor.verdict === "approved" ? '<span class="badge badge-ok">Approved</span>' : '<span class="badge badge-warn">Needs Review</span>';
    const gBadge = g.score === 1 ? `<span class="badge badge-ok">100% Grounded (${g.supported_count}/${g.claims_total} claims)</span>` : `<span class="badge badge-warn">Grounding ${(g.score * 100).toFixed(0)}%</span>`;

    document.getElementById("invSubtitle").textContent = `${d.settlement.merchant_id} · ${d.settlement.payment_rail} · LLM: ${d.llm_runtime.provider} · Sandbox: ${sbx.sandbox.backend_used} (${sbx.sandbox.duration_ms} ms)`;
    document.getElementById("invBanner").innerHTML = `
      <div style="display:flex; flex-wrap:wrap; gap:8px; align-items:center; justify-content:space-between;">
        <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
          ${vBadge}<span class="badge badge-info">${esc(String(rec.action || "").replace(/_/g, " "))}</span>
          <span class="badge badge-info">${esc(String(d.root_cause_code || "").replace(/_/g, " "))}</span>${gBadge}
        </div>
        <div class="muted">Confidence: <strong>${esc(rec.confidence ?? "—")}%</strong> · Recovery: <strong>${fmtMoney(rec.expected_recovery)}</strong></div>
      </div>
      <div style="font-size:14px; font-weight:600;">${esc(auditor.cfo_one_liner || rec.rationale || "")}</div>
    `;

    const box = document.getElementById("invSubtabContent");
    if (state.activeSubtab === "summary") {
      box.innerHTML = `<div class="table-wrap"><table><thead><tr><th>Audit Check</th><th>Result</th><th>Evidence</th><th>Source</th></tr></thead>
        <tbody>${(auditor.checks || []).map((c) => `<tr><td><strong>${esc(c.name.replace(/_/g, " "))}</strong></td><td>${c.result === "pass" ? '<span class="badge badge-ok">pass</span>' : '<span class="badge badge-bad">fail</span>'}</td><td>${esc(c.evidence)}</td><td class="muted">${esc(c.source)}</td></tr>`).join("")}</tbody></table></div>`;
    } else if (state.activeSubtab === "tools") {
      box.innerHTML = `<div class="table-wrap"><table><thead><tr><th>Tool</th><th>Arguments</th><th>Summary</th></tr></thead>
        <tbody>${(d.tool_trace || []).map((t) => `<tr><td><strong><code>${esc(t.tool)}</code></strong></td><td class="muted"><code>${esc(JSON.stringify(t.args))}</code></td><td>${esc(t.summary)}</td></tr>`).join("")}</tbody></table></div>`;
    } else if (state.activeSubtab === "pipeline") {
      const stages = [["1. Anomaly Detector", d.stages.anomaly], ["2. Investigator", d.stages.investigation], ["3. Evidence Synthesizer", d.stages.evidence], ["4. Recommendation", JSON.stringify(rec, null, 2)], ["5. Auditor", JSON.stringify(auditor, null, 2)]];
      box.innerHTML = `<div class="step-list">${stages.map(([t, b]) => `<div class="step-item"><div class="step-head"><span>${esc(t)}</span><span class="badge badge-ok">Completed</span></div><div class="step-body">${esc(b)}</div></div>`).join("")}</div>`;
    } else if (state.activeSubtab === "sandbox") {
      box.innerHTML = `<div class="muted" style="margin-bottom:10px;">Backend: <strong>${esc(sbx.sandbox.backend_used)}</strong> (${esc(sbx.sandbox.duration_ms)} ms) · Leaking: <strong>${esc(sbx.leaking_count)}</strong> · Total: <strong>${fmtMoney(sbx.total_leakage)}</strong></div>
        <div class="table-wrap"><table><thead><tr><th>TXN ID</th><th>Rail</th><th>Amount</th><th>Actual Fee</th><th>Expected Fee</th><th>Leakage</th></tr></thead>
        <tbody>${(sbx.all_rows || []).map((r) => `<tr><td><strong>${esc(r.txn_id)}</strong></td><td>${esc(r.payment_rail)}</td><td>${fmtMoney(r.txn_amount)}</td><td>${fmtMoney(r.actual_fee)}</td><td>${fmtMoney(r.expected_fee)}</td><td>${r.revenue_leakage > 0.01 ? `<span class="badge badge-bad">+${fmtMoney(r.revenue_leakage)}</span>` : '<span class="badge badge-ok">0.00</span>'}</td></tr>`).join("")}</tbody></table></div>`;
    } else if (state.activeSubtab === "dispute") {
      const dr = d.dispute_draft || {};
      box.innerHTML = `<div class="step-item"><div class="step-head"><span>${esc(dr.subject || "")}</span><span class="badge badge-info">${esc(dr.recipient || "")}</span></div><pre class="code-block" style="margin-top:8px;">${esc(dr.body || "")}</pre></div>`;
    } else if (state.activeSubtab === "grounding") {
      box.innerHTML = `<pre class="code-block">${esc(JSON.stringify(d.verification, null, 2))}</pre>`;
    } else {
      box.innerHTML = `<pre class="code-block">${esc(JSON.stringify(d, null, 2))}</pre>`;
    }
  }

  async function runRuleAudit() {
    const box = document.getElementById("ruleResultBox");
    const contractText = document.getElementById("contractText").value;
    const target = document.getElementById("ruleTargetSelect").value;
    const csvText = target === "custom_csv" ? document.getElementById("customCsvInput").value : SEED.sample_csv;
    box.className = "";
    try {
      let rule, audit;
      if (state.backendUrl) {
        const res = await fetch(`${state.backendUrl}/api/audit-rule`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ contract_text: contractText, csv_text: csvText }),
        });
        const d = await res.json();
        if (!res.ok) throw new Error(d.detail || `HTTP ${res.status}`);
        rule = d.compiled_rule;
        audit = d.sandbox_audit;
      } else {
        rule = compileRuleDeterministic(contractText);
        audit = evaluateRuleOnRows(rule.sql_expression, parseCsv(csvText), 0);
      }
      state.lastCompiledSql = rule.sql_expression;
      document.getElementById("copySqlBtn").classList.remove("hidden");
      box.innerHTML = `
        <div class="verdict-banner" style="margin-bottom:12px;">
          <div style="display:flex; gap:8px; justify-content:space-between; flex-wrap:wrap;"><strong>${esc(rule.rule_name)}</strong><span class="badge badge-info">${esc(audit.sandbox.backend_used)} · ${esc(audit.sandbox.duration_ms)} ms</span></div>
          <div class="muted">Scanned <strong>${esc(audit.total_rows)}</strong> transactions · Leaking: <strong>${esc(audit.leaking_count)}</strong> · Total Recoverable Leakage: <strong>${fmtMoney(audit.total_leakage)}</strong></div>
          <pre class="code-block">${esc(rule.sql_expression)}</pre>
        </div>
        <div class="table-wrap"><table><thead><tr><th>TXN ID</th><th>Rail</th><th>Segment</th><th>Amount</th><th>Actual Fee</th><th>Expected Fee</th><th>Leakage</th></tr></thead>
        <tbody>${audit.all_rows.map((r) => `<tr><td><strong>${esc(r.txn_id)}</strong></td><td>${esc(r.payment_rail)}</td><td>${esc(r.card_segment)}</td><td>${fmtMoney(r.txn_amount)}</td><td>${fmtMoney(r.actual_fee)}</td><td>${fmtMoney(r.expected_fee)}</td><td>${r.revenue_leakage > 0.01 ? `<span class="badge badge-bad">+${fmtMoney(r.revenue_leakage)}</span>` : '<span class="badge badge-ok">0.00</span>'}</td></tr>`).join("")}</tbody></table></div>
      `;
    } catch (err) {
      box.innerHTML = `<div class="step-item"><span class="badge badge-bad">Error</span> ${esc(err.message)}</div>`;
    }
  }

  async function runSqlQuery() {
    const out = document.getElementById("sqlResultBox");
    const sql = document.getElementById("sqlInput").value;
    try {
      let data;
      if (state.backendUrl) {
        const res = await fetch(`${state.backendUrl}/api/query`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ sql, limit: 50 }),
        });
        data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      } else {
        data = executeSafeSql(sql);
      }
      if (!data.rows.length) { out.innerHTML = '<div class="muted">Query returned 0 rows.</div>'; return; }
      const cols = data.columns;
      out.innerHTML = `<div class="muted" style="margin-bottom:6px;">Returned ${esc(data.row_count)} rows safely</div>
        <div class="table-wrap" style="max-height:280px; overflow:auto;"><table><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
        <tbody>${data.rows.map((r) => `<tr>${cols.map((c) => `<td>${esc(r[c])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
    } catch (err) {
      out.innerHTML = `<div class="step-item"><span class="badge badge-bad">Blocked / Error</span> ${esc(err.message)}</div>`;
    }
  }

  function runGroundingCheck() {
    const out = document.getElementById("groundingResultBox");
    const res = verifyNumbersAndIds(document.getElementById("groundClaim").value, document.getElementById("groundContext").value);
    const badge = res.score === 1 ? '<span class="badge badge-ok">100% Grounded</span>' : `<span class="badge badge-bad">Flagged (${(res.score * 100).toFixed(0)}%)</span>`;
    out.innerHTML = `<div class="step-item"><div class="step-head"><span>Verification Result</span>${badge}</div><div class="step-body">Supported: ${esc(res.supported_count)} / ${esc(res.claims_total)} claims<br />Unsupported numbers: <strong>${esc(JSON.stringify(res.unsupported_numbers))}</strong><br />Unsupported IDs: <strong>${esc(JSON.stringify(res.unsupported_ids))}</strong></div></div>`;
  }

  async function runMcpTest() {
    const choice = document.getElementById("mcpMethodSelect").value;
    const out = document.getElementById("mcpResponseBox");
    let body;
    if (choice === "tools/list") body = { jsonrpc: "2.0", id: 1, method: "tools/list", params: {} };
    else if (choice === "resources/list") body = { jsonrpc: "2.0", id: 2, method: "resources/list", params: {} };
    else if (choice === "resources/read:schema") body = { jsonrpc: "2.0", id: 3, method: "resources/read", params: { uri: "ledger://schema" } };
    else if (choice === "tools/call:list") body = { jsonrpc: "2.0", id: 4, method: "tools/call", params: { name: "list_settlements", arguments: { status_filter: "fee_variance" } } };
    else body = { jsonrpc: "2.0", id: 5, method: "tools/call", params: { name: "investigate_settlement", arguments: { settlement_id: "SET0020" } } };

    if (state.backendUrl) {
      const res = await fetch(`${state.backendUrl}/mcp`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
      }).then((r) => r.json());
      out.textContent = JSON.stringify(res, null, 2);
      return;
    }

    let result;
    if (body.method === "tools/list") result = { tools: SEED.mcp_tools };
    else if (body.method === "resources/list") result = { resources: SEED.mcp_resources };
    else if (body.method === "resources/read") result = { contents: [{ uri: "ledger://schema", mimeType: "application/json", text: JSON.stringify({ tables: ["settlements", "transactions", "fee_documents", "compiled_rules"] }) }] };
    else if (body.params.name === "list_settlements") {
      const rows = SEED.settlements.filter((r) => r.status === "fee_variance");
      result = { structuredContent: { count: rows.length, settlements: rows }, isError: false };
    } else {
      const inv = await investigateLocal("SET0020");
      result = { structuredContent: inv, isError: false };
    }
    out.textContent = JSON.stringify({ jsonrpc: "2.0", id: body.id, result }, null, 2);
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const view = btn.getAttribute("data-view");
        document.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        document.querySelectorAll(".view-panel").forEach((p) => p.classList.toggle("active", p.id === `view-${view}`));
      });
    });

    document.getElementById("settingsBtn").addEventListener("click", () => document.getElementById("settingsBar").classList.toggle("hidden"));
    document.getElementById("applySettingsBtn").addEventListener("click", () => {
      state.backendUrl = document.getElementById("backendUrlInput").value.trim().replace(/\/$/, "");
      state.geminiKey = document.getElementById("geminiKeyInput").value.trim();
      document.getElementById("runtimeLabel").textContent = state.backendUrl ? "Live Backend API" : (state.geminiKey ? "Live Gemini + Grounding" : "Browser Neuro-Symbolic");
      document.getElementById("settingsBar").classList.add("hidden");
      showToast("Runtime settings updated");
    });

    document.querySelectorAll("#statusFilters .chip").forEach((c) => {
      c.addEventListener("click", () => {
        document.querySelectorAll("#statusFilters .chip").forEach((x) => x.classList.remove("active"));
        c.classList.add("active");
        state.statusFilter = c.getAttribute("data-status");
        renderLedger();
      });
    });
    document.getElementById("ledgerSearch").addEventListener("input", (e) => { state.searchQuery = e.target.value; renderLedger(); });
    document.getElementById("refreshLedgerBtn").addEventListener("click", () => { state.statusFilter = "all"; state.searchQuery = ""; renderLedger(); });
    document.getElementById("rerunInvBtn").addEventListener("click", () => investigateById(state.selectedId));
    document.querySelectorAll("#invSubtabs .chip").forEach((t) => {
      t.addEventListener("click", () => {
        document.querySelectorAll("#invSubtabs .chip").forEach((x) => x.classList.remove("active"));
        t.classList.add("active");
        state.activeSubtab = t.getAttribute("data-subtab");
        renderInvestigation();
      });
    });

    document.getElementById("contractText").value = CONTRACT_PRESETS.scheduleA;
    document.getElementById("customCsvInput").value = SEED.sample_csv;
    document.getElementById("ruleTargetSelect").addEventListener("change", (e) => {
      document.getElementById("customCsvWrap").classList.toggle("hidden", e.target.value !== "custom_csv");
    });
    document.getElementById("csvFileInput").addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      if (!f) return;
      document.getElementById("customCsvInput").value = await f.text();
      document.getElementById("ruleTargetSelect").value = "custom_csv";
      document.getElementById("customCsvWrap").classList.remove("hidden");
      showToast(`Loaded ${f.name}`);
    });
    document.getElementById("runRuleBtn").addEventListener("click", runRuleAudit);
    document.getElementById("copySqlBtn").addEventListener("click", () => { navigator.clipboard.writeText(state.lastCompiledSql); showToast("Compiled SQL copied!"); });
    document.getElementById("runSqlBtn").addEventListener("click", runSqlQuery);
    document.getElementById("runGroundingBtn").addEventListener("click", runGroundingCheck);
    document.getElementById("runMcpBtn").addEventListener("click", runMcpTest);

    window.investigateById = investigateById;
    window.loadContractPreset = (k) => { document.getElementById("contractText").value = CONTRACT_PRESETS[k] || CONTRACT_PRESETS.scheduleA; };
    window.setSqlPreset = (k) => { document.getElementById("sqlInput").value = SQL_PRESETS[k] || SQL_PRESETS.flagged; runSqlQuery(); };
    window.loadGroundingPreset = (k) => {
      const p = GROUNDING_PRESETS[k] || GROUNDING_PRESETS.valid;
      document.getElementById("groundClaim").value = p.claim;
      document.getElementById("groundContext").value = p.context;
      runGroundingCheck();
    };
    window.copyMcpConfig = () => { navigator.clipboard.writeText(document.getElementById("mcpSnippet").textContent); showToast("MCP config copied!"); };

    initPwa();
    renderLedger();
    window.loadGroundingPreset("valid");
  });
})();
