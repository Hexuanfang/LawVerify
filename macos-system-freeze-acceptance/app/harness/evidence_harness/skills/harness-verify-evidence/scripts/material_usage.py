import json
from collections import Counter


def summarize_materials(documents, evidence, checks, pending_ids, incomplete, issues):
    permitted = {(doc.document_id, doc.document_version): doc for doc in documents}
    reviewed, candidate, pending = set(), set(), set()
    for evidence_id, fragment in evidence.items():
        key = (fragment.document.document_id, fragment.document.document_version)
        if key in permitted:
            candidate.add(key)
            if evidence_id in pending_ids:
                pending.add(key)
    uses = {key: {} for key in permitted}
    for check in checks:
        for source in check["sources"]:
            scope = source["scope"]
            for evidence_id in source["evaluated_evidence_ids"]:
                fragment = evidence.get(evidence_id)
                if fragment is not None:
                    reviewed.add((fragment.document.document_id, fragment.document.document_version))
            for ref in source["references"]:
                key = (ref["document_id"], ref["document_version"])
                if key not in permitted:
                    continue
                locator = json.dumps(ref["locator"], sort_keys=True, ensure_ascii=True)
                ref_key = (check["check_id"], source["requirement_id"], ref["relation"],
                           locator, ref["start"], ref["end"], ref["quote"])
                uses[key][ref_key] = {
                    "check_id": check["check_id"], "requirement_id": source["requirement_id"],
                    "role": ref["relation"], "scope": scope,
                    "citation": {field: ref[field] for field in ("locator", "start", "end", "quote")},
                }

    result = []
    for document_id, version in sorted(permitted):
        key = (document_id, version)
        references = uses[key]
        if references:
            status, reason = "REFERENCED", None
        elif key in pending:
            status, reason = "UNCOVERED", "ASSESSMENT_INCOMPLETE"
        elif key in reviewed:
            status, reason = "NOT_REFERENCED_THIS_RUN", None
        else:
            status = "UNCOVERED"
            reason = "NO_APPLICABLE_ASSESSMENT" if key in candidate else "NOT_RETRIEVED"
        result.append({
            "document_id": document_id, "document_version": version, "status": status,
            "coverage_reason": reason, "uses": list(references.values()),
        })
    restricted = any(issue["code"] in {"HTTP_401", "HTTP_403", "UNAUTHORIZED_SEARCH_RESULT"} for issue in issues)
    return {"status": "PARTIAL" if incomplete else "COMPLETE",
            "limitations": ["ACCESS_RESTRICTED"] if restricted else [],
            "counts": dict(Counter(item["status"] for item in result)), "materials": result}
