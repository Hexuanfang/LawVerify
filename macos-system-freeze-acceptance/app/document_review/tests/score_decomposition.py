"""独立金标评分：匹配类型和完整锚点集合，另计语义属性及来源计划。"""

from collections import Counter


def identity(row):
    return (row["element_type"], tuple(sorted((anchor["origin"], anchor.get("attachment_id", ""), anchor["block_id"],
                                                anchor["start"], anchor["end"], anchor["quote"])
                                               for anchor in row["anchors"])))


def score_first_pass(plan, gold, *, states=("CANDIDATE",)):
    expected = {identity(row): row for row in gold}
    if len(expected) != len(gold):
        raise ValueError("金标检查项重复")
    actual = [row for row in plan["checks"] if row["state"] in states]
    found = {}
    for row in actual:
        found.setdefault(identity(row), row)
    anchored = expected.keys() & found.keys()
    attributes, attributes_correct = 0, 0
    matched = set()
    sources_by_check = {}
    for source in plan.get("source_requirements", []):
        sources_by_check.setdefault(source["check_id"], set()).add((source["source_kind"], source["required"], source["source_scope"]))
    source_count = source_correct = 0
    for key in anchored:
        correct = True
        for field in ("speaker", "polarity", "modality", "stance"):
            if field in expected[key]:
                attributes += 1
                same = expected[key][field] == found[key].get(field)
                attributes_correct += same
                correct &= same
        if correct:
            matched.add(key)
        if "sources" in expected[key]:
            actual_sources = sources_by_check.get(found[key]["check_id"], set())
            for source in expected[key]["sources"]:
                source_count += 1
                source_correct += tuple(source) in actual_sources
    types = sorted({key[0] for key in expected.keys() | found.keys()})
    counts = Counter(row["element_type"] for row in actual)
    per_element = {kind: {"expected": sum(key[0] == kind for key in expected), "actual": counts[kind],
                          "matched": sum(key[0] == kind for key in matched)} for kind in types}
    return {"expected": len(expected), "actual": len(actual), "matched": len(matched), "anchor_matched": len(anchored),
            "recall": len(matched) / len(expected) if expected else None,
            "precision": len(matched) / len(actual) if actual else None,
            "duplicate_count": len(actual) - len(found), "attributes": attributes,
            "attributes_correct": attributes_correct, "sources": source_count, "sources_correct": source_correct,
            "per_element": per_element,
            "missed": [expected[key] for key in sorted(expected.keys() - matched)],
            "extra": [found[key] for key in sorted(found.keys() - matched)]}


def score_review(plan, gold):
    released = set(plan["review"]["released_check_ids"])
    verified = {row["check_id"] for row in plan["checks"] if row["state"] == "VERIFIED"}
    if released != verified:
        raise ValueError("复核放行清单与已复核检查项不一致")
    result = score_first_pass(plan, gold, states=("VERIFIED",))
    inventory = score_first_pass(plan, gold, states=("VERIFIED", "UNRESOLVED"))
    ranges = plan["coverage"].get("claim_ranges", []) + plan["review"].get("unresolved_ranges", [])
    def covered(anchor):
        cursor = anchor["start"]
        intervals = sorted((max(anchor["start"], row["start"]), min(anchor["end"], row["end"])) for row in ranges
                           if row.get("origin") == anchor["origin"] and row.get("attachment_id") == anchor.get("attachment_id")
                           and row.get("block_id") == anchor["block_id"] and row["start"] < anchor["end"] and anchor["start"] < row["end"]
                           and row.get("disposition", "UNRESOLVED") in {"VERIFIED", "UNRESOLVED"})
        for start, end in intervals:
            if start > cursor:
                break
            cursor = max(cursor, end)
        return cursor >= anchor["end"]
    explicit = sum(all(covered(anchor) for anchor in item["anchors"]) or identity(item) in {identity(row) for row in plan["checks"] if row["state"] == "VERIFIED"} for item in gold)
    return {"released": result, "inventory": inventory, "critical_explicit_coverage": explicit,
            "critical_expected": len(gold), "incorrect_released": result["actual"] - result["matched"],
            "unresolved_items": sum(row["state"] == "UNRESOLVED" for row in plan["checks"])}
