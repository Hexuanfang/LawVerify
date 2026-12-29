"""案内裁判、外部案例与指导性案例的查询许可。"""
from functools import partial

from evidence_harness.core.contracts import get_text
from evidence_harness.legal.legal_egress import identity_text
from evidence_harness.runtime.skill_runtime import invoke_skill


def plan_case(reference, context, schedule, mode):
    from evidence_harness.legal.legal_references import EGRESS_DENIED

    asserted = reference.text
    if "public_case_label" in reference.identity:
        if context.legal_sources is None:
            return {"source_status": "NOT_CONFIGURED"}
        if not context.egress.guiding_cases:
            return {"source_status": EGRESS_DENIED}
        return partial(invoke_skill, "S7", "candidates",
                       schedule("search_cases", reference.identity["public_case_label"]))

    number = reference.identity["case_number"]
    own = context.profile_section("case_file_citations") or {}
    local_number = next((key for key in own if identity_text(key) == number), number)
    value = {"case_number": local_number, "part": reference.part, "mode": mode, "text": asserted or number}
    task = None
    if local_number not in own and context.legal_sources is not None:
        if number not in context.egress.external_case_numbers:
            return {"source_status": EGRESS_DENIED}
        get_text(value["text"], "INVALID_CASE_CITATION_REQUEST")
        task = schedule("case", number, None, None, reference.part if asserted else None)
    return partial(invoke_skill, "S7", "citation",
                   context, value, source_only=not asserted, source_task=task)


def case_references(fragment):
    from evidence_harness.legal.legal_references import CASE_NUMBER, GUIDING_CASE, QUOTED, Reference

    references = []
    for hit in CASE_NUMBER.finditer(fragment):
        quotation = QUOTED.match(fragment, hit.end())
        part = ("disposition" if quotation and quotation["part"] in
                {"裁判主文", "判决主文", "主文", "判项", "判决如下", "裁决如下"} else "reasoning")
        references.append(Reference("case", {"case_number": identity_text(hit[0])}, hit.start(),
                                    quotation.end() if quotation else hit.end(), quotation["text"] if quotation else "", part))
    for hit in GUIDING_CASE.finditer(fragment):
        references.append(Reference("case", {"public_case_label": identity_text(hit[0])}, hit.start(), hit.end()))
    return references
