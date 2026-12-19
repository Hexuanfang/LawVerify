"""全案事实聚合。仅消费同一受信快照的已执行片段和已回查来源。"""

from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
import re

from evidence_harness.core.contracts import HarnessError, exact_span, get_array, get_object, get_text, require
from evidence_harness.core.review_contracts import _Anchor
from evidence_harness.core.service_contracts import fields, snapshot_ref
from .case_fields import normalize_field, source_role
from .case_validation import INVALID_CHECK, requested_check, validate_check, validate_reference
from .verified_facts import verified_fact


EVENT_ROLES = {"PAYMENT": "PERFORMANCE_RECORD", "DELIVERY": "PERFORMANCE_RECORD", "CONTRACT": "CONTRACT_TERM",
               "LOAN_DRAW": "PERFORMANCE_RECORD", "PRINCIPAL_REPAYMENT": "PERFORMANCE_RECORD",
               "REFUND": "PERFORMANCE_RECORD", "REVERSAL": "PERFORMANCE_RECORD", "SERVICE": "SERVICE_RECORD",
               "DECISION": "ADJUDICATION_RECORD", "CLAIM": "PARTY_STATEMENT", "OTHER": None}
TRANSACTIONS = {"PAYMENT", "LOAN_DRAW", "PRINCIPAL_REPAYMENT", "REFUND", "REVERSAL"}
CODE = "INVALID_CASE_EVENTS_PROFILE"


def fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")).hexdigest()


def statement_role(quote):
    if re.search(r"假设|即便|即使|如果|如若|倘若", quote):
        return "HYPOTHETICAL"
    if re.search(r"本院认定|法院认定|裁判认定|仲裁庭认为|判决认定", quote):
        return "REPORTED_ADJUDICATION"
    if re.search(r"(?:原告|被告|对方|证人)(?:称|主张|辩称|表示|陈述)|据称", quote):
        return "REPORTED_PARTY_STATEMENT"
    if re.search(r"合同约定|约定支付|约定交付", quote):
        return "REPORTED_CONTRACT_TERM"
    if re.search(r"否认|并未|未支付|未交付|没有|不认可|不存在", quote):
        return "NEGATED_STATEMENT"
    return "PARTY_STATEMENT"


def reference_rows(authority, evidence, structures, references):
    rows = []
    for reference in references:
        found = validate_reference(authority, evidence, reference)
        if found is None:
            if isinstance(reference, dict):
                rows.append({key: reference[key] for key in ("evidence_id", "document_id", "document_version", "locator", "relation")
                             if key in reference} | {"source_status": "UNVERIFIED"})
            continue
        item, scope = found
        row = reference | {"source_status": "VERIFIED", "source_role": source_role(scope.kind), "material_kind": scope.kind}
        structure = structures.get(item.evidence_id)
        if structure:
            row["structure"] = structure
        rows.append(row)
    return rows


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
        except (HarnessError, KeyError, TypeError, ValueError) as error:
            limits.append({"check_id": key, "fragment_id": fragment,
                           "reason": error.code if isinstance(error, HarnessError) else INVALID_CHECK})
    return collected, limits


def case_facts(context, checks):
    facts = {}
    definitions = context.profile_section("facts") or {}
    for key in sorted(definitions):
        try:
            fact = verified_fact(context, {"checks": list(checks.values())}, key)
            if fact["status"] == "VERIFIED":
                refs = [ref for source in checks[fact["check_id"]]["sources"] for ref in source["references"]
                        if source["assessment_complete"] and source["verdict"] == "SUPPORTED" and ref["relation"] == "SUPPORT"]
                if not any(fact["value"] in ref["quote"] for ref in refs):
                    fact = {name: value for name, value in fact.items() if name != "value"} | {"status": "VALUE_NOT_IN_EVIDENCE"}
            facts[key] = fact
        except (HarnessError, KeyError, TypeError, ValueError) as error:
            facts[key] = {"fact_id": key, "status": "INVALID", "reason": error.code if isinstance(error, HarnessError) else "INVALID_FACT_PROFILE"}
    return facts


def collect_statements(context, receipt, mapping, spans, checks, evidence, structures, draft):
    authority = context.authority
    rows, limits = [], []
    by_check = {row["check_id"]: row for row in mapping["checks"]}
    for key, check in sorted(checks.items()):
        refs = reference_rows(authority, evidence, structures, [ref for source in check["sources"] for ref in source["references"]])
        for index, anchor in enumerate(check["anchors"], 1):
            quote = anchor["codepoints"]["quote"]
            rows.append({"statement_id": f"check:{key}:{index}", "fragment_id": by_check[key]["fragment_id"], "check_id": key,
                         "issue_id": check["issue_id"], "anchor": anchor["codepoints"], "source_role": statement_role(quote),
                         "status": "VERIFIED" if check["all_necessary_supported"] else "NEEDS_REVIEW", "references": refs})
    for item in sorted(receipt["items"], key=lambda row: row["fragment_id"]):
        fragment = item["fragment_id"]
        span = spans.get(fragment)
        if span is None:
            limits.append({"fragment_id": fragment, "reason": "FRAGMENT_POSITION_UNAVAILABLE"})
            continue
        result = item["result"]
        if result.get("conclusion", {}).get("status") in {"INCOMPLETE", "INVALID_INPUT"}:
            limits.append({"fragment_id": fragment, "reason": result.get("error", "FRAGMENT_INCOMPLETE")})
        for claim in result.get("evidence", {}).get("claims", []):
            try:
                relative = exact_span(item["text"], claim, "INVALID_CLAIM_ANCHOR")
            except (HarnessError, TypeError):
                limits.append({"fragment_id": fragment, "reason": "INVALID_CLAIM_ANCHOR"})
                continue
            anchor = relative | {"start": span["start"] + relative["start"], "end": span["start"] + relative["end"]}
            refs = reference_rows(authority, evidence, structures, claim.get("references", []))
            rows.append({"statement_id": f"claim:{fragment}:{claim['claim_id']}", "fragment_id": fragment, "anchor": anchor,
                         "source_role": statement_role(anchor["quote"]), "status": "CANDIDATE", "references": refs})
    approved = {(row["fragment_id"], row["anchor"]["start"], row["anchor"]["end"]) for row in rows if "check_id" in row}
    for candidate in (draft or {}).get("candidates", []):
        try:
            anchor, = candidate["anchors"]
            absolute = _Anchor(anchor["start"], anchor["end"], anchor["quote"]).codepoints(authority.text)
            fragment = candidate["fragment_id"]
            span = spans.get(fragment)
            require(span and span["start"] <= absolute["start"] < absolute["end"] <= span["end"], "INVALID_DRAFT_ANCHOR")
        except (HarnessError, KeyError, TypeError, ValueError):
            limits.append({"reason": "INVALID_DRAFT_ANCHOR"})
            continue
        if (fragment, absolute["start"], absolute["end"]) not in approved:
            rows.append({"statement_id": f"draft:{candidate['candidate_id']}", "fragment_id": fragment,
                         "anchor": absolute, "source_role": statement_role(absolute["quote"]), "status": "CANDIDATE", "references": []})
    return sorted(rows, key=lambda row: (row["anchor"]["start"], row["statement_id"])), limits


def event_definitions(context):
    definition = context.profile_section("case_events")
    if definition is None:
        return {}, []
    scope = fields(definition, CODE, ("approved", "snapshot", "events"))
    require(scope["approved"] is True and snapshot_ref(scope["snapshot"], CODE) == context.authority.snapshot, "CASE_EVENT_SCOPE_MISMATCH")
    direction = context.profile_section("direction_review") or {}
    require(direction.get("approved") is True and snapshot_ref(direction["snapshot"], CODE) == context.authority.snapshot, CODE)
    definitions = get_object(scope["events"], CODE)
    require(len(definitions) <= 500, CODE)
    events, limits = {}, []
    for key, value in sorted(definitions.items()):
        try:
            get_text(key, CODE, 160)
            raw = fields(value, CODE, ("kind", "matter", "check_ids", "fields"))
            require(raw["kind"] in EVENT_ROLES, CODE)
            get_text(raw["matter"], CODE, 500)
            ids = [get_text(check, CODE, 160) for check in get_array(raw["check_ids"], CODE, 50)]
            require(bool(ids) and len(ids) == len(set(ids)) and set(ids) <= direction["checks"].keys(), CODE)
            fact_fields = get_object(raw["fields"], CODE)
            require(len(fact_fields) <= 30, CODE)
            for field, value in fact_fields.items():
                get_text(field, CODE, 60)
                require(bool(value), CODE)
                fact_ids = [get_text(fact, CODE, 160) for fact in get_array(value, CODE, 20)]
                require(len(fact_ids) == len(set(fact_ids)) and all((context.profile_section("facts") or {}).get(fact, {}).get("check_id") in ids
                                                                   for fact in fact_ids), CODE)
            events[key] = raw
        except (HarnessError, KeyError, TypeError, AttributeError) as error:
            limits.append({"event_id": key, "reason": error.code if isinstance(error, HarnessError) else CODE})
    owners = Counter(check for event in events.values() for check in event["check_ids"])
    for key in list(events):
        if any(owners[check] > 1 for check in events[key]["check_ids"]):
            limits.append({"event_id": key, "reason": "AMBIGUOUS_EVENT_MEMBERSHIP"})
            del events[key]
    return events, limits


def review_events(context, checks, facts, evidence, statements):
    definitions, limits = event_definitions(context)
    events, conflicts = [], []
    for event_id, raw in sorted(definitions.items()):
        reasons, normalized = [], {}
        for key in raw["check_ids"]:
            check = checks.get(key)
            if check is None or not check["all_necessary_supported"]:
                reasons.append({"check_id": key, "reason": "EVENT_CHECK_UNVERIFIED"})
                continue
            # 每个必要来源仍须归属同一事项；其他来源角色不能代替履行原件。
            supports = [evidence[ref["evidence_id"]] for source in check["sources"] if source["necessary"]
                        for ref in source["references"] if ref["relation"] == "SUPPORT"]
            scopes = [context.authority.materials[item.document.document_id] for item in supports]
            role = EVENT_ROLES[raw["kind"]]
            if not scopes or any(scope.matter != raw["matter"] for scope in scopes) or (role and not any(source_role(scope.kind) == role for scope in scopes)):
                reasons.append({"check_id": key, "reason": "EVENT_SOURCE_SCOPE_OR_ROLE_UNCONFIRMED"})
        for name, ids in sorted(raw["fields"].items()):
            values = []
            for key in ids:
                fact = facts.get(key, {})
                value = normalize_field(name, fact.get("value")) if fact.get("status") == "VERIFIED" else None
                if value is not None:
                    role = EVENT_ROLES[raw["kind"]]
                    supported = False
                    for source in checks[fact["check_id"]]["sources"]:
                        if not source["assessment_complete"] or source["verdict"] != "SUPPORTED":
                            continue
                        for ref in source["references"]:
                            if ref["relation"] != "SUPPORT" or fact["value"] not in ref["quote"]:
                                continue
                            material = context.authority.materials[evidence[ref["evidence_id"]].document.document_id]
                            if material.matter == raw["matter"] and (role is None or source_role(material.kind) == role):
                                supported = True
                    if not supported:
                        value = None
                if value is None:
                    reasons.append({"fact_id": key, "reason": "EVENT_FIELD_UNVERIFIED"})
                else:
                    values.append({"fact_id": key, "raw": fact["value"], "normalized": value})
            distinctive = {fingerprint(row["normalized"]) for row in values}
            if name == "amount" and values:
                currencies = {row["normalized"]["currency"] for row in values if row["normalized"]["currency"]}
                if len(currencies) <= 1:
                    for row in values:
                        row["normalized"]["currency"] = next(iter(currencies), None)
                    distinctive = {fingerprint(row["normalized"]) for row in values}
            normalized[name] = {"facts": values, "status": "CONFLICT" if len(distinctive) > 1 else
                                "VERIFIED" if len(values) == len(ids) else "NEEDS_REVIEW"}
            if len(distinctive) > 1:
                keys = [row["fact_id"] for row in values]
                conflicting_checks = [facts[key]["check_id"] for key in keys]
                conflicts.append({"event_id": event_id, "field": name, "fact_ids": keys, "check_ids": conflicting_checks,
                                  "statement_ids": [row["statement_id"] for row in statements if row.get("check_id") in conflicting_checks],
                                  "reason": "EVENT_FIELD_CONFLICT"})
                reasons.append({"reason": "EVENT_FIELD_CONFLICT", "field": name})
            elif len(values) == len(ids):
                normalized[name]["value"] = values[0]["normalized"]
        if not normalized:
            reasons.append({"reason": "EVENT_FIELDS_REQUIRED"})
        amount = normalized.get("amount", {}).get("value", {})
        currency = normalized.get("currency", {}).get("value", {}).get("value")
        if amount and (not (amount.get("currency") or currency) or amount.get("currency") and currency and amount["currency"] != currency):
            reasons.append({"reason": "EVENT_CURRENCY_UNCONFIRMED"})
        if raw["kind"] in TRANSACTIONS and len(raw["check_ids"]) > 1 and not normalized.get("identifier", {}).get("value"):
            reasons.append({"reason": "TRANSACTION_IDENTIFIER_REQUIRED"})
        if normalized.get("polarity", {}).get("value", {}).get("value") == "DENIED":
            required_periods = []
            for key in raw["check_ids"]:
                expected = requested_check(asdict(context.authority.snapshot), key, context.profile_section("direction_review")["checks"][key])
                required_periods.extend(req for req in expected.requirements if req.necessary and
                                        any(source_role(kind) == "PERFORMANCE_RECORD" for kind in req.kinds))
            if not required_periods or any(not req.complete_period for req in required_periods):
                reasons.append({"reason": "COMPLETE_PERIOD_REQUIRED"})
        events.append({"event_id": event_id, "kind": raw["kind"], "matter": raw["matter"], "check_ids": raw["check_ids"],
                       "fields": normalized, "status": "PARTIAL" if reasons else "VERIFIED", "reasons": reasons})
    # 同一明确事项下的同一交易编号出现于多个已批准事件时保留两个事件并阻止重复计入。
    identifiers = {}
    for event in events:
        identity = event["fields"].get("identifier", {}).get("value", {}).get("value")
        if event["kind"] in TRANSACTIONS and identity:
            identifiers.setdefault((event["matter"], identity), []).append(event)
    for group in identifiers.values():
        if len(group) > 1:
            conflicts.append({"event_ids": [event["event_id"] for event in group], "reason": "DUPLICATE_TRANSACTION_IDENTIFIER"})
            for event in group:
                event["status"] = "PARTIAL"
                event["reasons"].append({"reason": "DUPLICATE_TRANSACTION_IDENTIFIER"})
    return events, conflicts, limits


def aggregate_case(context, receipt, mapping, spans, evidence, structures, draft):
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
    limits.extend({"fragment_id": key, "reason": "CONFLICTING_FRAGMENT_RECEIPT"} for key in sorted(conflicting))
    facts = case_facts(context, checks)
    statements, statement_limits = collect_statements(context, normalized_receipt, mapping, spans, checks, evidence, structures, draft)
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
