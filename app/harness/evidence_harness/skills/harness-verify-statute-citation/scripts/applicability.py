import re

from evidence_harness.legal.citations import parse_date
from evidence_harness.legal.citation_policy import PUBLICATION_WINDOWS
from evidence_harness.core.contracts import HarnessError, get_array, get_text, require
from evidence_harness.core.service_contracts import fields
from evidence_harness.verification.verified_facts import verified_fact
from evidence_harness.runtime.skill_runtime import invoke_skill


VERIFIED_CITATIONS = {"VERIFIED_QUOTE", "VERIFIED_PARAPHRASE"}
CHINESE_DATE = re.compile(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日")


def _fact_date(value, *, evidence_bound):
    # 日期须先通过原文引句的核对。转换只用于时效计算，保留事实原文。
    match = CHINESE_DATE.fullmatch(value) if evidence_bound else None
    if match is not None:
        normalized = invoke_skill("F3", "field", "date", value)
        require(normalized is not None and normalized["precision"] == "DAY", "FACT_DATE_NOT_VERIFIED")
        value = normalized["value"]
    return parse_date(value, "FACT_DATE_NOT_VERIFIED")


def _conditions(raw, code):
    parsed = []
    for row in get_array(raw, code, 50):
        item = fields(row, code, ("fact_id", "equals"))
        parsed.append((get_text(item["fact_id"], code, 160), get_text(item["equals"], code, 500)))
    return parsed


def _match_window(windows, start, end, code):
    matches = []
    for raw in get_array(windows, code, 20):
        window = fields(raw, code, ("from", "until", "citation"), ("transition_authority", "version_by_date", "source_url"))
        first = parse_date(window["from"], code)
        stop = parse_date(window["until"], code)
        require(first < stop, code)
        if first <= start <= end < stop:
            matches.append(window)
    return matches


def apply_rule(context, rule_id, run, *, verify_citation=None, evidence_bound_dates=False):
    if verify_citation is None:
        verify_citation = lambda value: invoke_skill("S5", "citation", context, value)
    raw = (context.profile_section("applicability") or {}).get(rule_id)
    if raw is None:
        return {"status": "RULE_NOT_COVERED", "rule_id": rule_id}
    code = "INVALID_APPLICABILITY_PROFILE"
    rule = fields(raw, code, ("approved", "version", "snapshot_rule_version", "start_fact", "conditions",
                              "exceptions", "windows"), ("end_fact",))
    if rule["approved"] is not True or rule["snapshot_rule_version"] != context.authority.snapshot.rule_version:
        return {"status": "RULE_NOT_APPROVED", "rule_id": rule_id}
    version = get_text(rule["version"], code, 160)
    start_id = get_text(rule["start_fact"], code, 160)
    end_id = get_text(rule.get("end_fact", start_id), code, 160)
    conditions = _conditions(rule["conditions"], code)
    exceptions = _conditions(rule["exceptions"], code)
    fact_ids = dict.fromkeys((start_id, end_id, *(key for key, _ in [*conditions, *exceptions])))
    facts = {name: verified_fact(context, run, name) for name in fact_ids}
    if evidence_bound_dates:
        checks = {row["check_id"]: row for row in run["checks"]}
        for key in {start_id, end_id}:
            fact = facts[key]
            if fact["status"] != "VERIFIED":
                continue
            literal = re.compile(rf"(?<![\d-]){re.escape(fact['value'])}(?![\d-])")
            refs = invoke_skill("F5", "support", checks, [fact["check_id"]])
            if not any(literal.search(ref["quote"]) for ref in refs):
                facts[key] = {k: v for k, v in fact.items() if k != "value"} | {"status": "DATE_NOT_IN_EVIDENCE"}
    result = {"rule_id": rule_id, "rule_version": version, "facts": facts}
    gaps = [key for key, fact in facts.items() if fact["status"] != "VERIFIED"]
    if gaps:
        return {**result, "status": "PREREQUISITES_REQUIRED", "blocked_facts": gaps}
    try:
        start = _fact_date(facts[start_id]["value"], evidence_bound=evidence_bound_dates)
        end = _fact_date(facts[end_id]["value"], evidence_bound=evidence_bound_dates)
    except HarnessError:
        return {**result, "status": "FACT_DATE_NOT_VERIFIED"}
    if start > end:
        return {**result, "status": "INVALID_EVENT_PERIOD"}
    windows = _match_window(rule["windows"], start, end, code)
    if len(windows) != 1:
        return {**result, "status": "AMBIGUOUS_RULE_WINDOW" if windows else "NO_APPROVED_RULE_WINDOW"}
    window = windows[0]
    citation_request = dict(fields(window["citation"], code, ("law_id", "name", "provision", "version", "mode", "text")))
    effective = None
    if window.get("version_by_date") is True:
        # 按事实时点选择唯一权威版本，再核对已批准的施行日期。保留服务返回的实际版本号。
        effective = parse_date(citation_request.pop("version"), code)
        require(effective <= parse_date(window["from"], code), code)
    reference = verify_citation({**citation_request, "event_date": start.isoformat()})
    result["period"] = {"first": start.isoformat(), "last": end.isoformat()}
    result["citation"] = reference
    if reference.get("citation", {}).get("status") not in VERIFIED_CITATIONS:
        return {**result, "status": "CITATION_REQUIRED"}
    source = reference["source"]
    confirmed_from = source["effective_from"]
    timing = reference["temporal_status"]
    if timing == "HISTORICAL_WINDOW_UNKNOWN" and effective and not source["effective_until"]:
        publication = PUBLICATION_WINDOWS.get((citation_request["name"], source["version"]))
        if (publication and window.get("source_url") == publication["url"]
                and reference.get("source_status") == "LOCATED"
                and reference["citation"]["status"] == "VERIFIED_QUOTE"
                and confirmed_from in (None, publication["effective_from"])
                and publication["effective_from"] <= start.isoformat() <= end.isoformat() <= publication["verified_through"]):
            result["publication_window"] = publication.copy()
            confirmed_from = publication["effective_from"]
            timing = "WITHIN_DOCUMENTED_WINDOW"
    if timing == "HISTORICAL_WINDOW_UNKNOWN" or not confirmed_from:
        return {**result, "status": "HISTORICAL_WINDOW_REQUIRED"}
    if effective and confirmed_from != effective.isoformat():
        return {**result, "status": "EFFECTIVE_DATE_MISMATCH"}
    effective_until = reference["source"]["effective_until"]
    if timing != "WITHIN_DOCUMENTED_WINDOW" or (
        effective_until is not None and end >= parse_date(effective_until, code)
    ):
        if "transition_authority" not in window:
            return {**result, "status": "TRANSITION_AUTHORITY_REQUIRED"}
        transition = fields(window["transition_authority"], code,
                            ("law_id", "name", "provision", "version", "mode", "text", "event_date"))
        checked = verify_citation(transition)
        result["transition_authority"] = checked
        if checked.get("citation", {}).get("status") not in VERIFIED_CITATIONS or (
            checked.get("temporal_status") != "WITHIN_DOCUMENTED_WINDOW"
        ):
            return {**result, "status": "TRANSITION_AUTHORITY_REQUIRED"}

    mismatches = [key for key, expected in conditions if facts[key]["value"] != expected]
    triggered = [key for key, expected in exceptions if facts[key]["value"] == expected]
    if triggered:
        return {**result, "status": "REVIEWED_EXCEPTION_TRIGGERED", "exception_facts": triggered}
    if mismatches:
        return {**result, "status": "RULE_CONDITIONS_NOT_MET", "mismatched_facts": mismatches}
    return {**result, "status": "REVIEWED_RULE_MATCH"}
