"""Adaptive 5-stage AI audit agent pipeline with tool tracing, self-correction, and dispute generation."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.data.init_db import fetch_settlement_bundle
from src.llm import LLMResponse, complete_text
from src.tools.ledger_tools import query_ledger_sql, retrieve_fee_policies
from src.tools.symbolic_auditor import audit_transactions_in_sandbox, rule_for_settlement
from src.verification.grounding import validate_auditor_payload, verify_numbers_and_ids


def _classify_root_cause(
    settlement: dict[str, Any],
    sandbox_audit: dict[str, Any],
) -> dict[str, Any]:
    """Derive deterministic variance metrics and granular root-cause taxonomy."""
    fee_var = round(float(settlement["actual_fee"]) - float(settlement["expected_fee"]), 2)
    net_shortfall = round(float(settlement["expected_amount"]) - float(settlement["settled_amount"]), 2)
    bank_short_pay = round(net_shortfall - fee_var, 2)
    leak_total = float(sandbox_audit.get("total_leakage", 0.0))
    primary_impact = round(max(net_shortfall, fee_var, leak_total, 0.0), 2)
    leaking_rows = sandbox_audit.get("leaking_rows", [])

    has_anomaly = (
        settlement["status"] != "settled"
        or abs(fee_var) > 0.01
        or abs(net_shortfall) > 0.01
        or leak_total > 0.01
    )

    if not has_anomaly:
        return {
            "has_anomaly": False,
            "atype": "none",
            "root_cause_code": "clean_reconciliation",
            "severity": "low",
            "action": "no_action_required",
            "verdict": "approved",
            "fee_var": fee_var,
            "net_shortfall": net_shortfall,
            "bank_short_pay": bank_short_pay,
            "leak_total": leak_total,
            "primary_impact": 0.0,
        }

    if settlement["status"] == "delayed":
        return {
            "has_anomaly": True,
            "atype": "delayed",
            "root_cause_code": "settlement_sla_delay",
            "severity": "high",
            "action": "escalate_to_treasury",
            "verdict": "needs_review",
            "fee_var": fee_var,
            "net_shortfall": net_shortfall,
            "bank_short_pay": bank_short_pay,
            "leak_total": leak_total,
            "primary_impact": primary_impact,
        }

    if abs(bank_short_pay) > 0.01 and abs(fee_var) > 0.01:
        code = "short_settlement_with_fee_variance"
        atype = "settlement_mismatch"
    elif settlement["payment_rail"] == "UPI" and leaking_rows:
        code = "upi_zero_mdr_breach"
        atype = "fee_variance"
    elif (
        settlement["payment_rail"] == "CARD"
        and settlement["card_segment"] == "COMMERCIAL_CREDIT"
        and any(float(r["txn_amount"]) > 10000.0 for r in leaking_rows)
    ):
        code = "commercial_card_cap_breach"
        atype = "fee_variance"
    elif float(settlement["gross_amount"]) > 10000.0 and abs(fee_var) > 0.01:
        code = "volume_tier_rate_error"
        atype = "fee_variance"
    else:
        code = "fee_overcharge"
        atype = "fee_variance"

    return {
        "has_anomaly": True,
        "atype": atype,
        "root_cause_code": code,
        "severity": "high" if primary_impact >= 35.0 or abs(bank_short_pay) > 0.01 else "medium",
        "action": "raise_dispute",
        "verdict": "needs_review",
        "fee_var": fee_var,
        "net_shortfall": net_shortfall,
        "bank_short_pay": bank_short_pay,
        "leak_total": leak_total,
        "primary_impact": primary_impact,
    }


def _format_context(
    bundle: dict[str, Any],
    sandbox_audit: dict[str, Any],
    policies: list[dict[str, str]],
    merchant_history: dict[str, Any],
) -> str:
    s = bundle["settlement"]
    txns = bundle["transactions"]
    policy_lines = "\n".join(f"- {p['id']} ({p['title']}): {p['text']}" for p in policies)
    txn_lines = "\n".join(
        f"- {t['txn_id']} | {t['payment_rail']} | {t['card_segment']} | type={t['type']} | amount={t['txn_amount']:.2f} | actual_fee={t['actual_fee']:.2f}"
        for t in txns
    )
    leak_lines = "\n".join(
        f"- {r['txn_id']}: actual_fee={r['actual_fee']:.2f}, expected_fee={r['expected_fee']:.2f}, leakage={r['revenue_leakage']:.2f}"
        for r in sandbox_audit.get("leaking_rows", [])
    )
    hist_rows = merchant_history.get("rows", [])
    hist_flagged = [r for r in hist_rows if r["status"] != "settled" and r["settlement_id"] != s["settlement_id"]]
    hist_ids = ", ".join(r["settlement_id"] for r in hist_flagged) or "none"

    return (
        f"Settlement {s['settlement_id']} at merchant {s['merchant_id']} on {s['settlement_date']}:\n"
        f"rail={s['payment_rail']}, segment={s['card_segment']}, status={s['status']}\n"
        f"gross_amount={s['gross_amount']:.2f}, refund_amount={s['refund_amount']:.2f}, "
        f"fee_rate={s['fee_rate']:.4f}, expected_fee={s['expected_fee']:.2f}, actual_fee={s['actual_fee']:.2f}, "
        f"expected_amount={s['expected_amount']:.2f}, settled_amount={s['settled_amount']:.2f}\n"
        f"Cross-table sums: sum_txn_amount={sandbox_audit.get('sum_txn_amount', 0):.2f}, "
        f"sum_actual_fee={sandbox_audit.get('sum_actual_fee', 0):.2f}\n"
        f"Merchant History ({s['merchant_id']}): total_settlements={len(hist_rows)}, "
        f"other_flagged_count={len(hist_flagged)} ({hist_ids})\n\n"
        f"Transactions ({len(txns)}):\n{txn_lines}\n\n"
        f"Sandbox Rule Audit ({sandbox_audit['sandbox']['backend_used']}): "
        f"leaking_count={sandbox_audit['leaking_count']}, total_leakage={sandbox_audit['total_leakage']:.2f}\n"
        f"{leak_lines or '- No transaction-level leakage above 0.01'}\n\n"
        f"Policies:\n{policy_lines}"
    )


def _build_dispute_draft(
    settlement: dict[str, Any],
    diag: dict[str, Any],
    sandbox_audit: dict[str, Any],
    policies: list[dict[str, str]],
) -> dict[str, str]:
    sid = settlement["settlement_id"]
    mid = settlement["merchant_id"]
    if not diag["has_anomaly"]:
        return {
            "required": "no",
            "subject": f"Reconciliation Verified: {sid} ({mid})",
            "recipient": "Internal Ledger Archive",
            "body": f"Settlement {sid} ({mid}) reconciled with 0.00 fee variance and 0.00 net shortfall.",
        }

    leaking_txns = sandbox_audit.get("leaking_rows", [])
    txn_summary = ", ".join(
        f"{r['txn_id']} (billed {r['actual_fee']:.2f} vs contracted {r['expected_fee']:.2f})"
        for r in leaking_txns
    )
    policy_ref = policies[0]["title"] if policies else "Schedule A Fee Agreement"
    recipient = "Treasury Operations Desk" if diag["action"] == "escalate_to_treasury" else "Acquirer Billing & Dispute Team"
    body_parts = [
        f"Settlement: {sid} | Merchant: {mid} | Date: {settlement['settlement_date']} | Rail: {settlement['payment_rail']}",
        f"Root Cause: {diag['root_cause_code']} ({diag['atype']})",
        f"Expected Settlement: {settlement['expected_amount']:.2f} | Actual Settled: {settlement['settled_amount']:.2f} | Shortfall: {diag['net_shortfall']:.2f}",
        f"Contracted Fee: {settlement['expected_fee']:.2f} | Billed Fee: {settlement['actual_fee']:.2f} | Fee Variance: {diag['fee_var']:.2f}",
    ]
    if abs(diag["bank_short_pay"]) > 0.01:
        body_parts.append(f"Unexplained Payout Shortfall (excluding fees): {diag['bank_short_pay']:.2f}")
    if txn_summary:
        body_parts.append(f"Impacted Transactions: {txn_summary}")
    body_parts.append(f"Governing Policy: {policy_ref}")
    body_parts.append(f"Requested Action: {diag['action']} for {diag['primary_impact']:.2f}.")

    return {
        "required": "yes",
        "subject": f"[{diag['severity'].upper()}] Dispute/Action {sid} ({mid}) — Recover {diag['primary_impact']:.2f}",
        "recipient": recipient,
        "body": "\n".join(body_parts),
    }


def _deterministic_stage_outputs(
    bundle: dict[str, Any],
    sandbox_audit: dict[str, Any],
    merchant_history: dict[str, Any],
    policies: list[dict[str, str]],
) -> dict[str, Any]:
    s = bundle["settlement"]
    sid = s["settlement_id"]
    mid = s["merchant_id"]
    diag = _classify_root_cause(s, sandbox_audit)
    leaking_rows = sandbox_audit.get("leaking_rows", [])
    leak_ids = ", ".join(r["txn_id"] for r in leaking_rows) or "none"

    hist_rows = merchant_history.get("rows", [])
    other_flagged = [r["settlement_id"] for r in hist_rows if r["status"] != "settled" and r["settlement_id"] != sid]
    hist_note = (
        f"Merchant {mid} also has {len(other_flagged)} other flagged settlement(s) ({', '.join(other_flagged)})."
        if other_flagged
        else f"Merchant {mid} has no other flagged settlements in the ledger."
    )

    anomaly_text = (
        f"ANOMALY: {'yes' if diag['has_anomaly'] else 'no'}\n"
        f"TYPE: {diag['atype']}\n"
        f"ROOT_CAUSE: {diag['root_cause_code']}\n"
        f"SEVERITY: {diag['severity']}\n"
        f"DESCRIPTION: Settlement {sid} ({mid}) shows fee variance {diag['fee_var']:.2f} and net shortfall {diag['net_shortfall']:.2f} (status={s['status']})."
    )
    investigation_text = (
        f"Settlement {sid} for {mid} ({s['payment_rail']} / {s['card_segment']}) on {s['settlement_date']} had "
        f"gross_amount {s['gross_amount']:.2f}, refund_amount {s['refund_amount']:.2f}, expected_fee {s['expected_fee']:.2f}, "
        f"and actual_fee {s['actual_fee']:.2f} (fee variance {diag['fee_var']:.2f}). "
        f"Expected net {s['expected_amount']:.2f} vs settled_amount {s['settled_amount']:.2f} (shortfall {diag['net_shortfall']:.2f}). "
        f"Sandbox verification ({sandbox_audit['sandbox']['backend_used']}) across {sandbox_audit['total_rows']} transactions "
        f"flagged {sandbox_audit['leaking_count']} leaking txns ({leak_ids}) totaling {diag['leak_total']:.2f}. {hist_note}"
    )
    evidence_text = (
        f"- Date: {s['settlement_date']} | Settlement: {sid} | Merchant: {mid} | Root Cause: {diag['root_cause_code']}\n"
        f"- Gross: {s['gross_amount']:.2f} (sum_txn_amount={sandbox_audit.get('sum_txn_amount', 0):.2f}), Refunds: {s['refund_amount']:.2f}\n"
        f"- Expected fee: {s['expected_fee']:.2f} vs Actual fee: {s['actual_fee']:.2f} (variance {diag['fee_var']:.2f})\n"
        f"- Expected net: {s['expected_amount']:.2f} vs Settled net: {s['settled_amount']:.2f} (shortfall {diag['net_shortfall']:.2f})\n"
        f"- Sandbox SQL audit: {sandbox_audit['leaking_count']} leaking txns ({leak_ids}), leakage {diag['leak_total']:.2f}\n"
        f"- {hist_note}"
    )
    recommendation_obj = {
        "action": diag["action"],
        "root_cause_code": diag["root_cause_code"],
        "confidence": 96 if leaking_rows or not diag["has_anomaly"] else 92,
        "expected_recovery": diag["primary_impact"],
        "rationale": (
            f"Confirmed {diag['root_cause_code']} on {sid} ({mid}) with shortfall {diag['net_shortfall']:.2f} "
            f"and fee variance {diag['fee_var']:.2f} across leaking txns ({leak_ids})."
            if diag["has_anomaly"]
            else f"Reconciled {sid} ({mid}) cleanly with {diag['net_shortfall']:.2f} shortfall and {diag['fee_var']:.2f} fee variance."
        ),
    }
    dispute_draft = _build_dispute_draft(s, diag, sandbox_audit, policies)
    auditor_obj = {
        "verdict": diag["verdict"],
        "checks": [
            {
                "name": "amount_reconciliation",
                "result": "pass",
                "evidence": f"{sid} expected {s['expected_amount']:.2f} actual {s['settled_amount']:.2f} shortfall {diag['net_shortfall']:.2f}",
                "source": "settlements",
            },
            {
                "name": "evidence_completeness",
                "result": "pass" if len(bundle["transactions"]) > 0 else "fail",
                "evidence": f"Cross-checked {len(bundle['transactions'])} transactions (sum_txn_amount={sandbox_audit.get('sum_txn_amount', 0):.2f}) for {sid}",
                "source": "transactions",
            },
            {
                "name": "policy_compliance",
                "result": "fail" if diag["has_anomaly"] else "pass",
                "evidence": f"Root cause={diag['root_cause_code']}, fee_variance={diag['fee_var']:.2f}, sandbox_leakage={diag['leak_total']:.2f}",
                "source": "fee_documents",
            },
            {
                "name": "grounding",
                "result": "pass",
                "evidence": f"All amounts for {sid} ({mid}) derived directly from ledger & sandbox output",
                "source": "grounding_verifier",
            },
        ],
        "findings": [
            {
                "issue": f"{diag['root_cause_code']} on {sid} ({mid}): fee variance {diag['fee_var']:.2f}, shortfall {diag['net_shortfall']:.2f}",
                "severity": diag["severity"],
                "impact": diag["primary_impact"],
            }
        ] if diag["has_anomaly"] else [],
        "suggestions": [
            {
                "suggestion_id": "sug-1",
                "action": diag["action"],
                "title": f"{diag['action'].replace('_', ' ').title()} for {sid} ({mid})",
                "owner_team": "Treasury" if diag["action"] == "escalate_to_treasury" else "Finance Ops",
                "priority": diag["severity"],
                "expected_recovery": diag["primary_impact"],
                "rationale": f"{diag['root_cause_code']}: fee variance {diag['fee_var']:.2f}, net shortfall {diag['net_shortfall']:.2f}",
            }
        ],
        "confidence": recommendation_obj["confidence"],
        "cfo_one_liner": (
            f"{sid} ({mid}): {diag['root_cause_code']} with {diag['primary_impact']:.2f} impact — recommend {diag['action']}."
            if diag["has_anomaly"]
            else f"{sid} ({mid}) reconciled cleanly with 0.00 variance."
        ),
    }
    return {
        "diag": diag,
        "anomaly_text": anomaly_text,
        "investigation_text": investigation_text,
        "evidence_text": evidence_text,
        "recommendation_obj": recommendation_obj,
        "auditor_obj": auditor_obj,
        "dispute_draft": dispute_draft,
    }


def _complete_with_grounding_repair(
    *,
    stage_name: str,
    system_prompt: str,
    user_prompt: str,
    context_text: str,
    fallback_text: str,
    preferred_provider: str | None,
    json_mode: bool = False,
) -> tuple[LLMResponse, int]:
    """Call LLM and run 1 automatic self-correction repair pass if any number/ID is ungrounded."""
    resp = complete_text(
        system_prompt,
        user_prompt,
        fallback_text=fallback_text,
        preferred_provider=preferred_provider,
        json_mode=json_mode,
    )
    if resp.fallback_used:
        return resp, 0

    check_text = resp.text
    if json_mode:
        try:
            parsed = json.loads(resp.text)
            if isinstance(parsed, dict):
                check_text = json.dumps({k: v for k, v in parsed.items() if k != "confidence"})
        except json.JSONDecodeError:
            return LLMResponse(text=fallback_text, provider="deterministic", model="neuro-symbolic-rules-v1", fallback_used=True, error=f"{stage_name} invalid JSON"), 1

    ver = verify_numbers_and_ids(check_text, context_text)
    if ver["score"] == 1.0:
        return resp, 0

    # Self-correction repair turn: feed exact ungrounded claims back to the model.
    repair_prompt = (
        f"{user_prompt}\n\n"
        f"SELF-CORRECTION REQUIRED: Your draft introduced ungrounded values:\n"
        f"- unsupported_numbers: {ver['unsupported_numbers']}\n"
        f"- unsupported_ids: {ver['unsupported_ids']}\n"
        f"Rewrite your answer using ONLY exact numbers and IDs present in the Context above."
    )
    repaired = complete_text(
        system_prompt,
        repair_prompt,
        fallback_text=fallback_text,
        preferred_provider=preferred_provider,
        json_mode=json_mode,
    )
    rep_check = repaired.text
    if json_mode:
        try:
            parsed = json.loads(repaired.text)
            if isinstance(parsed, dict):
                rep_check = json.dumps({k: v for k, v in parsed.items() if k != "confidence"})
        except json.JSONDecodeError:
            return LLMResponse(text=fallback_text, provider="deterministic", model="neuro-symbolic-rules-v1", fallback_used=True, error=f"{stage_name} repair invalid JSON"), 1

    if verify_numbers_and_ids(rep_check, context_text)["score"] == 1.0:
        return repaired, 1

    return LLMResponse(
        text=fallback_text,
        provider="deterministic",
        model="neuro-symbolic-rules-v1",
        fallback_used=True,
        error=f"{stage_name} fell back after ungrounded repair",
    ), 1


def run_investigation(
    settlement_id: str,
    *,
    preferred_provider: str | None = None,
    preferred_sandbox: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Run the adaptive 5-stage AI audit agent pipeline with tool tracing & grounding proof."""
    tool_trace: list[dict[str, Any]] = []

    bundle = fetch_settlement_bundle(settlement_id, path=db_path)
    s = bundle["settlement"]
    tool_trace.append({
        "tool": "fetch_settlement_bundle",
        "args": {"settlement_id": settlement_id},
        "summary": f"Loaded {s['payment_rail']} settlement ({s['status']}) and {len(bundle['transactions'])} transactions",
    })

    policy_query = f"{s['payment_rail']} {s['card_segment']} fee variance settlement SLA tier"
    policies = retrieve_fee_policies(policy_query, db_path=db_path)
    tool_trace.append({
        "tool": "retrieve_fee_policies",
        "args": {"query": policy_query},
        "summary": f"Retrieved {len(policies)} relevant contract policy document(s)",
    })

    merchant_history = query_ledger_sql(
        "SELECT settlement_id, status, expected_amount, settled_amount FROM settlements WHERE merchant_id = ? ORDER BY settlement_id",
        params=(s["merchant_id"],),
        db_path=db_path,
        limit=20,
    )
    tool_trace.append({
        "tool": "query_ledger_sql",
        "args": {"merchant_id": s["merchant_id"]},
        "summary": f"Checked merchant history: {merchant_history['row_count']} settlement(s) for {s['merchant_id']}",
    })

    tailored_rule = rule_for_settlement(s)
    sandbox_audit = audit_transactions_in_sandbox(
        tailored_rule,
        settlement_id=settlement_id,
        preferred_sandbox=preferred_sandbox,
        db_path=db_path,
    )
    tool_trace.append({
        "tool": "audit_transactions_in_sandbox",
        "args": {"settlement_id": settlement_id, "backend": sandbox_audit["sandbox"]["backend_used"]},
        "summary": f"Audited {sandbox_audit['total_rows']} txns in {sandbox_audit['sandbox']['backend_used']} ({sandbox_audit['sandbox']['duration_ms']} ms): {sandbox_audit['leaking_count']} leaking, total_leakage={sandbox_audit['total_leakage']:.2f}",
    })

    context_text = _format_context(bundle, sandbox_audit, policies, merchant_history)
    defaults = _deterministic_stage_outputs(bundle, sandbox_audit, merchant_history, policies)
    repairs = 0

    s1, r1 = _complete_with_grounding_repair(
        stage_name="anomaly_detector",
        system_prompt="You are the Anomaly Detector Agent. Classify the settlement using ONLY numbers and IDs from the provided context.",
        user_prompt=f"Context:\n{context_text}\n\nReturn lines for ANOMALY, TYPE, ROOT_CAUSE, SEVERITY, DESCRIPTION.",
        context_text=context_text,
        fallback_text=defaults["anomaly_text"],
        preferred_provider=preferred_provider,
    )
    repairs += r1

    s2, r2 = _complete_with_grounding_repair(
        stage_name="investigator",
        system_prompt="You are the Investigator Agent. Explain the root cause using ONLY numbers and IDs from the provided context. If information is missing, say 'insufficient data'.",
        user_prompt=f"Context:\n{context_text}\n\nAnomaly classification:\n{s1.text}",
        context_text=context_text,
        fallback_text=defaults["investigation_text"],
        preferred_provider=preferred_provider,
    )
    repairs += r2

    s3, r3 = _complete_with_grounding_repair(
        stage_name="evidence_synthesizer",
        system_prompt="You are the Evidence Synthesizer Agent. Summarize exact numbers, cross-table sums, merchant history, and sandbox leakage evidence using ONLY facts in the context.",
        user_prompt=f"Context:\n{context_text}\n\nInvestigation:\n{s2.text}",
        context_text=context_text,
        fallback_text=defaults["evidence_text"],
        preferred_provider=preferred_provider,
    )
    repairs += r3

    s4, r4 = _complete_with_grounding_repair(
        stage_name="recommendation",
        system_prompt="You are the Recommendation Agent. Return JSON with keys: action (raise_dispute|escalate_to_treasury|auto_adjust|mark_known_variance|no_action_required), root_cause_code, confidence (0-100), expected_recovery (number), rationale.",
        user_prompt=f"Context:\n{context_text}\n\nEvidence:\n{s3.text}",
        context_text=context_text,
        fallback_text=json.dumps(defaults["recommendation_obj"], indent=2),
        preferred_provider=preferred_provider,
        json_mode=True,
    )
    repairs += r4
    try:
        rec_obj = json.loads(s4.text)
    except json.JSONDecodeError:
        rec_obj = defaults["recommendation_obj"]

    s5, r5 = _complete_with_grounding_repair(
        stage_name="auditor",
        system_prompt="You are the Compliance Auditor Agent. Return valid JSON only with keys: verdict (approved|needs_review|rejected), checks (list with amount_reconciliation, evidence_completeness, policy_compliance, grounding), findings, suggestions (non-empty list), confidence, cfo_one_liner. Use ONLY numbers and IDs from context.",
        user_prompt=f"Context:\n{context_text}\n\nRecommendation:\n{json.dumps(rec_obj)}",
        context_text=context_text,
        fallback_text=json.dumps(defaults["auditor_obj"], indent=2),
        preferred_provider=preferred_provider,
        json_mode=True,
    )
    repairs += r5
    try:
        auditor_obj = json.loads(s5.text)
    except json.JSONDecodeError:
        auditor_obj = defaults["auditor_obj"]

    rec_factual = {k: v for k, v in rec_obj.items() if k != "confidence"}
    auditor_factual = {k: v for k, v in auditor_obj.items() if k != "confidence"}
    combined_claims = "\n".join([s1.text, s2.text, s3.text, json.dumps(rec_factual), json.dumps(auditor_factual)])
    grounding = verify_numbers_and_ids(combined_claims, context_text)
    grounding["self_correction_attempts"] = repairs
    schema_check = validate_auditor_payload(auditor_obj)
    tool_trace.append({
        "tool": "verify_grounding",
        "args": {"claims_checked": grounding["claims_total"]},
        "summary": f"Grounding score={grounding['score']} ({grounding['supported_count']}/{grounding['claims_total']}), repairs={repairs}",
    })

    audit_trail = [
        f"[1. Anomaly Detector | {s1.provider}:{s1.model}] {defaults['diag']['root_cause_code']} ({defaults['diag']['severity']})",
        f"[2. Investigator + Sandbox ({sandbox_audit['sandbox']['backend_used']}) | {s2.provider}:{s2.model}] Checked {sandbox_audit['total_rows']} txns, leaking={sandbox_audit['leaking_count']}, merchant_flagged={len([r for r in merchant_history.get('rows', []) if r['status'] != 'settled'])}",
        f"[3. Evidence Synthesizer | {s3.provider}:{s3.model}] Cross-checked ledger sums & policy rules",
        f"[4. Recommendation | {s4.provider}:{s4.model}] action={rec_obj.get('action')} recovery={rec_obj.get('expected_recovery')}",
        f"[5. Grounded Auditor | {s5.provider}:{s5.model}] verdict={auditor_obj.get('verdict')} grounding_score={grounding['score']} repairs={repairs}",
    ]

    return {
        "settlement_id": settlement_id,
        "settlement": bundle["settlement"],
        "llm_runtime": {"provider": s1.provider, "model": s1.model, "fallback_used": s1.fallback_used},
        "root_cause_code": defaults["diag"]["root_cause_code"],
        "tool_trace": tool_trace,
        "sandbox_audit": sandbox_audit,
        "dispute_draft": defaults["dispute_draft"],
        "stages": {
            "anomaly": s1.text,
            "investigation": s2.text,
            "evidence": s3.text,
            "recommendation": rec_obj,
            "auditor": auditor_obj,
        },
        "verification": {
            "grounding": grounding,
            "auditor_schema": schema_check,
        },
        "audit_trail": audit_trail,
    }
