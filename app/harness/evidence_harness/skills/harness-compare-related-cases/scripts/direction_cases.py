import re
from functools import partial

from evidence_harness.legal.citation_policy import https_url
from evidence_harness.legal.citations import approved_source, case_effective_status
from .comparison import compare_reviewed_record
from evidence_harness.core.contracts import HarnessError, get_array, get_object, get_text, require
from evidence_harness.legal.legal_egress import identity_text
from evidence_harness.legal.legal_mcp import PKULAW_CASE_REVISION, unresolved
from evidence_harness.legal.legal_references import CASE_NUMBER, EGRESS_DENIED, SOURCE_FAILURES
from evidence_harness.core.service_contracts import fields
from evidence_harness.verification.verified_facts import verified_fact
from evidence_harness.runtime.skill_runtime import invoke_skill


CODE = "INVALID_DIRECTION_CASE_PROFILE"
DIRECTIONS = ("supporting", "adverse")
INCOMPLETE_SEARCH = SOURCE_FAILURES | {"LEGAL_QUERY_LIMIT", "RUN_DEADLINE", "CALL_DEADLINE"}
STRENGTH = {
    "GUIDING_CASE": 1, "GAZETTE_CASE": 2, "TYPICAL_CASE": 2, "SUPREME_EFFECTIVE": 2,
    "SUPERIOR_OR_OWN": 3, "PEER": 4, "LOWER": 5, "OTHER": 6,
}
EFFECTIVE = {"已生效", "生效", "EFFECTIVE", "FINAL"}
GUIDING_TYPES = {"指导性案例", "指导案例", "GUIDING_CASE"}
YUANDIAN_CASE_LINK = re.compile(r"https://ydzk\.chineselaw\.com/ydzk/caseDetail/case/([0-9a-fA-F]{32})")
PKULAW_CASE_LINK = re.compile(r"https://www\.pkulaw\.com/pfnl/([0-9a-fA-F]{52})\.html")
CASE_DETAIL_LINKS = {"yuandian": YUANDIAN_CASE_LINK, "pkulaw": PKULAW_CASE_LINK}


def selected_leads(rows, private_numbers):
    candidates = {}
    for row in rows:
        number = row.get("case_number")
        if not isinstance(number, str):
            continue
        number = identity_text(number)
        if number not in private_numbers and CASE_NUMBER.fullmatch(number):
            candidates.setdefault(number, {"case_number": number, "provider": row.get("provider"),
                                           "court": row.get("court"), "status": "CANDIDATE_ONLY"})
    return list(candidates.values())


def direction_search(task, private_numbers, detail_hints):
    if task is None:
        return {"status": "QUERY_NOT_CONFIGURED", "providers": [], "candidates": []}
    try:
        if isinstance(task, HarnessError):
            raise task
        attempts, found = task.result()
    except HarnessError as error:
        return {"status": error.code, "providers": [], "candidates": []}
    leads = selected_leads(found, private_numbers)
    public_numbers = {lead["case_number"] for lead in leads}
    for row in found:
        provider = row.get("provider")
        link = CASE_DETAIL_LINKS.get(provider) if isinstance(provider, str) else None
        if link and isinstance(row.get("case_number"), str) and isinstance(row.get("url"), str):
            hit = link.fullmatch(row["url"])
            number = identity_text(row["case_number"])
            if hit and number in public_numbers:
                detail_hints.setdefault((provider, number), set()).add(hit[1])
    status = "CANDIDATES_FOUND" if leads else ("NO_ELIGIBLE_PUBLIC_CANDIDATE" if found else unresolved(attempts))
    return {"status": status, "providers": attempts, "candidates": leads}


def search_issue_cases(context, issue_id, run, applicable, scheduled, *, locally_held_numbers=()):
    base = {"issue_id": issue_id, "directions": {}, "relations": []}
    if issue_id not in context.egress.issue_case_search:
        return base | {"status": "INCOMPLETE", "search_status": EGRESS_DENIED}
    if context.legal_sources is None:
        return base | {"status": "INCOMPLETE", "search_status": "NOT_CONFIGURED"}
    raw = (context.profile_section("comparisons") or {}).get(issue_id)
    if raw is None:
        return base | {"status": "REVIEW_REQUIRED", "search_status": "ISSUE_NOT_CONFIGURED"}
    plan = fields(raw, CODE, ("rule_id", "facts", "scope_label", "public_queries"),
                  ("court", "region", "level", "case_numbers", "search_status", "assertion",
                   "legal_question", "comparative_references", "review_details"))
    rule_id = get_text(plan["rule_id"], CODE, 160)
    facts = {fact_id: verified_fact(context, run, fact_id) for fact_id in
             (get_text(value, CODE, 160) for value in get_array(plan["facts"], CODE, 30))}
    if (not any(row["rule_id"] == rule_id and row["status"] == "REVIEWED_RULE_MATCH" for row in applicable)
            or not facts or any(row["status"] != "VERIFIED" for row in facts.values())):
        return base | {"status": "REVIEW_REQUIRED", "search_status": "FORMAL_PREREQUISITES_REQUIRED"}
    purposed = fields(plan["public_queries"], CODE, (), DIRECTIONS)
    queries = {direction: get_text(value, CODE, 300) for direction, value in purposed.items()}
    private_numbers = {identity_text(key) for key in context.profile_section("case_file_citations") or {}}
    private_numbers.update(locally_held_numbers)
    detail_hints = {}
    searches = {}
    for direction in DIRECTIONS:
        if direction in queries:
            try:
                searches[direction] = scheduled.query("search_cases", queries[direction], issue_id=issue_id)
            except HarnessError as error:
                searches[direction] = error
    reports = {direction: direction_search(searches.get(direction), private_numbers, detail_hints)
               for direction in DIRECTIONS}
    incomplete = any(report["status"] in INCOMPLETE_SEARCH for report in reports.values())
    leads = any(report["candidates"] for report in reports.values())
    if incomplete:
        status = "PARTIAL_COVERAGE"
    elif leads:
        status = "DETAIL_COMPARISON_REQUIRED"
    elif any(report["status"] == "QUERY_NOT_CONFIGURED" for report in reports.values()):
        status = "QUERY_COVERAGE_REQUIRED"
    else:
        status = "NO_RELATED_CASE_FOUND_IN_SCOPE"
    result = base | {"status": "INCOMPLETE" if incomplete else "REVIEW_REQUIRED", "search_status": status,
                     "scope": get_text(plan["scope_label"], CODE, 256), "directions": reports}
    if "legal_question" in plan:
        finish_comparison(context, plan, issue_id, facts, scheduled, result, detail_hints)
    return result


def geographic_match(plan, record):
    if plan.get("court") and identity_text(plan["court"]) == identity_text(record["court"]):
        return "SAME_COURT"
    if plan.get("region") and record.get("region") == plan["region"]:
        return "SAME_REGION"
    if plan.get("level") and record.get("level") == plan["level"]:
        return "SAME_LEVEL_OTHER"
    return "OTHER" if record.get("region") and plan.get("region") else "UNCONFIRMED"


def schedule_candidate(plan, issue_id, number, annotation, facts, scheduled, detail_hints):
    court = get_text(annotation["court"], CODE, 256)
    version = get_text(annotation["version"], CODE, 160)
    kind = get_text(annotation["kind"], CODE, 40)
    require(kind in STRENGTH, CODE)
    args = (number, court, version, "reasoning")
    yuan = detail_hints.get(("yuandian", number), ())
    pku = detail_hints.get(("pkulaw", number), ())
    if len(yuan) == 1:
        operation = ("case_from_yuandian_hit", *args, next(iter(yuan)))
    elif pku and PKULAW_CASE_REVISION.fullmatch(version):
        operation = ("case_from_pkulaw_revision", *args)
    elif pku:
        operation = ("case_from_pkulaw_candidate", *args)
    else:
        operation = ("case", *args)
    return partial(candidate_review, plan, number, court, version, kind, annotation, facts,
                   scheduled.query(*operation, issue_id=issue_id))


def candidate_review(plan, number, court, version, kind, annotation, facts, source_task):
    attempts, records = source_task.result()
    report = {"case_number": number, "providers": attempts}
    same = [record for record in records if isinstance(record.get("case_number"), str)
            and identity_text(record["case_number"]) == number and isinstance(record.get("court"), str)
            and identity_text(record["court"]) == identity_text(court) and record.get("version") == version]
    if len(same) != 1:
        return report | {"status": "CASE_IDENTITY_UNCONFIRMED" if records else unresolved(attempts)}, None
    record = same[0]
    source = approved_source(record)
    if source is None or "reasoning" not in record:
        return report | {"status": "AUTHORITATIVE_DETAIL_REQUIRED"}, None
    effective = case_effective_status(record)
    if effective not in EFFECTIVE:
        return report | {"status": "EFFECTIVE_STATUS_UNCONFIRMED"}, None
    if kind == "GUIDING_CASE" and record.get("case_status") not in GUIDING_TYPES:
        return report | {"status": "GUIDING_CASE_IDENTITY_UNCONFIRMED"}, None
    reason = fields(record["reasoning"], CODE, ("locator", "text"), ("required_terms", "reviewed_paraphrases"))
    text = get_text(reason["text"], CODE, 120_000)
    excerpt = get_text(annotation["decision_quote"], CODE, 4000)
    if text.count(excerpt) != 1:
        return report | {"status": "CASE_REASONING_QUOTE_UNVERIFIED"}, None
    start = text.index(excerpt)
    invoke_skill("F9", "quote", text, {"spans": [{"start": start, "end": start + len(excerpt), "quote": excerpt}]})
    candidate = fields(annotation, CODE, ("court", "version", "kind", "direction", "legal_question",
                                         "decision_quote", "facts"),
                       ("limitations", "region", "level", "guiding_status"))
    compared = compare_reviewed_record(number, record | {"reasoning": reason | {"text": excerpt}},
                                      source, candidate["direction"], candidate, facts)
    if compared["undetermined"]:
        return report | {"status": "COMPARISON_FACTS_REQUIRED"}, None
    if not compared["same"]:
        return report | {"status": "DISTINGUISHABLE_FACTS", "differences": compared["differences"]}, None
    compared.update({
        "status": "关联", "court": record["court"], "decision_year": record.get("decision_year"),
        "case_number_year": int(number[1:5]), "effective_status": effective,
        "level": annotation.get("level"), "kind": kind, "authority_strength": STRENGTH[kind],
        "geographic_comparability": geographic_match(plan, record | {"region": annotation.get("region"),
                                                                      "level": annotation.get("level")}),
        "reference_use": "GUIDING_REFERENCE" if kind == "GUIDING_CASE" else "REASONING_ONLY",
        "use_as_basis": False, "legal_question": candidate["legal_question"],
    })
    return report | {"status": "COMPARED"}, compared


def candidate_detail(number, court, task):
    attempts, records = task.result()
    report = {"case_number": number, "providers": attempts}
    if len(records) != 1:
        return report | {"status": "CASE_IDENTITY_UNCONFIRMED" if records else unresolved(attempts)}, None
    record = records[0]
    actual = record.get("court")
    if (identity_text(record.get("case_number", "")) != number or not actual
            or court and identity_text(actual) != identity_text(court)):
        return report | {"status": "CASE_IDENTITY_UNCONFIRMED"}, None
    source = approved_source(record)
    if source is None or not record.get("reasoning"):
        return report | {"status": "AUTHORITATIVE_DETAIL_REQUIRED"}, None
    reason = fields(record["reasoning"], CODE, ("locator", "text"), ("required_terms", "reviewed_paraphrases"))
    text = get_text(reason["text"], CODE, 120_000)
    status = "DETAIL_REVIEW_REQUIRED" if case_effective_status(record) in EFFECTIVE else "EFFECTIVE_STATUS_UNCONFIRMED"
    return report | {"status": status, "court": actual, "source": source, "excerpt": text[:120]}, None


def finish_comparison(context, plan, issue_id, facts, scheduled, result, detail_hints):
    question = get_text(plan["legal_question"], CODE, 500)
    annotations = {identity_text(key): entry for key, entry in (context.profile_section("case_annotations") or {}).items()}
    candidates = dict.fromkeys(entry["case_number"] for row in result["directions"].values()
                               for entry in row["candidates"])
    used = dict.fromkeys(DIRECTIONS, 0)
    first = {}
    if plan.get("review_details") is True:
        for direction, row in result["directions"].items():
            if row["candidates"]:
                lead = row["candidates"][0]
                first.setdefault(lead["case_number"], (direction, lead.get("court") or None))
    pending = []
    for number in candidates:
        configured = get_object(annotations.get(number, {}), CODE)
        annotation = get_object(configured.get("issues", {}), CODE).get(issue_id)
        if annotation is None:
            if number in first:
                direction, court = first[number]
                args = (number, court, None, "reasoning")
                hits = detail_hints.get(("yuandian", number), ())
                operation = "case"
                if len(hits) == 1:
                    operation = "case_from_yuandian_hit"
                    args += (next(iter(hits)),)
                context.issue_detail_requests.add((issue_id, operation, args))
                used[direction] += 1
                try:
                    task = scheduled.query(operation, *args, issue_id=issue_id)
                except HarnessError as error:
                    pending.append(({"case_number": number, "status": error.code}, None))
                else:
                    pending.append(({"case_number": number}, partial(candidate_detail, number, court, task)))
                continue
            pending.append(({"case_number": number, "status": "ISSUE_ANNOTATION_REQUIRED"}, None))
            continue
        annotation = get_object(annotation, CODE)
        if annotation.get("legal_question") != question:
            pending.append(({"case_number": number, "status": "DISTINGUISHABLE_ISSUE"}, None))
            continue
        direction = get_text(annotation.get("direction"), CODE, 20)
        require(direction in DIRECTIONS, CODE)
        check = {"case_number": number, "direction": direction}
        if annotation.get("kind") == "GUIDING_CASE" and annotation.get("guiding_status") != "CURRENT":
            pending.append((check | {"status": "GUIDING_CASE_STATUS_UNCONFIRMED"}, None))
            continue
        if used[direction] == 2:
            pending.append((check | {"status": "DETAIL_DIRECTION_LIMIT"}, None))
            continue
        used[direction] += 1
        try:
            task = schedule_candidate(plan, issue_id, number, annotation, facts, scheduled, detail_hints)
        except HarnessError as error:
            pending.append((check | {"status": error.code}, None))
        else:
            pending.append((check, task))

    relations, checks = [], []
    for check, task in pending:
        if task is None:
            checks.append(check)
            continue
        try:
            checked, relation = task()
        except HarnessError as error:
            checked, relation = {"status": error.code}, None
        checks.append(check | checked)
        if relation:
            relations.append(relation)
    comparative = []
    for row in get_array(plan.get("comparative_references", []), CODE, 10):
        reference = fields(row, CODE, ("name", "url", "note"))
        comparative.append({"name": get_text(reference["name"], CODE, 256),
                            "url": https_url(reference["url"]), "note": get_text(reference["note"], CODE, 1000),
                            "reference_use": "COMPARATIVE_REFERENCE"})
    result.update(relations=sorted(relations, key=lambda item: item["authority_strength"]),
                  detail_checks=checks, comparative_references=comparative)
    if any(check["status"] in INCOMPLETE_SEARCH for check in checks):
        result["status"] = "INCOMPLETE"
    for direction, report in result["directions"].items():
        report["reviewed_relations"] = sum(row["direction"] == direction for row in relations)
        report["detail_queries_attempted"] = used[direction]
    if relations:
        result["comparison_status"] = "COMPARED_IN_REVIEWED_SCOPE"
        adverse = any(item["direction"] == "adverse" for item in relations)
        unresolved_detail = any(check["status"] not in {"COMPARED", "DISTINGUISHABLE_ISSUE", "DISTINGUISHABLE_FACTS"}
                                for check in checks)
        if result["status"] != "INCOMPLETE" and not adverse and not unresolved_detail and all(
                row["status"] in {"CANDIDATES_FOUND", "NOT_FOUND", "AUTHORITY_NO_RECORD"}
                for row in result["directions"].values()):
            result["status"] = "COMPLETE"
        if adverse:
            result["reasons"] = ["ADVERSE_RELATED_CASE"]
    elif checks and all(row["status"] in {"DISTINGUISHABLE_ISSUE", "DISTINGUISHABLE_FACTS"} for row in checks):
        result["comparison_status"] = "NO_RELATED_CASE_FOUND_IN_SCOPE"
