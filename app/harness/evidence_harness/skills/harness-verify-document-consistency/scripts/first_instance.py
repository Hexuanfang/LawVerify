import re

from evidence_harness.core.calculation_inputs import field_value
from evidence_harness.core.contracts import HarnessError, get_array, get_text, require
from evidence_harness.legal.legal_egress import identity_text
from .procedure import PROFILE_ERROR, finding, report, source_reference, procedure_source
from evidence_harness.core.service_contracts import fields


SOURCE_KINDS = {
    "original_claim": {"民事起诉状"},
    "original_defense": {"民事答辩状"},
    "counterclaim_filing": {"民事反诉状"},
    "transaction": {"买卖合同", "借款合同", "交付凭证", "对账单"},
    "payment": {"银行回单", "付款流水", "放款及还款流水"},
    "evidence_list": {"证据清单"},
}
ACTIONS = re.compile(r"^(?:另行?)?(?P<heading>反诉|答辩|起诉|诉讼)?请求:?(?P<relief>[^\r\n]+)$")
OPPOSITION = re.compile(r"^(?:依法)?(?:驳回|不予支持|抵销|不承担)")
RELIEF = re.compile(r"^(?:依法)?(?:判令|判决)(?P<against>.+?)(?:支付|返还|交付|赔偿|承担|履行)")
MIXED_OR_NEGATIVE = re.compile(r"并(?:另|请求|判令)|另(?:行)?请求|反诉请求|无须|无需|不应")


def identify(anchor, actor, role, opponent, document):
    label = {"PLAINTIFF": "原告", "DEFENDANT": "被告"}[role]
    text = identity_text(anchor["quote"])
    prefix = identity_text(label + actor)
    if text.startswith(prefix):
        text = text[len(prefix):]
    elif identity_text(field_value(document, label)) != identity_text(actor):
        return None
    match = ACTIONS.fullmatch(text)
    if match is None or MIXED_OR_NEGATIVE.search(match["relief"]):
        return None
    if (role == "PLAINTIFF" and match["heading"] in {"答辩", "反诉"}
            or role == "DEFENDANT" and match["heading"] in {"起诉", "诉讼"}):
        return None
    if role == "DEFENDANT" and OPPOSITION.match(match["relief"]):
        return "DEFENSE" if match["heading"] != "反诉" else None
    relief = RELIEF.match(match["relief"])
    if relief is None:
        return None
    target = identity_text(opponent)
    expected = "被告" if role == "PLAINTIFF" else "原告"
    matching_target = relief["against"] in {target, expected + target}
    caption_target = relief["against"] == expected and identity_text(field_value(document, expected)) == target
    if not (matching_target or caption_target):
        return None
    return "COMPLAINT" if role == "PLAINTIFF" else "COUNTERCLAIM"


def check_filing(authority, evidence, key, anchor, value):
    entry = fields(value, PROFILE_ERROR, ("actor", "role", "opponent", "matter", "sources"))
    actor, opponent, matter = (get_text(entry[name], PROFILE_ERROR, 160) for name in ("actor", "opponent", "matter"))
    role = get_text(entry["role"], PROFILE_ERROR, 16)
    require(role in {"PLAINTIFF", "DEFENDANT"} and identity_text(actor) != identity_text(opponent), PROFILE_ERROR)
    filing = identify(anchor, actor, role, opponent, authority.text)
    if filing is None:
        return finding(key, anchor, "INDETERMINATE", "ROLE_ACTION_UNCONFIRMED", actor=actor, role=role)
    required = {"COMPLAINT": {"transaction"}, "DEFENSE": {"original_claim"},
                "COUNTERCLAIM": {"original_claim", "counterclaim_filing"}}[filing]
    refs, fulfilled, seen, missing_required = [], set(), set(), {}
    for raw in get_array(entry["sources"], PROFILE_ERROR, 20):
        row = fields(raw, PROFILE_ERROR, ("purpose", "source"), ("matter", "necessary"))
        purpose = get_text(row["purpose"], PROFILE_ERROR, 80)
        require(purpose in SOURCE_KINDS and type(row.get("necessary", False)) is bool, PROFILE_ERROR)
        if row.get("necessary"):
            required.add(purpose)
            source = fields(row["source"], PROFILE_ERROR, ("evidence_id", "quote"))
            source_id = get_text(source["evidence_id"], PROFILE_ERROR, 160)
            if source_id in authority.procedure_sources:
                missing_required[source_id] = purpose
        try:
            ref = source_reference(authority, evidence, row["source"], SOURCE_KINDS[purpose])
        except HarnessError as error:
            if error.code != "PROCEDURE_SOURCE_MISMATCH":
                raise
            continue
        if ref is None:
            continue
        if purpose in {"transaction", "payment", "counterclaim_filing"}:
            _, scope = procedure_source(authority, evidence, ref["evidence_id"])
            expected = get_text(row.get("matter", matter), PROFILE_ERROR, 160)
            if identity_text(expected) != identity_text(matter):
                continue
            if (purpose == "counterclaim_filing" and not scope.matter
                    and ref["evidence_id"] in authority.procedure_sources):
                if identity_text(matter) not in identity_text(ref["quote"]):
                    continue
            elif identity_text(scope.matter) != identity_text(expected):
                continue
        if purpose in {"original_claim", "original_defense"} and not all(
                identity_text(name) in identity_text(ref["quote"]) for name in (actor, opponent)):
            continue
        if purpose == "counterclaim_filing":
            item, _ = procedure_source(authority, evidence, ref["evidence_id"])
            document = item.text
            lines = [line for line in ref["quote"].splitlines() if identify({"quote": line}, actor, role, opponent, document) == filing]
            if len(lines) != 1 or identity_text(matter) not in identity_text(lines[0]):
                continue
        fulfilled.add(purpose)
        missing_required.pop(ref["evidence_id"], None)
        signature = (ref["evidence_id"], ref["start"], ref["end"])
        if signature not in seen:
            refs.append(ref)
            seen.add(signature)
    missing = sorted((required - fulfilled) | set(missing_required.values()))
    code = ("COUNTERCLAIM_MATERIAL_MISSING" if filing == "COUNTERCLAIM" else "FILING_MATERIAL_MISSING") if missing else filing
    return finding(key, anchor, "INDETERMINATE" if missing else "SUPPORTED", code, references=refs,
                   filing_type=filing, actor=actor, role=role, opponent=opponent, matter=matter, missing_sources=missing)


def review_first_instance(authority, evidence, profile, anchors):
    results = []
    for key, value in profile["checks"].items():
        try:
            results.append(check_filing(authority, evidence, key, anchors[key], value))
        except HarnessError as error:
            results.append(finding(key, anchors[key], "INDETERMINATE", error.code))
    return report(results)
