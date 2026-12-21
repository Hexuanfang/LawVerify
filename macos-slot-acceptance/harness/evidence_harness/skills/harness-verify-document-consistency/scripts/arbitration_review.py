from evidence_harness.core.contracts import HarnessError, get_array, get_object, get_text, require
from evidence_harness.legal.legal_egress import identity_text
from evidence_harness.verification.procedure_review import (
    ARBITRATION_AGREEMENTS, PROFILE_ERROR, finding, grounded, report, source_reference,
)
from evidence_harness.core.service_contracts import fields
from evidence_harness.runtime.skill_runtime import skill_handler


OUTSIDE = {"AWARD_REVIEW", "LABOR", "FOREIGN"}


def reviewed_agreements(authority, evidence, raw):
    agreements = {}
    for item in get_array(raw, PROFILE_ERROR, 20):
        row = fields(item, PROFILE_ERROR, ("id", "source", "institution", "parties", "matters"), ("supersedes",))
        key = get_text(row["id"], PROFILE_ERROR, 80)
        parties = [get_text(party, PROFILE_ERROR, 160) for party in get_array(row["parties"], PROFILE_ERROR, 20)]
        matters = [get_text(matter, PROFILE_ERROR, 160) for matter in get_array(row["matters"], PROFILE_ERROR, 20)]
        institution = get_text(row["institution"], PROFILE_ERROR, 160)
        require(key not in agreements and parties and matters, PROFILE_ERROR)
        reference = source_reference(authority, evidence, row["source"], ARBITRATION_AGREEMENTS)
        if reference and not grounded(reference["quote"], [institution, *parties, *matters]):
            reference = None
        agreements[key] = row | {"reference": reference}
    superseded = set()
    unresolved = False
    for key, row in agreements.items():
        if "supersedes" not in row or row["reference"] is None:
            continue
        target = get_text(row["supersedes"], PROFILE_ERROR, 80)
        if target == key or target not in agreements or not agreements[target]["reference"]:
            unresolved = True
        else:
            superseded.add(target)
    active = [row for key, row in agreements.items() if row["reference"] and key not in superseded]
    missing = any(row["reference"] is None and key not in superseded for key, row in agreements.items())
    return active, unresolved or missing


def compare_agreement(authority, evidence, profile, key, anchor, entry):
    raw = fields(entry, PROFILE_ERROR, ("kind", "parties", "matter"), ("institution",))
    institution = raw.get("institution")
    parties = [get_text(value, PROFILE_ERROR, 160) for value in get_array(raw["parties"], PROFILE_ERROR, 20)]
    matter = get_text(raw["matter"], PROFILE_ERROR, 160)
    require(bool(parties) and grounded(anchor["quote"], [*parties, matter, *([institution] if institution else [])]),
            "PROCEDURE_VALUE_UNGROUNDED")
    agreements, unresolved = reviewed_agreements(authority, evidence, profile["agreements"])
    refs = [row["reference"] for row in agreements]
    detail = {"request_kind": "COUNTERCLAIM" if raw["kind"] == "counterclaim" else "CLAIM"}
    if len(agreements) > 1 or (agreements and unresolved):
        return finding(key, anchor, "INDETERMINATE", "AGREEMENT_SCOPE_UNCONFIRMED", references=refs, **detail)
    if not agreements:
        code = "AGREEMENT_SCOPE_UNCONFIRMED" if any(
            item.get("source", {}).get("evidence_id") in evidence for item in profile["agreements"]
        ) else "AGREEMENT_MISSING"
        return finding(key, anchor, "INDETERMINATE", code, **detail)
    agreement = agreements[0]
    detail |= {"institution": agreement["institution"], "parties": agreement["parties"], "matters": agreement["matters"]}
    if institution and identity_text(institution) != identity_text(agreement["institution"]):
        return finding(key, anchor, "CONTRADICTED", "INSTITUTION_MISMATCH", references=refs, **detail)
    if not set(map(identity_text, parties)) <= set(map(identity_text, agreement["parties"])):
        return finding(key, anchor, "INDETERMINATE", "PARTY_SCOPE_UNCONFIRMED", references=refs, **detail)
    if identity_text(matter) not in set(map(identity_text, agreement["matters"])):
        return finding(key, anchor, "INDETERMINATE", "MATTER_OUTSIDE_REVIEWED_SCOPE", references=refs, **detail)
    return finding(key, anchor, "SUPPORTED", "AGREEMENT_MATCH", references=refs, **detail)


def review_arbitration(authority, evidence, profile, anchors):
    rows = []
    for key, raw in profile["checks"].items():
        anchor = anchors[key]
        try:
            raw = get_object(raw, PROFILE_ERROR)
            kind = get_text(raw.get("kind"), PROFILE_ERROR, 40)
            if kind in {"claim", "counterclaim"}:
                row = compare_agreement(authority, evidence, profile, key, anchor, raw)
            elif kind == "period":
                row = skill_handler("harness-recalculate-deadline", "arbitration")(
                    authority, evidence, profile, key, anchor, raw)
            elif kind == "objection":
                row = skill_handler("harness-recalculate-deadline", "objection")(authority, evidence, key, anchor, raw)
            else:
                require(kind == "outside", PROFILE_ERROR)
                boundary = get_text(fields(raw, PROFILE_ERROR, ("kind", "scope"))["scope"], PROFILE_ERROR, 30)
                require(boundary in OUTSIDE, PROFILE_ERROR)
                row = finding(key, anchor, "INDETERMINATE", "OUTSIDE_COMMERCIAL_ARBITRATION_SCOPE", scope=boundary)
        except (HarnessError, OverflowError) as error:
            code = error.code if isinstance(error, HarnessError) else "PROCEDURAL_DATE_OUT_OF_RANGE"
            row = finding(key, anchor, "INDETERMINATE", code)
        rows.append(row)
    return report(rows)
