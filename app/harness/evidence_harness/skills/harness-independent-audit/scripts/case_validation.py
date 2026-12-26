"""在当前受信快照中复查逐片段核验结果的锚点及必要来源。"""

from dataclasses import asdict

from ....core.contracts import HarnessError, exact_span, require
from ....core.service_contracts import reviewed_request
from importlib import import_module

statement_evidence = import_module("...harness-source-projection.scripts.source_scope", __package__).statement_evidence


INVALID_SOURCE = "SOURCE_REVALIDATION_FAILED"
INVALID_CHECK = "CHECK_REVALIDATION_FAILED"


def validate_reference(authority, evidence, reference):
    from ....runtime.skill_runtime import invoke_skill
    return invoke_skill("F9", "verify", authority, evidence, reference)


def verify_reference(authority, evidence, reference):
    if not isinstance(reference, dict):
        return None
    try:
        item = evidence.get(reference.get("evidence_id"))
    except TypeError:
        return None
    if item is None or (reference.get("document_id"), reference.get("document_version"), reference.get("locator")) != (
            item.document.document_id, item.document.document_version, item.locator):
        return None
    scope = authority.materials.get(item.document.document_id)
    if scope is None or scope.document != item.document or reference.get("relation") not in ("SUPPORT", "OPPOSE", "CONTEXT"):
        return None
    if statement_evidence(authority, item):
        return None
    try:
        exact_span(item.text, reference, INVALID_SOURCE)
    except HarnessError:
        return None
    return item, scope


def requested_check(snapshot, check_id, definition):
    request = reviewed_request({"schema_version": 1, "snapshot": snapshot,
                                "checks": [{key: definition[key] for key in ("statement", "anchors", "requirements")}
                                           | {"check_id": check_id}]})
    return request.checks[0]


def validate_check(authority, evidence, check, expected, issue_id, span):
    """校验已执行批准项的结果，返回真实可核的来源支持状态。"""
    require(isinstance(check, dict) and check.get("check_id") == expected.check_id and check.get("issue_id") == issue_id, INVALID_CHECK)
    expected_anchors = []
    for anchor in expected.anchors:
        absolute = anchor.codepoints(authority.text)
        require(span["start"] <= absolute["start"] < absolute["end"] <= span["end"], INVALID_CHECK)
        expected_anchors.append({"utf16": anchor.utf16(), "codepoints": absolute,
                                 "fragment": absolute | {"start": absolute["start"] - span["start"],
                                                         "end": absolute["end"] - span["start"]}})
    require(check.get("anchors") == expected_anchors, INVALID_CHECK)
    sources = check.get("sources")
    require(isinstance(sources, list) and len(sources) == len(expected.requirements), INVALID_CHECK)
    results = []
    for source, req in zip(sources, expected.requirements, strict=True):
        require(isinstance(source, dict) and source.get("requirement_id") == req.requirement_id
                and source.get("necessary") is req.necessary and source.get("purpose") == req.purpose, INVALID_CHECK)
        expected_scope = {"case_id": authority.snapshot.case_id, "period": req.period.label() if req.period else None,
                          "document_id": req.document_id or None, "document_version": req.document_version or None,
                          "kinds": list(req.kinds), "subject": req.subject, "matter": req.matter,
                          "account": req.account, "channel": req.channel}
        require(source.get("scope") == expected_scope, INVALID_CHECK)
        require(type(source.get("assessment_complete")) is bool and isinstance(source.get("references"), list), INVALID_CHECK)
        supports, refs = [], []
        invalid = False
        for reference in source["references"]:
            found = validate_reference(authority, evidence, reference)
            if found is None:
                invalid = True
                continue
            item, material = found
            relation = reference["relation"]
            if not req.accepts(item, material) and not (relation == "CONTEXT" and req.same_scope(material)):
                invalid = True
                continue
            if relation == "SUPPORT":
                supports.append(item)
            refs.append(reference)
        status = source.get("verdict")
        if status == "SUPPORTED":
            complete = not req.complete_period or req.period.covers(authority.complete_periods[item.source_key()]
                         for item in supports if item.source_key() in authority.complete_periods)
            if not supports or not complete or any(ref["relation"] == "OPPOSE" for ref in refs):
                invalid = True
        if status not in ("SUPPORTED", "CONFLICT", "CONTRADICTED", "PARTIAL", "INDETERMINATE"):
            invalid = True
        results.append(source | {"references": refs, "assessment_complete": source["assessment_complete"] and not invalid,
                                  "verdict": "INDETERMINATE" if invalid else status,
                                  "error": INVALID_SOURCE if invalid else source.get("error")})
    supported = any(row["necessary"] for row in results) and all(
        not row["necessary"] or row["assessment_complete"] and row["verdict"] == "SUPPORTED" for row in results)
    supported = supported and not any(row["verdict"] in {"CONFLICT", "CONTRADICTED"} or row["error"] == INVALID_SOURCE
                                      for row in results)
    return check | {"sources": results, "all_necessary_supported": supported and check.get("all_necessary_supported") is True}



def collect_checks(context, receipt, mapping, spans, evidence):
    """只允许映射中已选检查项完成聚合，逐一验证执行回执。"""
    authority = context.authority
    snapshot = asdict(authority.snapshot)
    definitions = (context.profile_section("direction_review") or {}).get("checks", {})
    items = {item["fragment_id"]: item["result"] for item in receipt["items"]}
    collected, limits = {}, []
    for entry in sorted(mapping["checks"], key=lambda row: row["check_id"]):
        key, fragment = entry["check_id"], entry["fragment_id"]
        if entry["status"] != "SELECTED":
            limits.append({"check_id": key, "fragment_id": fragment, "reason": entry.get("reason", "CHECK_NOT_SELECTED")})
            continue
        result = items.get(fragment, {})
        checks = result.get("review", {}).get("checks", [])
        try:
            if result.get("conclusion", {}).get("status") in {"INVALID_INPUT", "INCOMPLETE"} and not checks:
                raise HarnessError(result.get("error", "CHECK_NOT_RUN"))
            matches = [check for check in checks if isinstance(check, dict) and check.get("check_id") == key]
            require(len(matches) == 1 and fragment in spans, INVALID_CHECK)
            definition = definitions[key]
            expected = requested_check(snapshot, key, definition)
            collected[key] = validate_check(authority, evidence, matches[0], expected, definition["issue_id"], spans[fragment])
            if any(row["error"] == INVALID_SOURCE for row in collected[key]["sources"]):
                limits.append({"check_id": key, "fragment_id": fragment, "reason": INVALID_SOURCE})
        except (HarnessError, KeyError, TypeError, ValueError) as error:
            limits.append({"check_id": key, "fragment_id": fragment,
                           "reason": error.code if isinstance(error, HarnessError) else INVALID_CHECK})
    return collected, limits
