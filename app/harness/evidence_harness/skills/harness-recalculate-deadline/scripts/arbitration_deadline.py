from datetime import timedelta
import re

from evidence_harness.core.calculation_inputs import field_value
from evidence_harness.legal.citations import parse_date
from evidence_harness.core.contracts import get_array, get_text, require
from evidence_harness.legal.legal_egress import identity_text
from evidence_harness.verification.procedure_review import (
    ARBITRATION_NOTICES, ARBITRATION_RULES, PROFILE_ERROR, finding, grounded, source_reference,
)
from evidence_harness.core.service_contracts import bounded_int, fields


def calculate_period(authority, evidence, profile, key, anchor, entry):
    raw = fields(entry, PROFILE_ERROR, ("kind", "notice", "institution", "recipient", "case_number", "period"),
                 ("asserted_deadline",))
    institution = get_text(raw["institution"], PROFILE_ERROR, 160)
    notice = source_reference(authority, evidence, raw["notice"], ARBITRATION_NOTICES)
    if notice is None:
        return finding(key, anchor, "INDETERMINATE", "PROCEDURAL_SOURCE_MISSING")
    text = evidence[notice["evidence_id"]].text
    served = field_value(text, "送达日期")
    if any(identity_text(field_value(text, label)) != identity_text(get_text(value, PROFILE_ERROR, 160))
           for label, value in (("送达对象", raw["recipient"]), ("仲裁机构", institution), ("仲裁案号", raw["case_number"]))) or not served:
        return finding(key, anchor, "INDETERMINATE", "NOTICE_SCOPE_UNCONFIRMED", references=[notice])
    event = parse_date(served, "NOTICE_DATE_UNCONFIRMED")
    candidates = []
    for value in get_array(profile["rules"], PROFILE_ERROR, 20):
        rule = fields(value, PROFILE_ERROR, ("source", "institution", "version", "from", "until", "period", "days"))
        start, stop = (parse_date(rule[field], PROFILE_ERROR) for field in ("from", "until"))
        require(start < stop, PROFILE_ERROR)
        if identity_text(get_text(rule["institution"], PROFILE_ERROR, 160)) == identity_text(institution) and (
                start <= event < stop and rule["period"] == raw["period"]):
            candidates.append(rule)
    if len(candidates) != 1:
        return finding(key, anchor, "INDETERMINATE", "RULE_VERSION_UNCONFIRMED", references=[notice])
    rule = candidates[0]
    reference = source_reference(authority, evidence, rule["source"], ARBITRATION_RULES)
    if reference is None:
        return finding(key, anchor, "INDETERMINATE", "INSTITUTION_RULE_SOURCE_MISSING", references=[notice])
    isolated = authority.procedure_sources.get(reference["evidence_id"])
    original = isolated.evidence.text if isolated else evidence[reference["evidence_id"]].text
    version = get_text(rule["version"], PROFILE_ERROR, 100)
    days = bounded_int(rule["days"], PROFILE_ERROR, 1, 365)
    clause = reference["quote"]
    if (field_value(original, "规则版本") != version or field_value(original, "生效日期") != rule["from"]
            or field_value(original, "仲裁机构") != institution or raw["period"] not in clause
            or not re.search(rf"(?<![\d]){days}[ \t]*日", clause)
            or not all(term in clause for term in ("送达次日", "自然日", "节假日不顺延"))):
        return finding(key, anchor, "INDETERMINATE", "RULE_CONTENT_UNCONFIRMED", references=[notice, reference])
    end = event + timedelta(days=days)
    asserted = raw.get("asserted_deadline")
    if asserted is not None:
        require(grounded(anchor["quote"], [asserted]), "PROCEDURE_VALUE_UNGROUNDED")
        asserted = parse_date(asserted, PROFILE_ERROR)
    matches = asserted is None or asserted == end
    return finding(key, anchor, "SUPPORTED" if matches else "CONTRADICTED",
                   "PERIOD_CALCULATED" if matches else "PERIOD_MISMATCH", references=[notice, reference],
                   event_date=event.isoformat(), deadline=end.isoformat(), rule_version=version, days=days)


def objection_timing(authority, evidence, key, anchor, entry):
    record = fields(entry, PROFILE_ERROR, ("kind", "submission", "hearing"), ("case_number",))
    submission = source_reference(authority, evidence, record["submission"], {"仲裁异议提交记录"})
    hearing = source_reference(authority, evidence, record["hearing"], {"仲裁庭审记录"})
    refs = [ref for ref in (submission, hearing) if ref]
    if len(refs) != 2:
        return finding(key, anchor, "INDETERMINATE", "OBJECTION_EVENT_MISSING", references=refs)
    submitted = evidence[submission["evidence_id"]].text
    held = evidence[hearing["evidence_id"]].text
    number = identity_text(field_value(submitted, "仲裁案号"))
    if (not number or identity_text(field_value(held, "仲裁案号")) != number
            or "case_number" in record and identity_text(record["case_number"]) != number):
        return finding(key, anchor, "INDETERMINATE", "OBJECTION_CASE_UNCONFIRMED", references=refs)
    first = parse_date(field_value(submitted, "提交日期"), "OBJECTION_DATE_UNCONFIRMED")
    second = parse_date(field_value(held, "首次开庭日期"), "HEARING_DATE_UNCONFIRMED")
    timing = "BEFORE" if first < second else "AFTER" if first > second else "SAME_DAY_UNCONFIRMED"
    # 只判断明确表述的时间先后。效力、管辖及同日先后仍交由律师复核。
    stated = re.fullmatch(r"仲裁异议在首次开庭([前后])提交[。.]?", anchor["quote"].strip())
    if stated and "case_number" in record and first != second:
        matches = (stated[1] == "前") == (first < second)
        return finding(key, anchor, "SUPPORTED" if matches else "CONTRADICTED",
                       "OBJECTION_ORDER_MATCH" if matches else "OBJECTION_ORDER_MISMATCH", references=refs,
                       submitted_on=first.isoformat(), first_hearing_on=second.isoformat(), timing=timing)
    return finding(key, anchor, "INDETERMINATE", "OBJECTION_TIMING_REVIEW", references=refs,
                   submitted_on=first.isoformat(), first_hearing_on=second.isoformat(), timing=timing)
