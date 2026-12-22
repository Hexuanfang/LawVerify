from evidence_harness.core.calculation_inputs import anchored_reference
from evidence_harness.core.contracts import get_object, get_text, require
from evidence_harness.core.material_kinds import PARTY_STATEMENT_KINDS, statement_path
from evidence_harness.legal.legal_egress import identity_text
from evidence_harness.core.service_contracts import fields, snapshot_ref


PROFILE_ERROR = "INVALID_PROCEDURE_REVIEW_PROFILE"

ARBITRATION_RULES = {"机构仲裁规则"}
ARBITRATION_NOTICES = {"仲裁受理通知书", "仲裁答辩通知书", "仲裁反请求通知书"}
ARBITRATION_OBJECTION = {"仲裁异议提交记录", "仲裁庭审记录"}
APPEAL_JUDGMENTS = {"民事判决书", "民事裁定书"}
APPEAL_CORRECTIONS = {"补正裁定书"}
APPEAL_PRIVATE_KINDS = APPEAL_JUDGMENTS | APPEAL_CORRECTIONS | {
    "送达回证", "民事送达回证", "上诉状", "二审答辩状", "庭审笔录",
}
FIRST_INSTANCE_PRIVATE_KINDS = {"民事起诉状", "民事答辩状", "民事反诉状"}
ARBITRATION_AGREEMENTS = {"仲裁协议", "仲裁条款", "仲裁补充协议", "合同"}
ARBITRATION_PRIVATE_KINDS = ARBITRATION_AGREEMENTS | ARBITRATION_RULES | ARBITRATION_NOTICES | ARBITRATION_OBJECTION


def statement_document_ids(authority):
    return {key for key, material in authority.materials.items() if material.kind in PARTY_STATEMENT_KINDS}


def source_pages(locator):
    location = locator.get("location", {})
    pages = location.get("pages", []) if isinstance(location, dict) else []
    if "page" in locator:
        pages = [locator["page"]]
    return {page for page in pages if type(page) is int and page > 0} if isinstance(pages, list) else set()


def statement_evidence(authority, item):
    if authority is None:
        return statement_path(item.document.path)
    if item.document.document_id in statement_document_ids(authority):
        return True
    pages = source_pages(item.locator)
    mixed = False
    for source in authority.procedure_sources.values():
        original = source.evidence
        if original.document == item.document:
            mixed = True
            private_pages = source_pages(original.locator)
            if not pages or not private_pages or not pages.isdisjoint(private_pages):
                return True
    return not mixed and statement_path(item.document.path)


def grounded(text, values):
    normalized = identity_text(text)
    return all(identity_text(get_text(value, PROFILE_ERROR, 200)) in normalized for value in values)


def select_profile(context, name, check_ids, required):
    profile = context.profile_section(name)
    if profile is None:
        return None
    checks = get_object(profile.get("checks"), PROFILE_ERROR)
    selected = {check_id: checks[check_id] for check_id in check_ids if check_id in checks}
    if not selected:
        return None
    profile = fields(profile, PROFILE_ERROR, ("approved", "snapshot", "checks", *required))
    require(profile["approved"] is True and snapshot_ref(profile["snapshot"], PROFILE_ERROR) == context.authority.snapshot,
            "REVIEW_SCOPE_MISMATCH")
    return profile | {"checks": selected}


def locator(text, quote):
    quote = get_text(quote, PROFILE_ERROR)
    start = text.find(quote)
    if start < 0 or text.find(quote, start + 1) >= 0:
        return None
    return {"start": start, "end": start + len(quote), "quote": quote}


def source_reference(authority, evidence, raw, kinds):
    ref = fields(raw, PROFILE_ERROR, ("evidence_id", "quote"))
    key = get_text(ref["evidence_id"], PROFILE_ERROR, 160)
    item, scope = procedure_source(authority, evidence, key)
    if item is None:
        return None
    require(scope is not None and scope.document == item.document and scope.kind in kinds, "PROCEDURE_SOURCE_MISMATCH")
    anchor = locator(item.text, ref["quote"])
    return anchored_reference(item, anchor, "CONTEXT", "程序专项对应原文") if anchor else None


def procedure_source(authority, evidence, key):
    source = authority.procedure_sources.get(key)
    if source is not None:
        return source.evidence, source.scope
    item = evidence.get(key)
    return (item, authority.materials.get(item.document.document_id)) if item is not None else (None, None)


def finding(check_id, anchor, verdict, code, *, references=(), **details):
    return {"check_id": check_id, "anchor": anchor, "verdict": verdict, "code": code,
            "references": list(references), **details}


def report(rows):
    return {"status": "COMPLETE" if all(row["verdict"] == "SUPPORTED" for row in rows) else "REVIEW_REQUIRED",
            "checks": rows}
