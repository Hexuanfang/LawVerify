"""恢复普通事实核验中模型漏选的精确实际付款原文跨度。"""
from datetime import date
from decimal import Decimal
import re

from evidence_harness.core.contracts import get_array, get_text
from evidence_harness.core.transaction_record import project_transaction_record, transaction_record_spans
from evidence_harness.verification.procedure_review import source_pages
from .evidence_rules import ATTRIBUTED, REFUND_PARTY, date_keys


ACTUAL_TRANSACTION = re.compile(
    rf"(?P<payer>{REFUND_PARTY})(?:于|在)"
    r"(?P<year>[0-9]{4})年(?P<month>[0-9]{1,2})月(?P<day>[0-9]{1,2})日"
    rf"(?:实际|已(?:经)?(?:实际)?)(?:向{REFUND_PARTY})?(?:支付|给付|转账支付)"
    r"(?:合同|订单|项目)(?:编号[为：:]?)?(?P<identifier>[A-Za-z0-9][A-Za-z0-9._/-]{1,30})"
    r"(?:项下)?(?:货款|工程款|服务费|预付款|定金|价款|租金)"
    r"(?:人民币)?(?P<amount>[0-9]+(?:\.[0-9]{1,2})?)元"
)
ABSENCE = re.compile(r"未(?:找到|发现|检索到|见到)|无(?:关于|相关|对应|相应)|没有(?:找到|相关|对应)")
SOURCE_DOUBT = re.compile(r"真实性|伪造|篡改|签章|签名|来源不明|单方陈述|当事人称|自称|仅(?:为|是).{0,12}约定|不认可|不承认|无法确认|不足以|缺少原件|缺乏原件")
ELIGIBLE_KINDS = {"银行回单", "银行流水", "货款分配流水", "未分类"}


def full_sentence(text):
    return text.strip().removesuffix("。").removesuffix(".").strip()


def actual_payment(text):
    event = ACTUAL_TRANSACTION.fullmatch(text)
    if (event is None or ATTRIBUTED.search(text) or SOURCE_DOUBT.search(text)
            or re.search(r"称|主张|假设|如果|拟|认为|尚未", event["payer"])
            or not any(char.isdigit() for char in event["identifier"])):
        return None
    try:
        date(int(event["year"]), int(event["month"]), int(event["day"]))
    except ValueError:
        return None
    return event if Decimal(event["amount"]) > 0 else None


def recover_exact_payment(run, claim, row, references, by_alias, anchors):
    """仅补齐已审全材料中独立、完整且不存在竞争记录的同一实际付款。"""
    if (row.get("coverage") != "NONE" or references or claim.get("references")
            or run.authority is None or len(run.claims) != 1):
        return None
    statement = full_sentence(claim["statement"])
    event = actual_payment(statement)
    if event is None or statement != full_sentence(claim["quote"]) or statement != full_sentence(run.fragment):
        return None
    reason = get_text(row.get("reason"), "INVALID_ASSESSMENT")
    if not ABSENCE.search(reason) or SOURCE_DOUBT.search(reason):
        return None
    # 原始模型字段仍须校验，补齐后的回包还会进入既有全量审查和引证验证。
    for missing in get_array(row.get("missing"), "INVALID_ASSESSMENT", 20):
        get_text(missing, "INVALID_ASSESSMENT", 500)
    identifier = re.compile(rf"(?<![A-Za-z0-9._/-]){re.escape(event['identifier'])}(?![A-Za-z0-9._/-])",
                            re.IGNORECASE)
    day = (int(event["year"]), int(event["month"]), int(event["day"]))
    candidates = set()
    for alias, source in by_alias.items():
        if full_sentence(source.text) == statement:
            material = run.authority.materials.get(source.document.document_id)
            location = source.locator.get("location", {})
            if (material is not None and material.document == source.document
                    and material.kind in ELIGIBLE_KINDS and not run.private_evidence(source)
                    and isinstance(location, dict)
                    and (isinstance(location.get("position"), str) and location["position"].strip()
                         or source_pages(source.locator))):
                candidates.add(alias)
        elif identifier.search(source.text) or (
                event["payer"] in source.text and re.search(r"付款|支付|给付|转账|到账|收款", source.text)
                and any((year is None or year == day[0]) and month == day[1]
                        and (date_part is None or date_part == day[2])
                        for year, month, date_part in date_keys(source.text))):
            # 同交易其他记录或同主体同日另一付款记录可能改变证明关系，继续待核。
            return None
    for anchor in anchors.values():
        if anchor["evidence_id"] in candidates and full_sentence(anchor["quote"]) == statement:
            reason = "已审查的独立材料完整原文记载同一付款主体、交易编号、日期和实际支付金额。"
            return {**row, "coverage": "FULL", "reason": reason, "missing": [],
                    "references": [{**anchor, "relation": "SUPPORT", "reason": reason}]}
    return None


def numbered_record_references(run, record, by_alias, *, require_classified=False):
    """同一明确编号记录的原始位置及差额；含歧义身份、当事人陈述等情况交回语义核验。"""
    if run.authority is None:
        return []
    identifier = re.compile(rf"(?<![A-Za-z0-9._/-]){re.escape(record.identifier)}(?![A-Za-z0-9._/-])", re.I)
    result = []
    for alias, source in by_alias.items():
        if not identifier.search(source.text):
            continue
        material = run.authority.materials.get(source.document.document_id)
        location = source.locator.get("location", {})
        if (material is None or material.document != source.document or material.kind not in ELIGIBLE_KINDS
                or require_classified and material.kind == "未分类"
                or run.private_evidence(source) or ATTRIBUTED.search(source.text) or SOURCE_DOUBT.search(source.text)
                or not isinstance(location, dict) or not (location.get("position") or source_pages(source.locator))):
            return []
        records = [(start, end, item) for start, end, item in transaction_record_spans(source.text)
                   if item.identifier == record.identifier]
        if not records or any(item.identity != record.identity for _, _, item in records):
            return []
        for start, end, item in records:
            relation = "SUPPORT" if item.amount == record.amount else "OPPOSE"
            reason = ("原件完整记录的主体、日期、编号、事项及人民币金额均一致。" if relation == "SUPPORT" else
                      "原件完整记录的主体、日期、编号及事项一致，但同一记录的人民币金额不同。")
            result.append({"evidence_id": alias, "start": start, "end": end, "quote": source.text[start:end],
                           "relation": relation, "reason": reason})
    return result


def recover_numbered_record(run, claim, row, references, by_alias):
    """对已审查全部候选的模型回包，校正唯一明确编号记录的金额关系。"""
    if len(run.claims) != 1 or claim.get("references") or row.get("coverage") not in {"FULL", "PARTIAL", "NONE", "UNCERTAIN"}:
        return None
    record = project_transaction_record(claim["statement"])
    if (record is None or record != project_transaction_record(claim["quote"])
            or record != project_transaction_record(run.fragment)):
        return None
    reason = get_text(row.get("reason"), "INVALID_ASSESSMENT")
    if SOURCE_DOUBT.search(reason):
        return None
    for missing in get_array(row.get("missing"), "INVALID_ASSESSMENT", 20):
        get_text(missing, "INVALID_ASSESSMENT", 500)
    recovered = numbered_record_references(run, record, by_alias)
    if not recovered:
        return None
    matched = {reference["evidence_id"] for reference in recovered}
    for reference in references:
        if reference.get("relation") not in {"SUPPORT", "OPPOSE", "CONTEXT"}:
            return None
        get_text(reference.get("reason"), "INVALID_EVIDENCE_REFERENCE")
        if reference["relation"] != "CONTEXT" and reference["evidence_id"] not in matched:
            return None
    support = any(reference["relation"] == "SUPPORT" for reference in recovered)
    oppose = any(reference["relation"] == "OPPOSE" for reference in recovered)
    if row["coverage"] == "FULL" and support and not oppose:
        return None
    return {**row, "coverage": "FULL" if support else "NONE", "missing": [],
            "reason": "同一编号原始记录的完整字段已核对，保留实际支持和反证。",
            "references": recovered + [reference for reference in references if reference["relation"] == "CONTEXT"]}
