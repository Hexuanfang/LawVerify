from ....core.contracts import get_object, get_text, require
from ....runtime.skill_runtime import invoke_skill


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
    # 各专业只共享同一授权快照、事实声明及实际检查结果下的判断。
    periods = [(key, period.label()) for key, period in sorted(context.authority.complete_periods.items())]
    return invoke_skill("F6", "verified_fact", result, check, quote, value,
                      dependency=(context.authority.snapshot, context.authority.materials,
                                  context.authority.procedure_sources, periods, fact_id, item, check))


def _evaluate(result, check, quote, value):
    if not any(pair["utf16"]["quote"] == quote for pair in check["anchors"]):
        return dict(result, status="ANCHOR_MISMATCH")
    if any(source["verdict"] in {"CONFLICT", "CONTRADICTED"} for source in check["sources"]):
        return dict(result, status="CONFLICT", anchors=check["anchors"])
    if not check["all_necessary_supported"]:
        return dict(result, status="EVIDENCE_INSUFFICIENT", anchors=check["anchors"])
    return dict(result, status="VERIFIED", value=value, anchors=check["anchors"])
