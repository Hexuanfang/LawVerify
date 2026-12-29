"""对已批准、已核实的事实执行事件归属和冲突检查。"""
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json

from ....core.contracts import HarnessError, get_array, get_object, get_text, require
from ....core.service_contracts import fields, snapshot_ref
from importlib import import_module

normalize_field = import_module("...harness-claim-normalization.scripts.case_fields", __package__).normalize_field
source_role = import_module("...harness-source-projection.scripts.source_scope", __package__).source_role
requested_check = import_module("...harness-independent-audit.scripts.case_validation", __package__).requested_check
from ....runtime.skill_runtime import invoke_skill


EVENT_ROLES = {"PAYMENT": "PERFORMANCE_RECORD", "DELIVERY": "PERFORMANCE_RECORD", "CONTRACT": "CONTRACT_TERM",
               "LOAN_DRAW": "PERFORMANCE_RECORD", "PRINCIPAL_REPAYMENT": "PERFORMANCE_RECORD",
               "REFUND": "PERFORMANCE_RECORD", "REVERSAL": "PERFORMANCE_RECORD", "SERVICE": "SERVICE_RECORD",
               "DECISION": "ADJUDICATION_RECORD", "CLAIM": "PARTY_STATEMENT", "OTHER": None}
TRANSACTIONS = {"PAYMENT", "LOAN_DRAW", "PRINCIPAL_REPAYMENT", "REFUND", "REVERSAL"}
CODE = "INVALID_CASE_EVENTS_PROFILE"


def fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")).hexdigest()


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
    return invoke_skill("F4", "events", context, checks, facts, evidence, statements)


def _review_events(context, checks, facts, evidence, statements):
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
