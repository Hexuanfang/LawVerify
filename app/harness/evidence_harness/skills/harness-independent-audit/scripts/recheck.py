"""依据当前实际回执生成重核范围，区分可重核、补证和专业裁决。"""
from collections import defaultdict, deque


def targeted_recheck(review, receipt):
    case = receipt.get("case_review", {})
    checks = {row["check_id"]: row for row in review.get("checks", [])}
    by_approved = {ref["result_id"]: row["check_id"] for row in checks.values()
                   for ref in row["result_refs"] if ref["kind"] == "REVIEW_CHECK"}
    by_fragment = {item["fragment_id"]: item for item in receipt["items"]}
    statements = {row["check_id"]: row for row in case.get("statements", []) if row.get("check_id")}
    approved = {row["check_id"]: row for row in receipt.get("review_plan", {}).get("checks", [])}
    for row in approved.values():
        if row.get("fragment_id") and row["check_id"] not in statements:
            statements[row["check_id"]] = {"fragment_id": row["fragment_id"], "anchors": row.get("anchors", [])}
    tasks = {}
    dependents = defaultdict(set)

    def target(cid, reason, action, requirements=()):
        row = checks.get(cid)
        statement = statements.get(cid, {})
        fragment = (row or statement).get("fragment_id")
        anchors = row["anchors"] if row else [statement["anchor"]] if "anchor" in statement else statement.get("anchors", [])
        task = tasks.setdefault(cid, {"check_id": cid, "fragment_id": fragment, "reason": reason,
                                      "requirements": [], "anchors": anchors, "action": action, "causes": []})
        if reason and reason not in task["causes"]:
            task["causes"].append(reason)
        if action == "REVERIFY" or (action == "REVIEW_CONFLICT" and task["action"] != "REVERIFY"):
            task.update(reason=reason, action=action)
        task["requirements"].extend(key for key in requirements if key not in task["requirements"])

    for row in checks.values():
        if row["status"] == "SUPPORTED":
            continue
        gaps = [source for source in row["source_results"] if source["status"] != "SUPPORTED"
                and (source["required"] or source["status"] == "CONTRADICTED")]
        reasons = {source.get("reason") for source in gaps} | {row.get("reason")}
        invalid = reasons & {"REFERENCE_REVALIDATION_FAILED", "CHECK_REVALIDATION_FAILED", "CLAIM_RESULT_MISSING",
                             "CALCULATION_REFERENCE_MISSING"}
        reason = row.get("reason")
        if (invalid == {"CLAIM_RESULT_MISSING"} and "PROCEDURE_TARGET_NOT_UNIQUELY_LOCATED" in reasons
                and row["status"] == "NEEDS_REVIEW"):
            # 重跑同一段也无法确定要回应哪份文书，保留为人工复核。
            reason, action = "PROCEDURE_TARGET_NOT_UNIQUELY_LOCATED", "REVIEW"
        elif invalid and row["fragment_id"]:
            action = "REVERIFY"
            reason = sorted(invalid)[0]
        elif row["status"] == "CONTRADICTED" or "PROFESSIONAL_CONFLICT" in reasons:
            action = "REVIEW_CONFLICT"
        elif row["status"] == "MISSING_EVIDENCE" or reason == "CLAIM_SUPPLEMENT_GAP":
            action = "SUPPLEMENT"
        elif row["status"] == "INCOMPLETE" and row["fragment_id"] in by_fragment:
            action = "REVERIFY"
        else:
            action = "REVIEW"
        target(row["check_id"], reason, action, [source["requirement_id"] for source in gaps])

    for relation in review.get("relations", []):
        if relation["relation_type"] in {"CALC_INPUT", "REQUIRES"}:
            dependents[relation["source_check_id"]].add(relation["target_check_id"])
    for row in case.get("calculations", []):
        if row.get("target_check_id"):
            cid = by_approved.get(row["target_check_id"], row["target_check_id"])
            for src in row.get("check_ids", []):
                dependents[by_approved.get(src, src)].add(cid)
            if row["status"] != "SUPPORTED":
                target(cid, "CALCULATION_" + row["status"],
                       "REVIEW_CONFLICT" if row["status"] == "CONTRADICTED" else "REVIEW")
    for row in case.get("limitations", []):
        if row.get("check_id") and row.get("reason") in {"CHECK_REVALIDATION_FAILED", "SOURCE_REVALIDATION_FAILED"}:
            target(by_approved.get(row["check_id"], row["check_id"]), row["reason"], "REVERIFY")
    for row in case.get("professional_conflicts", []) + case.get("conflicts", []):
        affected = set(row.get("check_ids", []))
        for event in case.get("events", []):
            if event["event_id"] in row.get("event_ids", []):
                affected.update(event["check_ids"])
        for key in sorted(affected):
            target(by_approved.get(key, key), row["reason"], "REVIEW_CONFLICT")
    for row in case.get("events", []):
        if row["status"] != "VERIFIED":
            for key in row["check_ids"]:
                target(by_approved.get(key, key), "EVENT_PREREQUISITES_UNRESOLVED", "REVIEW")
    pending = deque(tasks)
    while pending:
        src = pending.popleft()
        for cid in sorted(dependents[src]):
            if cid not in tasks:
                pending.append(cid)
            target(cid, "DEPENDENCY_NOT_RESOLVED", "REVIEW")
    return list(tasks.values())
