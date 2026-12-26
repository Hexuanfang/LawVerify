"""争点规则冲突及适用顺序。"""
from collections import defaultdict

from evidence_harness.core.contracts import get_array, get_object, get_text, require
from evidence_harness.core.service_contracts import fields
from evidence_harness.legal.citation_policy import CONFLICT_RULES, FORMAL_KINDS, https_url

CODE = "INVALID_DIRECTION_REVIEW_PROFILE"


def scoped_ids(value, code, limit):
    values = [get_text(key, code, 160) for key in get_array(value, code, limit)]
    require(len(values) == len(set(values)), code)
    return values


def conflict_rules(profile, issues):
    seen, entries = set(), []
    for row in get_array(profile.get("conflicts", []), CODE, 50):
        rule = fields(row, CODE, ("issue_id", "left_rule", "right_rule", "rule", "basis", "url"))
        issue, left, right, operation = (get_text(rule[key], CODE, 160) for key in
                                         ("issue_id", "left_rule", "right_rule", "rule"))
        configured = get_object(issues.get(issue), CODE).get("rule_ids", [])
        pair = (issue, frozenset({left, right}))
        require(pair not in seen and left != right and operation in CONFLICT_RULES
                and {left, right} <= set(scoped_ids(configured, CODE, 5)), CODE)
        seen.add(pair)
        entries.append(rule | {"basis": get_text(rule["basis"], CODE, 1500), "url": https_url(rule["url"])})
    return entries


def effective_rule(rulings):
    available = {}
    for item in rulings:
        if item["status"] != "REVIEWED_RULE_MATCH":
            continue
        citation = item["citation"]
        period = item["period"]
        key = (citation["name"], citation["provision"], citation["source"]["version"], period["first"], period["last"])
        available[key] = item
    return next(iter(available.values())) if len(available) == 1 else None


def shared_conflicts(context, results):
    grouped = {}
    for result in results:
        for issue in result.get("review", {}).get("issues", ()):
            grouped.setdefault(issue["issue_id"], []).append((result, issue))
    if not grouped:
        return
    profile = context.profile_section("direction_review")
    for rule in conflict_rules(profile, profile["issues"]):
        group = grouped.get(rule["issue_id"], ())
        left, right = rule["left_rule"], rule["right_rule"]
        pairs = [(result, issue) for result, issue in group
                 if any(row["rule_id"] in {left, right} for row in issue.get("applicability", ()))]
        if not pairs:
            continue
        evaluations = [row for _, issue in pairs for row in issue["applicability"]]
        first = effective_rule(row for row in evaluations if row["rule_id"] == left)
        second = effective_rule(row for row in evaluations if row["rule_id"] == right)
        reason = conflict_reason(context.citation_policy, rule["rule"], first, second)
        report = {**rule, "status": "REVIEW_REQUIRED" if reason else "PRIORITY_CONFIRMED",
                  **({"reason": reason} if reason else {"preferred_rule_id": left})}
        for result, issue in pairs:
            issue.setdefault("conflicts", []).append(report)
            if reason and result["review"]["status"] == "COMPLETE":
                result["review"]["status"] = "REVIEW_REQUIRED"
                if result["conclusion"]["status"] != "INCOMPLETE":
                    result["conclusion"]["status"] = "REVIEW_REQUIRED"


def conflict_reason(policy, rule, first, second):
    if not first or not second or policy is None:
        return "CONFLICT_PREREQUISITES_UNCONFIRMED"
    left_range, right_range = first["period"], second["period"]
    if max(left_range["first"], right_range["first"]) > min(left_range["last"], right_range["last"]):
        return "CONFLICT_PERIODS_DISTINCT"

    def side(ruling):
        citation = ruling["citation"]
        identity = {"name": citation["name"]}
        category = policy.category(identity)
        return ({"identity": identity, "verification": citation},
                {"category": category, "role": "BASIS_ELIGIBLE" if category in FORMAL_KINDS else "REVIEW_REQUIRED"})

    return policy.conflict_reason(rule, side(first), side(second))



def reconcile(report, checks):
    """仅比较同一批准检查的结论。事实、程序、算术和规则结果各自保留。"""
    conflicts = []
    by_target = defaultdict(list)
    issues = {item.get("issue_id"): item for item in report.get("issues", []) if item.get("issue_id")}
    for issue_id, issue in issues.items():
        for finding in issue.get("procedure_review", {}).get("checks", []):
            if finding.get("verdict") in {"CONTRADICTED", "CONFLICT"}:
                by_target[finding["check_id"]].append(("S2", finding["verdict"], finding["code"]))
        for rule in issue.get("conflicts", []):
            if rule.get("status") == "REVIEW_REQUIRED":
                conflicts.append({"issue_id": issue_id, "check_ids": sorted(issue["check_ids"]),
                                  "skills": ["S5", "S6"], "reason": "CROSS_BATCH_RULE_CONFLICT",
                                  "rule_ids": [rule["left_rule"], rule["right_rule"]]})
    for calc in report.get("calculations", []):
        if calc.get("target_check_id") and calc["status"] in {"SUPPORTED", "CONTRADICTED"}:
            skill = "S3" if calc["kind"] == "appeal_deadline" else "S4"
            by_target[calc["target_check_id"]].append((skill, calc["status"], calc["calculation_id"]))
    for target, outcomes in sorted(by_target.items()):
        check = checks.get(target)
        if not check:
            continue
        if check.get("all_necessary_supported"):
            outcomes.append(("S1", "SUPPORTED", target))
        elif any(source["verdict"] in {"CONFLICT", "CONTRADICTED"} for source in check["sources"]):
            outcomes.append(("S1", "CONTRADICTED", target))
        if not any(state == "SUPPORTED" for _, state, _ in outcomes) or not any(
                state in {"CONTRADICTED", "CONFLICT"} for _, state, _ in outcomes):
            continue
        issue_id = check.get("issue_id")
        conflicts.append({"issue_id": issue_id, "check_ids": [target], "skills": sorted({row[0] for row in outcomes}),
                          "reason": "PROFESSIONAL_VERDICT_CONFLICT",
                          "results": [{"skill": skill, "status": status, "result_id": key}
                                      for skill, status, key in sorted(outcomes)]})
        if issue_id in issues:
            issue = issues[issue_id]
            issue["status"] = "REVIEW_REQUIRED"
            if "PROFESSIONAL_VERDICT_CONFLICT" not in issue["reasons"]:
                issue["reasons"].append("PROFESSIONAL_VERDICT_CONFLICT")
    return conflicts
