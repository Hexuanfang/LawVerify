import re

from evidence_harness.core.calculation_inputs import field_value
from evidence_harness.runtime.skill_runtime import invoke_skill
from evidence_harness.core.contracts import HarnessError, get_array, get_text, require
from evidence_harness.legal.legal_egress import identity_text
from .procedure import (
    APPEAL_CORRECTIONS, APPEAL_JUDGMENTS, APPEAL_PRIVATE_KINDS, PROFILE_ERROR, finding, report, source_reference,
)
from evidence_harness.core.service_contracts import fields


SUPPLEMENT = re.compile(r"(?m)^[ \t]*补正如下[：:]")
VALUES = ("outcome", "amount", "party", "beneficiary", "responsibility")


def values(raw, quote, *, require_grounded=True):
    parsed = {}
    for key, value in fields(raw, PROFILE_ERROR, (), VALUES).items():
        value = get_text(value, PROFILE_ERROR, 120)
        if require_grounded:
            require(identity_text(value) in identity_text(quote), "PROCEDURE_VALUE_UNGROUNDED")
        normalized = identity_text(value)
        parsed[key] = normalized.replace(",", "") if key == "amount" else normalized
    return parsed


def disposition_items(authority, evidence, decision, case_number, *, correction=False):
    decision = fields(decision, PROFILE_ERROR, ("evidence_id", "items", "complete"))
    require(type(decision["complete"]) is bool, PROFILE_ERROR)
    identity = get_text(decision["evidence_id"], PROFILE_ERROR, 160)
    item = evidence.get(identity)
    kinds = APPEAL_CORRECTIONS if correction else APPEAL_JUDGMENTS
    sections = []
    if item is not None:
        label = "原审案号" if correction else "案号"
        require(identity_text(field_value(item.text, label)) == case_number, "ORIGINAL_CASE_MISMATCH")
        if correction:
            matches = list(SUPPLEMENT.finditer(item.text))
            sections = [(head.end(), matches[i + 1].start() if i + 1 < len(matches) else len(item.text))
                        for i, head in enumerate(matches)]
        else:
            sections = [(start, stop) for kind, _, start, stop in invoke_skill("F2", "sections", item.text)
                        if kind == "disposition"]
    output = {}
    for raw in get_array(decision["items"], PROFILE_ERROR, 30):
        entry = fields(raw, PROFILE_ERROR, ("id", "matter", "quote", "values"))
        key = get_text(entry["id"], PROFILE_ERROR, 80)
        require(key not in output, PROFILE_ERROR)
        quote = get_text(entry["quote"], PROFILE_ERROR)
        ref = source_reference(authority, evidence, {"evidence_id": identity, "quote": quote}, kinds)
        if ref and not any(start <= ref["start"] < ref["end"] <= end for start, end in sections):
            ref = None
        output[key] = {"item_id": key, "matter": get_text(entry["matter"], PROFILE_ERROR, 120),
                       "values": values(entry["values"], quote), "reference": ref}
    complete = decision["complete"] and bool(output) and all(row["reference"] for row in output.values())
    return output, complete


def compare_check(authority, evidence, check_id, anchor, raw, items, complete):
    entry = fields(raw, PROFILE_ERROR, ("kind",), ("targets", "matter", "values", "sources"))
    kind = get_text(entry["kind"], PROFILE_ERROR, 40)
    require(kind in {"statement", "change_request", "opponent_request", "new_request", "new_evidence"}, PROFILE_ERROR)
    role = "OPPONENT" if kind == "opponent_request" else "AUTHOR"
    kinds = {"调解笔录", "当事人同意记录"} if kind == "new_request" else APPEAL_PRIVATE_KINDS | {"银行回单"}
    sources = [source_reference(authority, evidence, ref, kinds)
               for ref in get_array(entry.get("sources", []), PROFILE_ERROR, 10)]
    if kind == "new_request":
        return finding(check_id, anchor, "INDETERMINATE", "NEW_REQUEST_REVIEW", role=role,
                       references=(ref for ref in sources if ref), prerequisites_available=bool(sources) and all(sources))

    targets = [get_text(value, PROFILE_ERROR, 80) for value in get_array(entry.get("targets", []), PROFILE_ERROR, 12)]
    require(len(set(targets)) == len(targets), PROFILE_ERROR)
    if not targets:
        matter = entry.get("matter")
        if not complete:
            return finding(check_id, anchor, "INDETERMINATE", "MISSING_DISPOSITION", role=role)
        targets = [key for key, item in items.items() if matter is None or item["matter"] == matter]
        if len(targets) != 1:
            return finding(check_id, anchor, "INDETERMINATE", "AMBIGUOUS_TARGET" if targets else "TARGET_NOT_FOUND",
                           references=(items[key]["reference"] for key in targets), role=role, candidate_ids=targets)

    asserted = values(entry.get("values", {}), anchor["quote"])
    if kind == "statement":
        require(bool(asserted), PROFILE_ERROR)
    relations = []
    extra_refs = [ref for ref in sources if ref]
    for key in targets:
        item = items.get(key, {})
        reference = item.get("reference")
        row = {"item_id": key, "original": reference}
        if not reference:
            row.update(code="MISSING_DISPOSITION", verdict="INDETERMINATE")
        elif kind == "new_evidence":
            found = bool(sources) and all(sources)
            row.update(code="NEW_EVIDENCE_LINKED" if found else "NEW_EVIDENCE_MISSING",
                       verdict="SUPPORTED" if found else "INDETERMINATE")
        else:
            existing = item["values"]
            diffs = [{"field": field, "asserted": value, "original": existing.get(field)}
                     for field, value in asserted.items() if value != existing.get(field)]
            if kind == "statement":
                unknown = any(diff["original"] is None for diff in diffs)
                verdict = "INDETERMINATE" if unknown else "CONTRADICTED" if diffs else "SUPPORTED"
                code = {"SUPPORTED": "MATCH", "CONTRADICTED": "MISSTATEMENT",
                        "INDETERMINATE": "DISPOSITION_VALUE_MISSING"}[verdict]
            else:
                verdict = "SUPPORTED"
                code = "CHANGE_REQUESTED" if kind == "change_request" else "OPPONENT_REQUEST_LINKED"
            row.update(code=code, verdict=verdict, differences=diffs)
        if item.get("prior"):
            row["superseded"] = item["prior"]
        relations.append(row)
    first = next((row for row in relations if row["verdict"] == "CONTRADICTED"),
                 next((row for row in relations if row["verdict"] == "INDETERMINATE"), relations[0]))
    refs = [row["original"] for row in relations if row["original"]]
    return finding(check_id, anchor, first["verdict"], first["code"], role=role, relations=relations,
                   references=[*refs, *extra_refs])


def review_appeal(authority, evidence, profile, anchors):
    decision = fields(profile["decision"], PROFILE_ERROR, ("original",), ("correction",))
    case_number = identity_text(get_text(profile["original_number"], PROFILE_ERROR, 160))
    try:
        items, complete = disposition_items(authority, evidence, decision["original"], case_number)
        if "correction" in decision:
            revised, _ = disposition_items(authority, evidence, decision["correction"], case_number, correction=True)
            require(revised.keys() <= items.keys(), "CORRECTION_TARGET_UNCONFIRMED")
            for key, item in revised.items():
                prior = items[key]["reference"]
                items[key] = item | {"prior": prior, "reference": item["reference"] if prior else None}
            complete = complete and all(row["reference"] for row in items.values())
    except HarnessError as error:
        return report([finding(key, anchors[key], "INDETERMINATE", error.code) for key in profile["checks"]])
    rows = []
    for key, entry in profile["checks"].items():
        try:
            rows.append(compare_check(authority, evidence, key, anchors[key], entry, items, complete))
        except HarnessError as error:
            rows.append(finding(key, anchors[key], "INDETERMINATE", error.code))
    return report(rows)
