"""Zero-LLM mathematical & ID grounding verification for financial agent outputs."""
from __future__ import annotations

import json
import re
from typing import Any

GENERIC_NUM = {"0", "0.0", "0.00", "0.0000", "1", "2", "3", "4", "5", "10", "100"}
STOP_IDS = {
    "INR", "USD", "EUR", "SQL", "JSON", "HIGH", "LOW", "MEDIUM", "CRITICAL",
    "WATCH", "GOOD", "POOR", "YES", "NO", "THE", "AND", "FOR", "FROM", "WITH",
    "CASE", "WHEN", "THEN", "ELSE", "END", "CAST", "TRUE", "FALSE", "NULL",
    "UPI", "CARD", "NEFT", "P2M", "P2P", "PPI", "GST", "TDS", "MDR", "SLA",
    "CFO", "RAG", "LLM", "API", "PASS", "FAIL", "AUDIT", "APPROVED",
    "REJECTED", "NEEDS_REVIEW", "SUGGESTION_ID", "OWNER_TEAM", "EXPECTED_RECOVERY",
    "CFO_ONE_LINER", "AMOUNT_RECONCILIATION", "EVIDENCE_COMPLETENESS",
    "POLICY_COMPLIANCE", "DUPLICATE_PRIOR_CASE", "SEGREGATION_OF_DUTIES",
    "GROUNDING", "REQUEST_FILE", "DISPUTE_DRAFT", "DATA_REQUEST", "ACTION_QUEUE",
    "DRAFT_DISPUTE", "DRAFT_DATA_REQUEST", "WRITE_OFF", "ADJUST_RULE",
    "DATA_REQUEST_DRAFT", "SUG-1", "SUG-2", "SUG-3", "SUG-4", "SUG-5",
    "MCP", "A2A", "RULE_001", "FEE_VARIANCE", "SETTLEMENT_MISMATCH",
}

REQUIRED_AUDIT_CHECKS = {
    "amount_reconciliation",
    "evidence_completeness",
    "policy_compliance",
    "grounding",
}

_NUM_RE = re.compile(r"(?<![A-Za-z0-9])-?\d+(?:,\d{3})*(?:\.\d+)?(?![A-Za-z0-9])")
_ID_RE = re.compile(r"\b([A-Za-z]{2,}\d[A-Za-z0-9]*|[A-Za-z]{2,}[-:][A-Za-z0-9:-]*\d[A-Za-z0-9:-]*)\b")


def is_refusal(text: str) -> bool:
    """Return True when the output explicitly declines due to insufficient data."""
    lowered = (text or "").strip().lower()
    return bool(lowered) and "insufficient data" in lowered


def _close_to_pool(num: float, pool: list[float]) -> bool:
    for val in pool:
        if abs(val - num) <= 0.015:
            return True
        if val != 0 and abs(val - num) / abs(val) <= 0.002:
            return True
        if abs(val * 100 - num) <= 0.05 or abs(val * 10000 - num) <= 0.5:
            return True
        if abs(num * 100 - val) <= 0.05 or abs(num * 10000 - val) <= 0.5:
            return True
    return False


def _build_context_pool(context: str) -> tuple[str, list[float]]:
    numbers = [float(m.replace(",", "")) for m in _NUM_RE.findall(context or "")]
    derived = list(numbers)
    cap = min(len(numbers), 30)
    for i in range(cap):
        for j in range(i + 1, cap):
            a, b = numbers[i], numbers[j]
            derived.extend([a + b, abs(a - b), a * b])
            if b != 0:
                derived.append(a / b)
            if a != 0:
                derived.append(b / a)
    return (context or "").upper(), derived


def extract_numbers_and_ids(text: str) -> tuple[list[float], list[str]]:
    """Extract numeric claims and domain identifiers from text."""
    nums: list[float] = []
    for raw in _NUM_RE.findall(text or ""):
        if raw in GENERIC_NUM:
            continue
        try:
            val = float(raw.replace(",", ""))
        except ValueError:
            continue
        if 2020 <= val <= 2035 and raw.isdigit() and len(raw) == 4:
            continue
        nums.append(val)

    ids: list[str] = []
    for match in _ID_RE.findall((text or "").upper()):
        if match in STOP_IDS or (match.isdigit() and len(match) < 5):
            continue
        ids.append(match)
    return nums, ids


def verify_numbers_and_ids(claim_text: str, context_text: str) -> dict[str, Any]:
    """Verify every number and ID in `claim_text` is grounded in `context_text`."""
    if is_refusal(claim_text):
        return {
            "status": "pass",
            "score": 1.0,
            "claims_total": 0,
            "supported_count": 0,
            "unsupported_numbers": [],
            "unsupported_ids": [],
        }

    ctx_upper, pool = _build_context_pool(context_text)
    nums, ids = extract_numbers_and_ids(claim_text)

    unsupported_numbers: list[float] = []
    unsupported_ids: list[str] = []
    supported = 0

    for n in nums:
        if _close_to_pool(n, pool):
            supported += 1
        else:
            unsupported_numbers.append(n)

    for ident in ids:
        if ident in ctx_upper or ident.split(":")[-1] in ctx_upper:
            supported += 1
        else:
            unsupported_ids.append(ident)

    claims_total = len(nums) + len(ids)
    score = 1.0 if claims_total == 0 else round(supported / claims_total, 4)
    return {
        "status": "pass" if score == 1.0 else "warn",
        "score": score,
        "claims_total": claims_total,
        "supported_count": supported,
        "unsupported_numbers": unsupported_numbers,
        "unsupported_ids": unsupported_ids,
    }


def validate_auditor_payload(payload: str | dict[str, Any]) -> dict[str, Any]:
    """Validate structured auditor output schema and suggestion completeness."""
    if isinstance(payload, str):
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            return {"valid": False, "score": 0.0, "reason": f"Invalid JSON: {exc}"}
    else:
        data = payload

    if not isinstance(data, dict):
        return {"valid": False, "score": 0.0, "reason": "Auditor output must be a JSON object"}

    checks = data.get("checks") or []
    check_names = {c.get("name") for c in checks if isinstance(c, dict)}
    missing_checks = sorted(REQUIRED_AUDIT_CHECKS - check_names)
    suggestions = data.get("suggestions") or []
    has_suggestions = isinstance(suggestions, list) and len(suggestions) > 0
    verdict_ok = data.get("verdict") in {"approved", "needs_review", "rejected"}

    parts = [
        1.0 if verdict_ok else 0.0,
        1.0 if not missing_checks else max(0.0, 1.0 - len(missing_checks) / len(REQUIRED_AUDIT_CHECKS)),
        1.0 if has_suggestions else 0.0,
        1.0 if bool(data.get("cfo_one_liner")) else 0.0,
    ]
    score = round(sum(parts) / len(parts), 4)
    return {
        "valid": score == 1.0,
        "score": score,
        "missing_checks": missing_checks,
        "has_suggestions": has_suggestions,
        "verdict_ok": verdict_ok,
    }
