from dataclasses import asdict, dataclass
import re
from unicodedata import category

from evidence_harness.legal.citation_policy import CONFLICT_RULES, FORMAL_KINDS, https_url, known_anchor
from evidence_harness.legal.citations import parse_date
from evidence_harness.core.contracts import HarnessError, get_array, get_object, get_text, require
from evidence_harness.legal.legal_egress import identity_text
from evidence_harness.legal.legal_references import EGRESS_DENIED, SOURCE_FAILURES
from evidence_harness.verification.procedure_review import (
    APPEAL_PRIVATE_KINDS, ARBITRATION_PRIVATE_KINDS, FIRST_INSTANCE_PRIVATE_KINDS, select_profile,
)
from evidence_harness.core.service_contracts import fields, require_snapshot_fragment, reviewed_request, snapshot_ref
from evidence_harness.runtime.skill_runtime import skill_handler
from evidence_harness.verification.verified_facts import verified_fact
from evidence_harness.verify import _ReviewedRun


REVIEW_IDS = "review_check_ids"
CODE = "INVALID_DIRECTION_REVIEW_PROFILE"
LEGAL_HEADING = re.compile(r"(?m)^[ \t]*(?:法律引证|法条引用|案例引证)[：:][ \t]*")


@dataclass
class DirectionReview:
    runner: _ReviewedRun
    context: object
    issues: dict
    owners: dict
    selected_rules: dict
    fragment_start: int
    spans: tuple
    procedural: dict
    private_numbers: frozenset

    def result(self, scheduled=None, procedure=None):
        procedure_checks = [check for group in self.procedural.values() for check in group["checks"]]
        result = skill_handler("harness-verify-evidence", "reviewed")(self.runner, procedure_checks)
        for check in result["checks"]:
            check["issue_id"] = self.owners[check["check_id"]]
            for anchor in check["anchors"]:
                document = anchor["codepoints"]
                anchor["fragment"] = document | {"start": document["start"] - self.fragment_start,
                                                 "end": document["end"] - self.fragment_start}
        issues = []
        status = result["status"]
        profile_facts = self.context.profile_section("facts") or {}
        for key, issue in self.issues.items():
            facts = {}
            for fact_id in issue["fact_ids"]:
                definition = profile_facts.get(fact_id)
                if not isinstance(definition, dict) or self.owners.get(definition.get("check_id")) != key:
                    facts[fact_id] = {"fact_id": fact_id, "status": "CHECK_NOT_SELECTED"}
                else:
                    facts[fact_id] = verified_fact(self.context, result, fact_id)
            checks = [check for check in result["checks"] if check["issue_id"] == key]
            scoped_result = result | {"checks": checks}
            issue_result = {"issue_id": key, "title": issue["title"],
                            "check_ids": [check["check_id"] for check in checks], "facts": facts,
                            "citation_ids": [], "citation_display_order": []}
            rules = list(dict.fromkeys(rule for check in checks for rule in self.selected_rules[check["check_id"]]))
            if rules:
                evaluated = [self.applicability(rule_id, scoped_result, scheduled) for rule_id in rules]
                issue_result["applicability"] = evaluated
                if any(review["status"] == "INCOMPLETE" for review in evaluated):
                    status = "INCOMPLETE"
                elif status == "COMPLETE" and any(review["status"] != "REVIEWED_RULE_MATCH" for review in evaluated):
                    status = "REVIEW_REQUIRED"
            if issue["argument_id"] is not None:
                try:
                    reasoning = skill_handler("harness-review-legal-elements", "reasoning")(
                        self.context, issue["argument_id"], scoped_result, issue_result.get("applicability", []), procedure)
                except HarnessError as error:
                    reasoning = {"status": "REVIEW_REQUIRED", "reasons": [error.code]}
                issue_result["reasoning"] = reasoning
                if status == "COMPLETE" and reasoning["status"] != "COMPLETE":
                    status = "REVIEW_REQUIRED"
            if issue["case_search"]:
                try:
                    cases = skill_handler("harness-compare-related-cases", "comparison")(
                        self.context, key, scoped_result, issue_result.get("applicability", []), scheduled,
                        locally_held_numbers=self.private_numbers)
                except HarnessError as error:
                    cases = {"status": "REVIEW_REQUIRED", "search_status": error.code, "directions": {}, "relations": []}
                issue_result["case_comparison"] = cases
                if cases["status"] == "INCOMPLETE":
                    status = "INCOMPLETE"
                elif status == "COMPLETE" and cases["status"] != "COMPLETE":
                    status = "REVIEW_REQUIRED"
            issues.append(issue_result)
        if status == "COMPLETE" and not all(check["all_necessary_supported"] for check in result["checks"]):
            status = "REVIEW_REQUIRED"
        if status == "COMPLETE" and any(group["status"] == "REVIEW_REQUIRED" for group in self.procedural.values()):
            status = "REVIEW_REQUIRED"
        return {"status": status, "checks": result["checks"], "issues": issues, "diagnostics": result["issues"],
                **self.procedural}

    def link_citations(self, result, legal):
        for issue in result["issues"]:
            anchors = self.issues[issue["issue_id"]]["citation_anchors"]
            linked = [item["citation_id"] for item in legal["items"] if item["anchor"]["quote"] in anchors]
            display = legal.get("citation_policy", {}).get("display_order", linked)
            issue["citation_ids"] = linked
            issue["citation_display_order"] = [citation_id for citation_id in display if citation_id in linked]

    def applicability(self, rule_id, scoped_result, scheduled):
        statute_review = skill_handler("harness-verify-statute-citation", "citation")

        def verify_citation(value):
            if self.context.legal_sources is None:
                return statute_review(self.context, value)
            require(self.context.egress.statutes, EGRESS_DENIED)
            day = parse_date(value["event_date"], CODE)
            task = scheduled.query("statute", value["name"], value["provision"], value["version"], day)
            return statute_review(self.context, value, source_task=task)

        try:
            ruling = skill_handler("harness-verify-statute-citation", "applicability")(
                self.context, rule_id, scoped_result, verify_citation=verify_citation, evidence_bound_dates=True)
        except HarnessError as error:
            return {"rule_id": rule_id, "status": "INCOMPLETE", "reason": error.code}
        for key in ("citation", "transition_authority"):
            source_status = ruling.get(key, {}).get("source_status")
            if source_status in SOURCE_FAILURES:
                return ruling | {"status": "INCOMPLETE", "reason": source_status}
        return ruling


def scoped_ids(value, code, limit):
    values = [get_text(key, code, 160) for key in get_array(value, code, limit)]
    require(len(values) == len(set(values)), code)
    return values


def bind_review(context, authority, verifier, clock_run, data, fragment, evidence, procedure, *, start=None, explicit_anchor=False):
    if REVIEW_IDS not in data:
        return None
    ids = scoped_ids(data[REVIEW_IDS], "INVALID_REVIEW_CHECK_IDS", 10)
    require(bool(ids), "INVALID_REVIEW_CHECK_IDS")
    raw = context.profile_section("direction_review")
    require(raw is not None, "REVIEW_CHECK_NOT_AVAILABLE")
    profile = fields(raw, CODE, ("approved", "snapshot", "checks", "issues"), ("conflicts",))
    require(profile["approved"] is True and snapshot_ref(profile["snapshot"], CODE) == authority.snapshot,
            "REVIEW_SCOPE_MISMATCH")
    entries = get_object(profile["checks"], CODE)
    definitions = get_object(profile["issues"], CODE)
    conflict_rules(profile, definitions)
    checks, owners, issues, selected_rules = [], {}, {}, {}
    for key in ids:
        require(key in entries, "REVIEW_CHECK_NOT_AVAILABLE")
        check = fields(entries[key], CODE, ("issue_id", "statement", "anchors", "requirements"), ("rule_ids",))
        owner = get_text(check["issue_id"], CODE, 160)
        require(owner in definitions, CODE)
        meta = fields(definitions[owner], CODE, ("title",),
                      ("fact_ids", "rule_ids", "argument_id", "case_search", "citation_anchors"))
        case_search = meta.get("case_search", False)
        require(type(case_search) is bool, CODE)
        issues[owner] = {"title": get_text(meta["title"], CODE, 500),
                         "fact_ids": scoped_ids(meta.get("fact_ids", []), CODE, 30),
                         "argument_id": get_text(meta["argument_id"], CODE, 160) if "argument_id" in meta else None,
                         "case_search": case_search,
                         "citation_anchors": {known_anchor(authority, value)
                                              for value in get_array(meta.get("citation_anchors", []), CODE, 12)}}
        owners[key] = owner
        approved_rules = scoped_ids(meta.get("rule_ids", []), CODE, 5)
        selected_rules[key] = scoped_ids(check.get("rule_ids", approved_rules), CODE, 5)
        require(set(selected_rules[key]) <= set(approved_rules), CODE)
        checks.append({field: check[field] for field in ("statement", "anchors", "requirements")} | {"check_id": key})
    request = reviewed_request({"schema_version": 1, "snapshot": asdict(authority.snapshot),
                                "checks": checks,
                                "initial_evidence_ids": [item.evidence_id for item in evidence]})
    runner = _ReviewedRun(verifier, request, authority, parent=clock_run)
    runner.validate()
    if start is None:
        start = require_snapshot_fragment(authority, fragment)
    stop = start + len(fragment)
    spans = []
    for anchors in runner.anchors.values():
        for anchor in anchors:
            source = anchor["codepoints"]
            left, right = source["start"], source["end"]
            require(start <= left < right <= stop, "REVIEW_ANCHOR_OUTSIDE_FRAGMENT")
            if not explicit_anchor:
                require(authority.text.find(source["quote"]) == left
                        and authority.text.find(source["quote"], left + 1) < 0, "AMBIGUOUS_REVIEW_ANCHOR")
            spans.append((left - start, right - start))
    procedural, private_numbers = {}, frozenset()
    if procedure == {"track": "litigation", "stage": "first_instance"}:
        filing = select_profile(context, "first_instance", ids, ())
        if filing is not None:
            anchor_by_check = {key: runner.anchors[key][0]["codepoints"] for key in filing["checks"]}
            procedural["first_instance"] = skill_handler("harness-verify-document-consistency", "first_instance")(
                authority, {item.evidence_id: item for item in evidence}, filing, anchor_by_check)
            runner.private_documents |= {key for key, item in authority.materials.items()
                                        if item.kind in FIRST_INSTANCE_PRIVATE_KINDS}
    elif procedure == {"track": "litigation", "stage": "second_instance"}:
        appeal = select_profile(context, "appeal_comparison", ids, ("original_number", "decision"))
        if appeal is not None:
            anchor_by_check = {key: runner.anchors[key][0]["codepoints"] for key in appeal["checks"]}
            procedural["appeal_comparison"] = skill_handler("harness-verify-document-consistency", "appeal")(
                authority, {item.evidence_id: item for item in evidence}, appeal, anchor_by_check)
            runner.private_documents |= {key for key, item in authority.materials.items() if item.kind in APPEAL_PRIVATE_KINDS}
            private_numbers = frozenset({identity_text(appeal["original_number"])})
    elif procedure == {"track": "arbitration", "stage": "final_award"}:
        arbitration = select_profile(context, "arbitration", ids, ("agreements", "rules"))
        if arbitration is not None:
            anchor_by_check = {key: runner.anchors[key][0]["codepoints"] for key in arbitration["checks"]}
            procedural["arbitration"] = skill_handler("harness-verify-document-consistency", "arbitration")(
                authority, {item.evidence_id: item for item in evidence}, arbitration, anchor_by_check)
            runner.private_documents |= {key for key, item in authority.materials.items()
                                        if item.kind in ARBITRATION_PRIVATE_KINDS}
    return DirectionReview(runner, context, issues, owners, selected_rules, start, tuple(spans),
                           procedural, private_numbers)


def has_unchecked_text(fragment, spans, references):
    covered = {index for left, right in spans for index in range(left, right)}
    citation_starts = {reference.start for reference in references}
    for heading in LEGAL_HEADING.finditer(fragment):
        if heading.end() in citation_starts:
            covered.update(range(heading.start(), heading.end()))
    return any(index not in covered and not char.isspace() and not category(char).startswith("P")
               for index, char in enumerate(fragment))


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


def coverage_status(statuses):
    values = set(statuses)
    return next((status for status in ("INCOMPLETE", "REVIEW_REQUIRED", "COMPLETE") if status in values),
                "NOT_REQUESTED")


def annotate_coverage(result):
    review = result.get("review")
    if review is None:
        return
    fact_states = [
        "INCOMPLETE" if any(not row["assessment_complete"] for row in check["sources"]) else
        "COMPLETE" if check["all_necessary_supported"] else "REVIEW_REQUIRED"
        for check in review["checks"]
    ]
    evidence = result["evidence"]
    if evidence["run_status"] == "INCOMPLETE" or evidence["summary"]["status"] == "REVIEW_REQUIRED":
        fact_states.append(evidence["summary"]["status"])
    explicit = result["legal_references"]
    statutes = [item for item in explicit["items"] if item["kind"] == "statute"]
    cases = [item for item in explicit["items"] if item["kind"] == "case"]
    issues = review["issues"]
    law_states = [coverage_status(item["status"] if item["status"] != "SOURCE_LINKED" else "COMPLETE"
                                  for item in statutes)]
    law_states.extend("COMPLETE" if row["status"] == "REVIEWED_RULE_MATCH" else
                      "INCOMPLETE" if row["status"] == "INCOMPLETE" else "REVIEW_REQUIRED"
                      for issue in issues for row in issue.get("applicability", ()))
    if any(conflict["status"] == "REVIEW_REQUIRED" for issue in issues for conflict in issue.get("conflicts", ())):
        law_states.append("REVIEW_REQUIRED")
    policy_rows = {item["citation_id"]: item["status"] for item in explicit.get("citation_policy", {}).get("items", ())}
    law_states.extend(policy_rows.get(item["citation_id"]) for item in statutes)
    case_states = [issue["case_comparison"]["status"] for issue in issues if "case_comparison" in issue]
    # 精确案号核对与按争点比较各自记录，定位到来源不代表已经比较案情。
    explicit_case_status = coverage_status(item["status"] if item["status"] != "SOURCE_LINKED" else "COMPLETE"
                                           for item in cases)
    if any(row["code"] == "LEGAL_REFERENCE_LIMIT" for row in explicit["issues"]):
        law_states.append("INCOMPLETE")
        explicit_case_status = "INCOMPLETE"
    review["coverage"] = {
        "facts": {"status": coverage_status(fact_states), "reviewed_checks": len(review["checks"])},
        "statutes": {"status": coverage_status(law_states), "explicit_references": len(statutes)},
        "reasoning": {"status": coverage_status(issue["reasoning"]["status"] for issue in issues if "reasoning" in issue)},
        "cases": {"status": coverage_status(case_states), "explicit_reference_status": explicit_case_status,
                  "explicit_references": len(cases)},
    }
