from datetime import timedelta
import re

from evidence_harness.core.calculation_inputs import DATE, checked_line, evidence_reference, field_value
from evidence_harness.legal.citations import parse_date
from evidence_harness.core.contracts import HarnessError, get_array, get_text, require
from evidence_harness.legal.legal_egress import identity_text
from evidence_harness.core.service_contracts import bounded_int, fields


DEADLINE = re.compile(rf"[ \t]*上诉期限[ \t]*[：:][ \t]*(?P<date>{DATE}|待核验|待复算)[ \t]*。?[ \t]*")
JUDGMENT_TYPES = {"民事判决书", "民事裁定书"}
RECEIPT_TYPES = {"送达回证", "民事送达回证"}


def calculate_deadline(profile, scope, served_on, decision_type):
    code = "INVALID_APPEAL_DEADLINE_PROFILE"
    rule = fields(profile.get("rule"), code, ("rule_id", "version", "authority_url", "effective_from", "effective_until", "days"))
    days = fields(rule["days"], code, JUDGMENT_TYPES)
    calendar = fields(profile.get("calendar"), code, ("version", "from", "until", "closed_dates"))
    for value in (rule["rule_id"], rule["version"], rule["authority_url"], calendar["version"]):
        get_text(value, code, 400)
    require(rule["version"] == scope.rule_version, code)
    first, last = (parse_date(calendar[key], code) for key in ("from", "until"))
    effective_from, effective_until = (parse_date(rule[key], code) for key in ("effective_from", "effective_until"))
    if not effective_from <= served_on <= effective_until:
        return None, "当前送达日期缺少适用的已评审期限规则。"
    closed = {parse_date(value, code) for value in get_array(calendar["closed_dates"], code, 366)}
    require(first <= last and all(first <= day <= last for day in closed), code)
    length = bounded_int(days[decision_type], code, 1, 365)
    nominal = served_on + timedelta(days=length)
    end = nominal
    while end in closed:
        end += timedelta(days=1)
    if not first <= nominal <= end <= last:
        return None, "请补充覆盖期满日及顺延日期的已核休假日历。"
    return (end, nominal, length, rule["rule_id"], rule["version"], calendar["version"]), None


def appeal_deadline_check(context, procedure, fragment, evidence, *, fragment_start=None, bound_fields=None, detailed=False):
    match = DEADLINE.fullmatch(fragment)
    if procedure != {"track": "litigation", "stage": "second_instance"} or match is None:
        return None
    claim = {"claim_id": "c1", "start": 0, "end": len(fragment), "quote": fragment,
             "statement": "上诉期限复算", "search_status": "NOT_RUN", "assessment_complete": True}

    def gap(reason):
        return {**claim, "verdict": "INDETERMINATE", "reason": reason, "missing": [reason], "references": []}

    scope = context.authority
    profile = context.profile_section("appeal_deadline")
    if not profile or profile.get("document_type") != "appeal" or profile.get("scope") != "ordinary_domestic_civil":
        return gap("请确认该文书为试点范围内的境内普通民事上诉状，并加载已评审期限规则。")
    if not checked_line(scope.text, fragment, fragment_start):
        return gap("请提供能在当前上诉状版本唯一回查的上诉期限原文。")
    party = bound_fields["appellant"] if bound_fields is not None else field_value(scope.text, "上诉人")
    case_number = identity_text(bound_fields["case_number"] if bound_fields is not None else field_value(scope.text, "原审案号"))
    if not party or not case_number:
        return gap("请确认当前上诉状中的上诉人和原审案号。")

    decisions, receipts = [], []
    for item in evidence:
        material = scope.materials.get(item.document.document_id)
        if not material or material.document != item.document or identity_text(field_value(item.text, "案号")) != case_number:
            continue
        if material.kind in JUDGMENT_TYPES and field_value(item.text, "裁判类型") == material.kind and field_value(item.text, "可上诉") == "是":
            decisions.append((item, material.kind))
        elif material.kind in RECEIPT_TYPES and field_value(item.text, "受送达人") == party:
            receipts.append(item)

    if len(decisions) != 1:
        return gap("请补充或确认与原审案号匹配、可上诉的一审裁判原文。")
    decision, decision_type = decisions[0]
    dates = {}
    for item in receipts:
        text = item.text
        if (field_value(text, "送达文书") != decision_type or field_value(text, "送达方式") != "直接送达"
                or field_value(text, "签收状态") != "已签收"):
            continue
        try:
            day = parse_date(field_value(text, "送达日期"), "INVALID_SERVICE_DATE")
        except HarnessError:
            continue
        dates.setdefault(day, item)
    if not dates:
        return gap("缺少该上诉人签收对应一审裁判的有效送达回证。")
    if len(dates) != 1:
        return gap("该上诉人的送达回证日期不一致，请核实有效送达日。")

    served_on, receipt = next(iter(dates.items()))
    stated = match["date"]
    try:
        stated = None if stated in {"待核验", "待复算"} else parse_date(stated, "INVALID_STATED_DEADLINE")
        result, missing = calculate_deadline(profile, scope.snapshot, served_on, decision_type)
    except (HarnessError, OverflowError):
        return gap("请核对文书所列日期、适用期限规则版本和休假日历。")
    if missing:
        return gap(missing)
    end, nominal, length, rule_id, version, calendar = result
    supported = stated is None or stated == end
    relation = "SUPPORT" if supported else "OPPOSE"
    reason = f"{served_on} 签收，送达当天不计入，按 {length} 日计算至 {nominal}。"
    reason += f"休假顺延至 {end}。" if nominal != end else f"复算截止日为 {end}。"
    if not supported:
        reason += f"文书填写的 {stated} 与复算不一致。"
    reason += f" 规则 {rule_id}（{version}），日历 {calendar}。"
    result = {**claim, "verdict": "SUPPORTED" if supported else "CONTRADICTED", "reason": reason, "missing": [],
            "references": [evidence_reference(decision, "可上诉", relation, "确认裁判类型和可上诉性。"),
                           evidence_reference(receipt, "送达日期", relation, "核对与上诉人及原审裁判一致的签收日期。")]}
    if detailed:
        result["calculation"] = {"rule_id": rule_id, "rule_version": version, "calendar_version": calendar,
                                 "inputs": {"case_number": case_number, "appellant": party, "served_on": served_on.isoformat(),
                                            "decision_type": decision_type, "days": length, "nominal": nominal.isoformat()},
                                 "calculated": end.isoformat(), "asserted": stated.isoformat() if stated else None,
                                 "difference_days": (end - stated).days if stated else None}
    return result
