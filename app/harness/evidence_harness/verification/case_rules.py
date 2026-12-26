"""在已回查的全案事实、已批准规则及同一轮法源结果上执行跨片段核验。"""

from evidence_harness.core.contracts import HarnessError, get_array, get_object, get_text, require
from evidence_harness.core.service_contracts import fields, snapshot_ref
from evidence_harness.runtime.skill_runtime import invoke_skill, skill_run
from importlib import import_module

_issues = import_module("..skills.harness-review-legal-elements.scripts.case_issues", __package__)
issue_context = _issues.issue_context


_deadlines = import_module("..skills.harness-recalculate-deadline.scripts.case_inputs", __package__)
_amounts = import_module("..skills.harness-recalculate-amount.scripts.case_inputs", __package__)
CALCULATIONS = {**_deadlines.CALCULATIONS, **_amounts.CALCULATIONS}
PROCEDURES = _issues.PROCEDURES
CODE = "INVALID_CASE_CALCULATION_PROFILE"


def current_facts(context, report):
    blocked = set(invoke_skill("F4", "prerequisites", report["events"]))
    if report["status"] == "INVALID":
        return {}
    definitions = context.profile_section("facts") or {}
    return {row["fact_id"]: definitions[row["fact_id"]] for row in report["facts"]
            if row["status"] == "VERIFIED" and row["check_id"] not in blocked}


def issue_results(context, checks, report, facts, evidence, procedure, legal_results):
    return invoke_skill("S6", "issues", context, checks, report, facts, evidence, procedure, legal_results)


def calculation_result(context, item, definition, checks, facts, evidence, report, procedure):
    raw = fields(definition, CODE, ("kind", "issue_id", "target_check_id", "required_check_ids", "input_facts"))
    kind = get_text(raw["kind"], CODE, 60)
    require(kind in CALCULATIONS, "CASE_CALCULATION_NOT_COVERED")
    skill, _, slots = CALCULATIONS[kind]
    issue, target = (get_text(raw[key], CODE, 160) for key in ("issue_id", "target_check_id"))
    needed = [get_text(key, CODE, 160) for key in get_array(raw["required_check_ids"], CODE, 50)]
    require(needed and len(needed) == len(set(needed)), CODE)
    require(report["status"] != "INVALID", "CASE_FACTS_INVALID")
    direction = context.profile_section("direction_review") or {}
    definitions = direction.get("checks", {})
    require(issue in direction.get("issues", {}) and all(definitions.get(key, {}).get("issue_id") == issue for key in [target, *needed]), "CALCULATION_ISSUE_SCOPE_MISMATCH")
    blocked = set(invoke_skill("F4", "prerequisites", report["events"]))
    require(all(key in checks and checks[key]["all_necessary_supported"] and key not in blocked for key in needed), "CALCULATION_SOURCE_PREREQUISITES_REQUIRED")
    require(target in checks and len(checks[target]["anchors"]) == 1, "CALCULATION_TARGET_REQUIRED")
    anchor = checks[target]["anchors"][0]["codepoints"]
    values = fields(raw["input_facts"], CODE, slots)
    inputs = {}
    for slot, fact_id in values.items():
        get_text(fact_id, CODE, 160)
        fact = facts.get(fact_id)
        require(fact is not None and fact["check_id"] in needed, "CALCULATION_FACT_PREREQUISITES_REQUIRED")
        value = fact["value"]
        if slot == "cutoff":
            date = invoke_skill("F3", "field", "date", value)
            require(date is not None and date["precision"] == "DAY", "CALCULATION_DATE_UNCONFIRMED")
            value = date["value"]
        inputs[slot] = value
    refs = invoke_skill("F5", "support", checks, needed)
    sources = {}
    for ref in refs:
        verified = invoke_skill("F9", "verify", context.authority, evidence, ref)
        require(verified is not None, "CALCULATION_SOURCE_PREREQUISITES_REQUIRED")
        sources[ref["evidence_id"]] = verified[0]
    outcome = invoke_skill(skill, "calculate", context, kind, procedure, anchor, list(sources.values()), inputs)
    require(outcome is not None, "CALCULATION_TARGET_TYPE_MISMATCH")
    return {"calculation_id": item, "kind": kind, "issue_id": issue, "target_check_id": target, "check_ids": needed,
            "fact_ids": sorted(values.values()), "anchor": anchor, "status": outcome["verdict"], "reason": outcome["reason"],
            "references": outcome["references"], **outcome.get("calculation", {})}


def calculation_results(context, checks, report, facts, evidence, procedure):
    configured = context.profile_section("case_calculations")
    if configured is None:
        return []
    try:
        raw = fields(configured, CODE, ("approved", "snapshot", "checks"))
        definitions = get_object(raw["checks"], CODE)
        require(raw["approved"] is True and snapshot_ref(raw["snapshot"], CODE) == context.authority.snapshot, "CALCULATION_SCOPE_MISMATCH")
    except HarnessError as error:
        return [{"status": "INDETERMINATE", "reason": error.code,
                 "calculation_id": key} for key in sorted(configured.get("checks", {}))] or [{"status": "INDETERMINATE", "reason": error.code}]
    rows = []
    for key, definition in sorted(definitions.items()):
        try:
            rows.append(calculation_result(context, key, definition, checks, facts, evidence, report, procedure))
        except (HarnessError, KeyError, TypeError, ValueError, OverflowError) as error:
            rows.append({"calculation_id": key, "status": "INDETERMINATE", "reason": error.code if isinstance(error, HarnessError) else CODE})
    return rows


@skill_run
def review_case_rules(context, report, checks, evidence, procedure, legal_results):
    try:
        facts = current_facts(context, report)
    except (HarnessError, KeyError, TypeError):
        facts = {}
    try:
        report["issues"] = issue_results(context, checks, report, facts, evidence, procedure, legal_results)
    except (HarnessError, KeyError, TypeError, ValueError) as error:
        report["issues"] = [{"status": "REVIEW_REQUIRED", "reason": error.code if isinstance(error, HarnessError) else "INVALID_CASE_ISSUES"}]
    try:
        report["calculations"] = calculation_results(context, checks, report, facts, evidence, procedure)
    except (HarnessError, KeyError, TypeError, ValueError) as error:
        report["calculations"] = [{"status": "INDETERMINATE", "reason": error.code if isinstance(error, HarnessError) else CODE}]
    conflicts = invoke_skill("S6", "reconcile", report, checks)
    if conflicts:
        report["professional_conflicts"] = conflicts
    if report["status"] == "COMPLETE" and (conflicts or any(row["status"] != "COMPLETE" for row in report["issues"]) or
                                           any(row["status"] != "SUPPORTED" for row in report["calculations"])):
        report["status"] = "PARTIAL"
    return report
