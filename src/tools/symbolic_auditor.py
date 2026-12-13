"""Neuro-symbolic contract rule compiler and sandboxed DECIMAL leakage auditor."""
from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from typing import Any

from src.data.init_db import connect_readonly
from src.llm import complete_text
from src.sandbox.runner import run_in_sandbox

try:
    import sqlglot
except ImportError:  # pragma: no cover
    sqlglot = None

CANONICAL_COLUMNS = (
    "txn_id",
    "payment_rail",
    "card_segment",
    "txn_amount",
    "actual_fee",
    "type",
)


def rule_for_settlement(settlement: dict[str, Any]) -> str:
    """Return the exact contract SQL CASE rule tailored to a settlement's volume tier & type."""
    gross = float(settlement.get("gross_amount", 0.0))
    std_rate = "0.0220" if gross > 10000.0 else "0.0250"
    return (
        "CASE "
        "WHEN type = 'refund' THEN CAST(0 AS DECIMAL(18,4)) "
        "WHEN payment_rail = 'UPI' THEN CAST(0 AS DECIMAL(18,4)) "
        "WHEN payment_rail = 'CARD' AND card_segment = 'COMMERCIAL_CREDIT' AND txn_amount > 10000 "
        "THEN LEAST(CAST(txn_amount * 0.0035 AS DECIMAL(18,4)), CAST(150 AS DECIMAL(18,4))) "
        "WHEN payment_rail = 'CARD' AND card_segment = 'COMMERCIAL_CREDIT' AND txn_amount <= 10000 "
        "THEN CAST(25 AS DECIMAL(18,4)) "
        f"ELSE CAST(txn_amount * {std_rate} AS DECIMAL(18,4)) END"
    )

FORBIDDEN_EXPR_KEYWORDS = {
    "DROP",
    "DELETE",
    "UPDATE",
    "INSERT",
    "ALTER",
    "ATTACH",
    "DETACH",
    "COPY",
    "CREATE",
    "PRAGMA",
    "SELECT",
    "UNION",
    "EXEC",
}

DEFAULT_RULE_SQL = (
    "CASE "
    "WHEN payment_rail = 'UPI' THEN CAST(0 AS DECIMAL(18,4)) "
    "WHEN payment_rail = 'CARD' AND card_segment = 'COMMERCIAL_CREDIT' AND txn_amount > 10000 "
    "THEN LEAST(CAST(txn_amount * 0.0035 AS DECIMAL(18,4)), CAST(150 AS DECIMAL(18,4))) "
    "WHEN payment_rail = 'CARD' AND card_segment = 'COMMERCIAL_CREDIT' AND txn_amount <= 10000 "
    "THEN CAST(25 AS DECIMAL(18,4)) "
    "ELSE CAST(txn_amount * 0.025 AS DECIMAL(18,4)) END"
)


def validate_sql_expression(sql_expr: str) -> str:
    """Symbolic guardrail ensuring `sql_expr` is a safe non-mutating SQL CASE expression."""
    cleaned = (sql_expr or "").strip()
    if not cleaned:
        raise ValueError("SQL expression cannot be empty.")
    if ";" in cleaned or "--" in cleaned or "/*" in cleaned:
        raise ValueError("Comments and statement terminators are forbidden in rule expressions.")

    upper = cleaned.upper()
    if not (upper.startswith("CASE ") and upper.endswith("END")):
        raise ValueError("Rule expression must be a single SQL CASE ... END expression.")

    tokens = set(re.findall(r"\b[A-Z_]+\b", upper))
    bad = tokens & FORBIDDEN_EXPR_KEYWORDS
    if bad:
        raise ValueError(f"Disallowed keywords in rule expression: {sorted(bad)}")

    if sqlglot is not None:
        sqlglot.parse_one(f"SELECT {cleaned} AS expected_fee FROM transactions", read="sqlite")
    return cleaned


def _deterministic_compile_rule(contract_text: str) -> dict[str, str]:
    """Compile common payment processing clauses into a deterministic SQL CASE rule."""
    text = (contract_text or "").strip()
    lower = text.lower()
    clauses: list[str] = []

    if "upi" in lower and ("zero" in lower or "0.00" in lower or "0%" in lower):
        clauses.append("WHEN payment_rail = 'UPI' THEN CAST(0 AS DECIMAL(18,4))")

    # Match percentage + optional threshold + cap on commercial credit cards
    pct_match = re.search(r"(\d+(?:\.\d+)?)\s*%", lower)
    cap_match = re.search(r"cap(?:ped)?\s+at\s+(?:rs\.?|\$)?\s*(\d+(?:,\d{3})*(?:\.\d+)?)", lower)
    thresh_match = re.search(r"(?:greater than|above|>)\s*(?:rs\.?|\$)?\s*(\d+(?:,\d{3})*(?:\.\d+)?)", lower)
    flat_match = re.search(r"flat\s+(?:fee\s+of\s+)?(?:rs\.?|\$)?\s*(\d+(?:,\d{3})*(?:\.\d+)?)", lower)

    if "commercial credit" in lower and pct_match:
        rate = float(pct_match.group(1)) / 100.0
        threshold = float(thresh_match.group(1).replace(",", "")) if thresh_match else 10000.0
        if cap_match:
            cap_val = float(cap_match.group(1).replace(",", ""))
            then_expr = f"LEAST(CAST(txn_amount * {rate:.6f} AS DECIMAL(18,4)), CAST({cap_val:.4f} AS DECIMAL(18,4)))"
        else:
            then_expr = f"CAST(txn_amount * {rate:.6f} AS DECIMAL(18,4))"
        clauses.append(
            f"WHEN payment_rail = 'CARD' AND card_segment = 'COMMERCIAL_CREDIT' AND txn_amount > {threshold:.2f} THEN {then_expr}"
        )
        if flat_match:
            flat_val = float(flat_match.group(1).replace(",", ""))
            clauses.append(
                f"WHEN payment_rail = 'CARD' AND card_segment = 'COMMERCIAL_CREDIT' AND txn_amount <= {threshold:.2f} THEN CAST({flat_val:.4f} AS DECIMAL(18,4))"
            )

    if not clauses:
        return {
            "rule_name": "Standard Schedule A fee policy",
            "contract_citation": text[:300] or "Standard merchant & UPI Schedule A terms.",
            "sql_expression": DEFAULT_RULE_SQL,
            "compiler_mode": "deterministic-symbolic",
        }

    default_rate = 0.025
    if "2.2%" in lower and not ("commercial credit" in lower):
        default_rate = 0.022
    expr = f"CASE {' '.join(clauses)} ELSE CAST(txn_amount * {default_rate:.4f} AS DECIMAL(18,4)) END"
    validate_sql_expression(expr)
    return {
        "rule_name": "Compiled Schedule A fee rule",
        "contract_citation": text[:300],
        "sql_expression": expr,
        "compiler_mode": "deterministic-symbolic",
    }


def compile_contract_to_rule(contract_text: str, *, preferred_provider: str | None = None) -> dict[str, str]:
    """Compile natural-language fee clauses into a validated SQL CASE rule."""
    fallback = _deterministic_compile_rule(contract_text)
    system_prompt = (
        "You are a Neuro-Symbolic Financial Rule Compiler. "
        "Return valid JSON only with keys: rule_name, contract_citation, sql_expression. "
        "sql_expression MUST be a single SQL CASE ... END expression calculating expected_fee "
        "using ONLY columns (txn_id, payment_rail, card_segment, txn_amount, actual_fee). "
        "payment_rail is one of 'UPI', 'CARD', 'NEFT'. card_segment is 'COMMERCIAL_CREDIT', 'CONSUMER_DEBIT', 'NA'. "
        "Use CAST(... AS DECIMAL(18,4)) or LEAST(...). Never write SELECT or mutating SQL."
    )
    user_prompt = f"Compile this contract schedule into the JSON rule schema:\n\n{contract_text}"
    llm_resp = complete_text(
        system_prompt,
        user_prompt,
        fallback_text=json.dumps(fallback),
        preferred_provider=preferred_provider,
        temperature=0.0,
        json_mode=True,
    )
    if llm_resp.fallback_used:
        return fallback

    try:
        parsed = json.loads(llm_resp.text)
        expr = validate_sql_expression(str(parsed.get("sql_expression", "")))
        return {
            "rule_name": str(parsed.get("rule_name") or fallback["rule_name"]),
            "contract_citation": str(parsed.get("contract_citation") or contract_text[:300]),
            "sql_expression": expr,
            "compiler_mode": f"{llm_resp.provider}:{llm_resp.model}",
        }
    except Exception:  # noqa: BLE001
        return fallback


def _rows_to_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(CANONICAL_COLUMNS))
    writer.writeheader()
    for row in rows:
        out = {col: row.get(col, "") for col in CANONICAL_COLUMNS}
        if not out["type"]:
            out["type"] = "sale"
        writer.writerow(out)
    return buf.getvalue()


_SANDBOX_AUDIT_SCRIPT = '''
import csv
import json
import sqlite3
from decimal import Decimal, ROUND_HALF_UP

RULE_SQL = {rule_sql_json}

con = sqlite3.connect(":memory:")
con.create_function("LEAST", -1, lambda *args: min(args))
con.create_function("GREATEST", -1, lambda *args: max(args))
con.execute(
    """
    CREATE TABLE txns (
        txn_id TEXT,
        payment_rail TEXT,
        card_segment TEXT,
        txn_amount REAL,
        actual_fee REAL,
        type TEXT
    )
    """
)

with open("transactions.csv", "r", encoding="utf-8", newline="") as fh:
    reader = csv.DictReader(fh)
    rows = [
        (
            r["txn_id"],
            r["payment_rail"],
            r["card_segment"],
            float(r["txn_amount"]),
            float(r["actual_fee"]),
            (r.get("type") or "sale"),
        )
        for r in reader
    ]

con.executemany("INSERT INTO txns VALUES (?,?,?,?,?,?)", rows)
query = f"""
SELECT
    txn_id,
    payment_rail,
    card_segment,
    txn_amount,
    actual_fee,
    type,
    ({{RULE_SQL}}) AS expected_fee
FROM txns
ORDER BY txn_id
"""
out_rows = []
leaking = []
total_leakage = Decimal("0.00")
sum_txn_amount = Decimal("0.00")
sum_actual_fee = Decimal("0.00")

for txn_id, rail, seg, amt, actual, ttype, expected in con.execute(query).fetchall():
    d_amt = Decimal(str(amt)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    d_actual = Decimal(str(actual)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    d_expected = Decimal(str(expected if expected is not None else 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    diff = (d_actual - d_expected).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    sum_txn_amount += d_amt
    sum_actual_fee += d_actual
    item = {{
        "txn_id": txn_id,
        "payment_rail": rail,
        "card_segment": seg,
        "type": ttype,
        "txn_amount": float(d_amt),
        "actual_fee": float(d_actual),
        "expected_fee": float(d_expected),
        "revenue_leakage": float(diff),
    }}
    out_rows.append(item)
    if diff > Decimal("0.01"):
        leaking.append(item)
        total_leakage += diff

print(json.dumps({{
    "total_rows": len(out_rows),
    "leaking_count": len(leaking),
    "total_leakage": float(total_leakage.quantize(Decimal("0.01"))),
    "sum_txn_amount": float(sum_txn_amount.quantize(Decimal("0.01"))),
    "sum_actual_fee": float(sum_actual_fee.quantize(Decimal("0.01"))),
    "leaking_rows": leaking,
    "all_rows": out_rows[:25],
}}))
'''


def audit_transactions_in_sandbox(
    sql_expression: str,
    *,
    settlement_id: str | None = None,
    csv_text: str | None = None,
    preferred_sandbox: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Execute a compiled SQL rule audit inside BoxLite, Sandcovery, or isolated local sandbox."""
    safe_expr = validate_sql_expression(sql_expression)

    if csv_text is None:
        con = connect_readonly(db_path)
        try:
            if settlement_id:
                rows = [
                    dict(r)
                    for r in con.execute(
                        "SELECT txn_id, payment_rail, card_segment, txn_amount, actual_fee, type "
                        "FROM transactions WHERE settlement_id = ? ORDER BY txn_id",
                        (settlement_id,),
                    ).fetchall()
                ]
            else:
                rows = [
                    dict(r)
                    for r in con.execute(
                        "SELECT txn_id, payment_rail, card_segment, txn_amount, actual_fee, type "
                        "FROM transactions ORDER BY txn_id LIMIT 50"
                    ).fetchall()
                ]
        finally:
            con.close()
        csv_payload = _rows_to_csv(rows)
    else:
        csv_payload = csv_text

    script = _SANDBOX_AUDIT_SCRIPT.format(rule_sql_json=json.dumps(safe_expr))
    sandbox_res = run_in_sandbox(
        script,
        input_files={"transactions.csv": csv_payload},
        preferred_backend=preferred_sandbox,
    )
    if not sandbox_res.ok or not sandbox_res.output_json:
        raise RuntimeError(f"Sandbox audit failed ({sandbox_res.backend_used}): {sandbox_res.stderr}")

    data = dict(sandbox_res.output_json)
    data["sandbox"] = {
        "backend_used": sandbox_res.backend_used,
        "duration_ms": sandbox_res.duration_ms,
        "fallback_reason": sandbox_res.fallback_reason,
    }
    data["sql_expression"] = safe_expr
    return data
