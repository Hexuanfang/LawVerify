"""在已回查的全案事实、已批准规则及同一轮法源结果上执行跨片段核验。"""

from evidence_harness.core.contracts import HarnessError, get_array, get_object, get_text, require
from evidence_harness.core.service_contracts import fields, snapshot_ref
from evidence_harness.runtime.skill_runtime import skill_handler
from .case_fields import normalize_date
from .case_legal import reused_citation
from .direction_review import shared_conflicts
from .procedure_review import select_profile
from .review_services import ReviewServices


CALCULATIONS = {"sale_balance": ("harness-recalculate-amount", "sale", ("number", "buyer", "cutoff")),
                "loan_balance": ("harness-recalculate-amount", "loan", ("number", "borrower", "cutoff")),
                "loan_interest": ("harness-recalculate-amount", "loan", ("number", "borrower", "cutoff")),
                "appeal_deadline": ("harness-recalculate-deadline", "appeal", ("case_number", "appellant"))}
PROCEDURES = {"first_instance": ("first_instance", "first_instance", ()),
              "second_instance": ("appeal_comparison", "appeal", ("original_number", "decision")),
              "final_award": ("arbitration", "arbitration", ("agreements", "rules"))}
CODE = "INVALID_CASE_CALCULATION_PROFILE"


def current_facts(context, report):
    blocked = {key for event in report["events"] if event["status"] != "VERIFIED" for key in event["check_ids"]}
    if report["status"] == "INVALID":
        return {}
    definitions = context.profile_section("facts") or {}
    return {row["fact_id"]: definitions[row["fact_id"]] for row in report["facts"]
            if row["status"] == "VERIFIED" and row["check_id"] not in blocked}


def issue_context(context, facts, issue_id):
    checks = context.profile_section("direction_review").get("checks", {})
    selected = {key: fact for key, fact in facts.items() if checks.get(fact["check_id"], {}).get("issue_id") == issue_id}
    return ReviewServices(context.authority, context.catalog, context.profile | {"facts": selected})


def issue_results(context, checks, report, facts, evidence, procedure, legal_results):
    direction = context.profile_section("direction_review") or {}
    if direction.get("approved") is not True or snapshot_ref(direction.get("snapshot"), "REVIEW_SCOPE_MISMATCH") != context.authority.snapshot:
        return []
    definitions = get_object(direction["checks"], "INVALID_DIRECTION_REVIEW_PROFILE")
    rows = []
    blocked = {key for event in report["events"] if event["status"] != "VERIFIED" for key in event["check_ids"]}
    for key, issue in sorted(direction["issues"].items()):
        check_ids = sorted(item_id for item_id, value in definitions.items() if value["issue_id"] == key)
        if not check_ids:
            continue
        fact_ids = sorted(set(issue.get("fact_ids", [])))
        scoped = issue_context(context, facts, key)
        scope = {"checks": [checks[item] for item in check_ids if item in checks]}
        reasons = []
        if any(item not in checks or not checks[item]["all_necessary_supported"] or item in blocked for item in check_ids):
            reasons.append("ISSUE_CHECK_PREREQUISITES_REQUIRED")
        if any(fact not in scoped.profile["facts"] for fact in fact_ids):
            reasons.append("ISSUE_FACT_PREREQUISITES_REQUIRED")
        if report["status"] == "INVALID":
            reasons.append("CASE_FACTS_INVALID")
        result = {"issue_id": key, "check_ids": check_ids, "fact_ids": fact_ids, "status": "REVIEW_REQUIRED", "reasons": reasons}
        approved_rules = set(issue.get("rule_ids", []))
        rule_ids = sorted({rule for item_id in check_ids for rule in definitions[item_id].get("rule_ids", approved_rules)})
        applications = []
        for rule in rule_ids:
            if rule not in approved_rules or report["status"] == "INVALID":
                applications.append({"rule_id": rule, "status": "RULE_NOT_APPROVED"})
                continue
            try:
                applications.append(skill_handler("harness-verify-statute-citation", "applicability")(
                    scoped, rule, scope, evidence_bound_dates=True,
                    verify_citation=lambda value: reused_citation(scoped, legal_results, value)))
            except (HarnessError, KeyError, TypeError, ValueError) as error:
                applications.append({"rule_id": rule, "status": "INCOMPLETE", "reason": error.code if isinstance(error, HarnessError) else "RULE_INPUT_INVALID"})
        if applications:
            result["applicability"] = applications
            if any(row["status"] != "REVIEWED_RULE_MATCH" for row in applications):
                reasons.append("ISSUE_RULE_PREREQUISITES_REQUIRED")
        if issue.get("argument_id"):
            try:
                result["reasoning"] = skill_handler("harness-review-legal-elements", "reasoning")(
                    scoped, issue["argument_id"], scope, applications, procedure)
            except (HarnessError, KeyError, TypeError, ValueError) as error:
                result["reasoning"] = {"status": "REVIEW_REQUIRED", "reasons": [error.code if isinstance(error, HarnessError) else "ARGUMENT_INPUT_INVALID"]}
            if result["reasoning"]["status"] != "COMPLETE":
                reasons.append("ISSUE_REASONING_REQUIRED")
        section, action, required = PROCEDURES[procedure["stage"]]
        try:
            selected = select_profile(scoped, section, check_ids, required)
            if selected is not None:
                available = {item: checks[item]["anchors"][0]["codepoints"] for item in selected["checks"] if item in checks}
                missing = sorted(set(selected["checks"]) - available.keys())
                selected = selected | {"checks": {item: value for item, value in selected["checks"].items() if item in available}}
                procedure_result = skill_handler("harness-verify-document-consistency", action)(context.authority, evidence, selected, available)
                if missing:
                    procedure_result["status"] = "REVIEW_REQUIRED"
                    procedure_result["missing_check_ids"] = missing
                result["procedure_review"] = procedure_result
                if procedure_result["status"] != "COMPLETE":
                    reasons.append("PROCEDURE_PREREQUISITES_REQUIRED")
        except (HarnessError, KeyError, TypeError, ValueError, OverflowError) as error:
            result["procedure_review"] = {"status": "REVIEW_REQUIRED", "reason": error.code if isinstance(error, HarnessError) else "INVALID_PROCEDURE_REVIEW"}
            reasons.append("PROCEDURE_PREREQUISITES_REQUIRED")
        result["status"] = "REVIEW_REQUIRED" if reasons else "COMPLETE"
        rows.append(result)
    if rows:
        grouped = {"review": {"issues": rows, "status": "COMPLETE"}, "conclusion": {"status": "ALL_CHECKED_SUPPORTED"}}
        shared_conflicts(context, [grouped])
        for row in rows:
            if any(item["status"] == "REVIEW_REQUIRED" for item in row.get("conflicts", [])):
                row["status"] = "REVIEW_REQUIRED"
                row["reasons"].append("CROSS_BATCH_RULE_CONFLICT")
    return rows


def calculation_result(context, item, definition, checks, facts, evidence, report, procedure):
    raw = fields(definition, CODE, ("kind", "issue_id", "target_check_id", "required_check_ids", "input_facts"))
    kind = get_text(raw["kind"], CODE, 60)
    require(kind in CALCULATIONS, "CASE_CALCULATION_NOT_COVERED")
    skill, action, slots = CALCULATIONS[kind]
    issue, target = (get_text(raw[key], CODE, 160) for key in ("issue_id", "target_check_id"))
    needed = [get_text(key, CODE, 160) for key in get_array(raw["required_check_ids"], CODE, 50)]
    require(needed and len(needed) == len(set(needed)), CODE)
    require(report["status"] != "INVALID", "CASE_FACTS_INVALID")
    direction = context.profile_section("direction_review") or {}
    definitions = direction.get("checks", {})
    require(issue in direction.get("issues", {}) and all(definitions.get(key, {}).get("issue_id") == issue for key in [target, *needed]), "CALCULATION_ISSUE_SCOPE_MISMATCH")
    blocked = {key for event in report["events"] if event["status"] != "VERIFIED" for key in event["check_ids"]}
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
            date = normalize_date(value)
            require(date is not None and date["precision"] == "DAY", "CALCULATION_DATE_UNCONFIRMED")
            value = date["value"]
        inputs[slot] = value
    sources = {}
    for key in needed:
        for source in checks[key]["sources"]:
            if source["assessment_complete"] and source["verdict"] == "SUPPORTED":
                for ref in source["references"]:
                    if ref["relation"] == "SUPPORT":
                        sources[ref["evidence_id"]] = evidence[ref["evidence_id"]]
    # 目标类型必须与配置匹配，避免用借款余额目标套用利息公式。
    quote = anchor["quote"]
    target_labels = {"sale_balance": "货款余额", "loan_balance": "借款本金余额", "loan_interest": "利息合计", "appeal_deadline": "上诉期限"}
    require(quote.lstrip().startswith(target_labels[kind]), "CALCULATION_TARGET_TYPE_MISMATCH")
    args = (context, procedure, quote, list(sources.values())) if kind == "appeal_deadline" else (context, quote, list(sources.values()))
    outcome = skill_handler(skill, action)(*args, fragment_start=anchor["start"], bound_fields=inputs, detailed=True)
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
    if report["status"] == "COMPLETE" and (any(row["status"] != "COMPLETE" for row in report["issues"]) or
                                           any(row["status"] != "SUPPORTED" for row in report["calculations"])):
        report["status"] = "PARTIAL"
    return report
