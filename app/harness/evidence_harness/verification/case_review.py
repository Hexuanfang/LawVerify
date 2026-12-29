"""全案事实聚合。仅消费同一受信快照的已执行片段和已回查来源。"""

from importlib import import_module
from dataclasses import asdict

from evidence_harness.core.contracts import HarnessError, require
from ..runtime.skill_runtime import invoke_skill

_statements = import_module("..skills.harness-verify-evidence.scripts.case_statements", __package__)
statement_role, reference_rows = _statements.statement_role, _statements.reference_rows
case_facts, collect_statements = _statements.case_facts, _statements.collect_statements


_events = import_module("evidence_harness.skills.harness-event-identification.scripts.events")
CODE = _events.CODE
review_events = _events.review_events
fingerprint = _events.fingerprint


def collect_checks(context, receipt, mapping, spans, evidence):
    return invoke_skill("F9", "checks", context, receipt, mapping, spans, evidence)


def verify_payment_request(check, clauses):
    """独立核对诉请原文与完整条款，保留模型原判。合同效力、履行及欠付须另行核对。"""
    sources = check["sources"]
    if len(sources) != 1 or len(check["anchors"]) != 1:
        return check
    source = sources[0]
    refs = source["references"]
    if (not source["necessary"] or not source["assessment_complete"] or source.get("error")
            or source["verdict"] != "PARTIAL" or len(refs) != 1 or source["scope"].get("period")):
        return check
    ref = refs[0]
    title = clauses.get(ref["evidence_id"])
    if (not title or ref["relation"] != "SUPPORT" or ref["start"] != 0
            or check["anchors"][0]["codepoints"]["quote"] != "请求" + ref["quote"]
            or "支付货款" not in ref["quote"] or not ref["quote"].endswith("元")):
        return check
    proof = {"kind": "EXACT_PAYMENT_REQUEST", "title": title, "evidence_id": ref["evidence_id"]}
    return {**check, "all_necessary_supported": True, "independent_proof": proof}


def aggregate_case(context, receipt, mapping, spans, evidence, structures, draft, *, payment_clauses=None):
    snapshot = asdict(context.authority.snapshot)
    require(receipt["snapshot"] == snapshot and receipt["scope"]["case_id"] == snapshot["case_id"]
            and receipt["scope"]["snapshot_id"] == snapshot["snapshot_id"], "CASE_SCOPE_MISMATCH")
    # 对重复回包做幂等处理，互相冲突的同一片段不能取最后一项覆盖。
    by_fragment, conflicting = {}, set()
    for row in receipt["items"]:
        key = row["fragment_id"]
        span = spans.get(key)
        if span and context.authority.text[span["start"]:span["end"]] != row["text"]:
            conflicting.add(key)
        if key in by_fragment and by_fragment[key] != row:
            conflicting.add(key)
        by_fragment[key] = row
    normalized_receipt = receipt | {"items": [by_fragment[key] for key in sorted(by_fragment) if key not in conflicting]}
    checks, limits = collect_checks(context, normalized_receipt, mapping, spans, evidence)
    if payment_clauses:
        for key, check in checks.items():
            checks[key] = verify_payment_request(check, payment_clauses)
    limits.extend({"fragment_id": key, "reason": "CONFLICTING_FRAGMENT_RECEIPT"} for key in sorted(conflicting))
    facts = invoke_skill("S1", "facts", context, checks)
    statements, statement_limits = invoke_skill("S1", "statements", context, normalized_receipt, mapping,
                                                spans, checks, evidence, structures, draft)
    limits.extend(statement_limits)
    for unit in receipt.get("coverage", {}).get("units", []):
        if unit.get("status") in {"NEEDS_REVIEW", "PARTIAL", "UNSUPPORTED", "UNPROCESSED"}:
            limits.append({"unit_id": unit["unit_id"], "position": unit["position"],
                           "fragment_ids": unit["fragment_ids"], "reason": unit["reason"]})
    invalid = mapping["invalid"]
    try:
        events, conflicts, event_limits = review_events(context, checks, facts, evidence, statements)
        limits.extend(event_limits)
        invalid = invalid or bool(event_limits)
    except (HarnessError, KeyError, TypeError) as error:
        events, conflicts, invalid = [], [], True
        limits.append({"reason": error.code if isinstance(error, HarnessError) else CODE})
    incomplete = (not receipt["summary"]["complete"] or receipt.get("coverage", {}).get("status") != "COMPLETE" or
                  bool(limits) or any(row["status"] != "VERIFIED" for row in statements) or
                  any(row["status"] != "VERIFIED" for row in facts.values()) or any(row["status"] != "VERIFIED" for row in events))
    return {"schema_version": 1, "status": "INVALID" if invalid else "PARTIAL" if incomplete else "COMPLETE",
            "snapshot": snapshot, "scope": receipt["scope"], "profile_sha256": fingerprint(context.profile),
            "statements": statements, "facts": list(facts.values()), "events": events, "conflicts": conflicts,
            "limitations": limits}, checks
