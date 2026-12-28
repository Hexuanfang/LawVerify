"""将批准检查、普通主张与原文锚点归入全案事实账本。"""
from evidence_harness.core.contracts import HarnessError, exact_span, require
from evidence_harness.core.review_contracts import _Anchor
from evidence_harness.runtime.skill_runtime import invoke_skill
from evidence_harness.verification.case_fields import source_role
from evidence_harness.verification.case_validation import validate_reference
from evidence_harness.verification.verified_facts import verified_fact


def statement_role(quote):
    return invoke_skill("F3", "role", quote)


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


def case_facts(context, checks):
    facts = {}
    definitions = context.profile_section("facts") or {}
    for key in sorted(definitions):
        try:
            fact = verified_fact(context, {"checks": list(checks.values())}, key)
            if fact["status"] == "VERIFIED":
                refs = invoke_skill("F5", "support", checks, [fact["check_id"]])
                check = checks[fact["check_id"]]
                if check.get("independent_proof", {}).get("kind") == "EXACT_PAYMENT_REQUEST":
                    # 只允许从已经独立核对的完整条款提取诉请金额。
                    refs = check["sources"][0]["references"]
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
            rows.append({"statement_id": f"check:{key}:{index}", "fragment_id": by_check[key]["fragment_id"], "check_id": key,
                         "issue_id": check["issue_id"], "anchor": anchor["codepoints"], "status": "VERIFIED" if check["all_necessary_supported"] else "NEEDS_REVIEW", "references": refs})
            if check.get("independent_proof"):
                rows[-1]["independent_proof"] = check["independent_proof"]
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
                         "status": "CANDIDATE", "references": refs})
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
                         "anchor": absolute, "status": "CANDIDATE", "references": []})
    # 每个检查点只提交一次角色识别，重复引句使用相同的规范结果。
    quotes = list(dict.fromkeys(row["anchor"]["quote"] for row in rows))
    roles = invoke_skill("F3", "roles", quotes)
    for row in rows:
        row["source_role"] = roles[row["anchor"]["quote"]]
    return sorted(rows, key=lambda row: (row["anchor"]["start"], row["statement_id"])), limits
