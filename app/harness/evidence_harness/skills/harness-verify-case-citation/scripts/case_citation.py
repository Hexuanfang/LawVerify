import re
from unicodedata import normalize

from evidence_harness.legal.citations import (
    approved_source, case_effective_status, compare_text, lookup, with_source_target,
)
from evidence_harness.runtime.skill_runtime import invoke_skill
from evidence_harness.core.contracts import get_object, get_text, require
from evidence_harness.core.service_contracts import fields
from evidence_harness.legal.legal_mcp import unresolved


JUDGMENT_KINDS = {"裁判文书", "原审裁判", "一审裁判", "二审裁判", "判决书", "裁定书", "民事判决书", "民事裁定书", "原审判决", "一审判决书", "一审裁定书"}


def case_file_review(context, number, evidence_id, part, mode, asserted, source_only):
    excerpt = context.approved_excerpt(evidence_id)
    pending = {"source_type": "CASE_FILE", "case_number": number, "citation": excerpt,
               "source_status": "CASE_FILE_CHECK_REQUIRED" if excerpt else "CASE_FILE_NOT_AVAILABLE"}
    if excerpt is None or source_only:
        return pending
    if context.authority.materials[excerpt["document_id"]].kind not in JUDGMENT_KINDS:
        return pending
    text = excerpt["text"]
    sections = invoke_skill("F2", "sections", text)
    if not sections:
        return pending
    header = normalize("NFKC", text[:sections[0][1]])
    case_number = re.escape(normalize("NFKC", number))
    if not re.search(rf"(?m)^[ \t]*(?:案号:[ \t]*)?{case_number}[ \t]*\r?$", header):
        return pending
    for kind, _, start, end in sections:
        if kind != part:
            continue
        if not text[start:end].strip():
            return pending
        citation = compare_text({"text": text[start:end]}, mode, asserted)
        if part == "disposition" and citation["status"] == "QUOTE_MISMATCH":
            citation["status"] = "DISPOSITION_MISMATCH"
        for span in citation["spans"]:
            span["start"] += start
            span["end"] += start
        if citation["spans"]:
            invoke_skill("F9", "quote", text, citation)
        return {**pending, "source_status": "LOCATED", "part": part, "citation": citation,
                "source": {key: value for key, value in excerpt.items() if key != "text"}}
    return pending


def case_citation_review(context, value, *, source_only=False, source_task=None):
    code = "INVALID_CASE_CITATION_REQUEST"
    data = fields(value, code, ("case_number", "mode", "text", "part"), ("court", "version"))
    number = get_text(data["case_number"], code, 160)
    part = get_text(data["part"], code, 20)
    mode = get_text(data["mode"], code, 20)
    asserted = get_text(data["text"], code)
    require(part in {"reasoning", "disposition"} and mode in {"quote", "paraphrase", "excerpt"}, code)
    court = get_text(data["court"], code, 160) if "court" in data else None
    version = get_text(data["version"], code, 160) if "version" in data else None

    own = context.profile_section("case_file_citations")
    if own and number in own:
        return case_file_review(context, number, own[number], part, mode, asserted, source_only)

    delivery = {}
    if context.legal_sources is not None:
        from evidence_harness.legal.legal_references import resolve_citation_source

        args = (number, court, version, None if source_only else part)
        attempts, records = resolve_citation_source(context, "case", args, source_task)
        delivery["providers"] = attempts
        status, raw = ("LOCATED", records[0]) if records else (unresolved(attempts), None)
    else:
        status, raw = lookup(context.profile_section("cases"), number)
    output = {"source_type": "EXTERNAL_CASE", "source_status": status, "case_number": number, **delivery}
    if status != "LOCATED":
        return output
    record = get_object(raw, "INVALID_SOURCE_PROFILE")
    official_court = get_text(record.get("court"), "INVALID_SOURCE_PROFILE", 256)
    if record.get("case_number") != number or (court is not None and court != official_court):
        return {**output, "source_status": "IDENTITY_MISMATCH"}
    if version is not None and record.get("version") != version:
        return {**output, "source_status": "VERSION_NOT_AVAILABLE"}
    source = approved_source(record)
    output = {**output, "court": official_court,
              "case_status": get_text(record.get("case_status"), "INVALID_SOURCE_PROFILE", 160)}
    if source is None:
        return {**output, "source_status": "AUTHORITATIVE_DETAIL_REQUIRED"}
    effective = case_effective_status(record)
    if effective is not None:
        output["effective_status"] = effective
    if source_only:
        return {**output, "source": source, "citation": {"status": "SOURCE_LOCATED", "spans": []},
                "comparability": "NOT_ASSESSED"}
    if part not in record:
        return {**output, "source_status": "REQUESTED_PART_NOT_AVAILABLE", "source": source}
    section = get_object(record[part], "INVALID_SOURCE_PROFILE")
    where = get_text(section.get("locator"), "INVALID_SOURCE_PROFILE", 256)
    citation = compare_text(section, mode, asserted)
    if part == "disposition":
        declared_opposites = section.get("reviewed_opposites", [])
        require(isinstance(declared_opposites, list) and len(declared_opposites) <= 50, "INVALID_SOURCE_PROFILE")
        if asserted in declared_opposites or citation["status"] == "QUOTE_MISMATCH":
            citation["status"] = "DISPOSITION_MISMATCH"
    return {**output, "source": with_source_target({**source, "locator": where}, section["text"]),
            "part": part, "citation": citation,
            "comparability": "NOT_ASSESSED"}


def review_case_candidates(source_task):
    attempts, candidates = source_task.result()
    return {"source_status": "CANDIDATES_FOUND" if candidates else unresolved(attempts),
            "providers": attempts, "candidates": candidates}
