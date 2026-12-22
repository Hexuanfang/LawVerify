from evidence_harness.core.contracts import get_object, get_text, require
from evidence_harness.core.service_contracts import fields


def _texts(raw, code, limit=50):
    require(isinstance(raw, list) and len(raw) <= limit, code)
    result = [get_text(item, code, 160) for item in raw]
    require(len(set(result)) == len(result), code)
    return result


def compare_reviewed_record(number, record, source, direction, candidate, facts):
    code = "INVALID_CASE_COMPARISON_PROFILE"
    reasoning = fields(record["reasoning"], code, ("locator", "text"),
                       ("required_terms", "reviewed_paraphrases"))
    authorities = get_object(candidate["facts"], code)
    same, differences, unknown = [], [], []
    for name, fact in facts.items():
        if name not in authorities:
            unknown.append(name)
            continue
        other = get_text(authorities[name], code, 500)
        item = {"fact_id": name, "current": fact["value"], "case": other}
        (same if other == fact["value"] else differences).append(item)
    return {"case_number": number, "direction": direction,
            "case_status": get_text(record.get("case_status"), code, 160),
            "source": {**source, "locator": get_text(reasoning["locator"], code, 256),
                       "quote": get_text(reasoning["text"], code, 4000)},
            "same": same, "differences": differences, "undetermined": unknown,
            "limitations": _texts(candidate.get("limitations", []), code)}
