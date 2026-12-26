"""全案争点与已批准事实、规则、程序检查的关联。"""
from evidence_harness.core.contracts import HarnessError, get_object
from evidence_harness.core.service_contracts import snapshot_ref
from evidence_harness.runtime.skill_runtime import invoke_skill
from evidence_harness.verification.case_legal import reused_citation
from evidence_harness.verification.procedure_review import select_profile
from evidence_harness.verification.review_services import ReviewServices

PROCEDURES = {"first_instance": ("first_instance", "first_instance", ()),
              "second_instance": ("appeal_comparison", "appeal", ("original_number", "decision")),
              "final_award": ("arbitration", "arbitration", ("agreements", "rules"))}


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
    blocked = set(invoke_skill("F4", "prerequisites", report["events"]))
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
                applications.append(invoke_skill("S5", "applicability",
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
                result["reasoning"] = invoke_skill("S6", "reasoning",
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
                procedure_result = invoke_skill("S2", action, context.authority, evidence, selected, available)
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
        invoke_skill("S6", "conflicts", context, [grouped])
        for row in rows:
            if any(item["status"] == "REVIEW_REQUIRED" for item in row.get("conflicts", [])):
                row["status"] = "REVIEW_REQUIRED"
                row["reasons"].append("CROSS_BATCH_RULE_CONFLICT")
    return rows
