from evidence_harness.core.contracts import get_object, get_text, require


def verified_fact(context, run, fact_id):
    """只使用服务端已审定声明及本快照中已获证据支持的检查项。"""
    code = "INVALID_FACT_PROFILE"
    facts = context.profile_section("facts") or {}
    fact = facts.get(fact_id)
    if fact is None:
        return {"fact_id": fact_id, "status": "FACT_NOT_CONFIGURED"}
    item = get_object(fact, code)
    value = get_text(item.get("value"), code, 500)
    check_id = get_text(item.get("check_id"), code, 160)
    quote = get_text(item.get("anchor_quote"), code, 4000)
    require(value in quote, code)
    result = {"fact_id": fact_id, "check_id": check_id}
    check = next((row for row in run["checks"] if row["check_id"] == check_id), None)
    if check is None:
        return dict(result, status="CHECK_NOT_RUN")
    if not any(pair["utf16"]["quote"] == quote for pair in check["anchors"]):
        return dict(result, status="ANCHOR_MISMATCH")
    if any(source["verdict"] in {"CONFLICT", "CONTRADICTED"} for source in check["sources"]):
        return dict(result, status="CONFLICT", anchors=check["anchors"])
    if not check["all_necessary_supported"]:
        return dict(result, status="EVIDENCE_INSUFFICIENT", anchors=check["anchors"])
    return dict(result, status="VERIFIED", value=value, anchors=check["anchors"])
