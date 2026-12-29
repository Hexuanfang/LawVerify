"""只接受本批已登记、唯一定位且与候选原文完全对应的修复结论。"""

def check_target_reviews(response, batch, issues, candidates):
    from document_review.claim_schema import TARGET_DECISIONS, TARGET_REASONS
    from document_review.decomposition_review_rules import check_signature
    from document_review.decomposition_claims import anchor
    from document_review.decomposition_normalization import occurrence_key
    targets = [target for issue in issues or [] for target in issue.get("verification_targets", [])]
    if not targets:
        return [], set()
    by_input = {item["id"]: (item, block, start) for item, block, start in batch}
    target_by_id = {target["target_id"]: target for target in targets}
    if len(target_by_id) != len(targets):
        raise ValueError("复核目标重复")
    decisions, duplicate_ids = {}, set()
    submitted = response.get("target_reviews", [])
    for entry in submitted if isinstance(submitted, list) else []:
        if (not isinstance(entry, dict) or set(entry) != {"target_id", "decision", "reason"}
                or not isinstance(entry["target_id"], str) or entry["target_id"] not in target_by_id
                or entry["decision"] not in TARGET_DECISIONS or entry["reason"] not in TARGET_REASONS):
            continue
        target_id = entry["target_id"]
        if target_id in decisions:
            duplicate_ids.add(target_id)
        else:
            decisions[target_id] = entry
    exact = {check_signature(row) for row in candidates}
    audit, unconfirmed = [], set()
    for target_id, target in target_by_id.items():
        anchors = []
        region_id = by_input[target["anchors"][0]["id"]][0]["region_id"]
        for reference in target["anchors"]:
            item, block, start = by_input[reference["id"]]
            if item["text"].count(reference["quote"]) != 1:
                raise ValueError("复核目标原文范围不唯一")
            left = item["text"].index(reference["quote"])
            anchors.append(anchor(block, start + left, start + left + len(reference["quote"])))
        key = (target["element_type"], region_id, tuple(sorted(occurrence_key(source) for source in anchors)))
        entry = decisions.get(target_id) if target_id not in duplicate_ids else None
        confirmed = bool(entry and entry["decision"] == "CONFIRMED" and entry["reason"] == "COMPLETE_ASSERTION" and key in exact)
        audit.append({"target_id": target_id, "decision": entry["decision"] if entry else "UNCERTAIN",
                      "reason": entry["reason"] if entry else "OTHER", "exact_confirmation": confirmed})
        if not confirmed and key in exact:
            unconfirmed.add(key)
    return audit, unconfirmed
