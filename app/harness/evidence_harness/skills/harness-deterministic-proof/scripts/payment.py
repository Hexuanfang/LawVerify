"""确定性交易证明。核对当前主张、授权原件、交易身份和反证。"""
import re
from importlib import import_module

from .conditions import ATTRIBUTED, NEGATIVE, OBLIGATION, PAID, RECEIVED, SOURCE_DOUBT
from ....core.payment_records import PAYMENT_SOURCE_KINDS as ELIGIBLE_KINDS, payment_record, payment_records


containing_sentence = import_module("...harness-source-projection.scripts.text_fields", __package__).containing_sentence


def local_payment(run, text, sources, *, check_id=None):
    """复用桌面本轮已核定的原件绑定，重新核对实际派发的主张及来源。"""
    proof = run.payment_proofs.get(run.fragment_id)
    if not proof or not run.settings.allow_model_transfer or run.clock() >= run.deadline:
        return None
    approved, fragment, source = proof
    if (check_id is not None and approved != check_id or text.rstrip("。.") != fragment.rstrip("。.")
            or sources.get(source.evidence_id) != source or run.private_evidence(source)):
        return None
    material = run.authority.materials.get(source.document.document_id)
    if not material or material.document != source.document or material.kind not in ELIGIBLE_KINDS:
        return None
    # 未分类原件只用于普通事实比对，不能替代指定材料类型的批准检查。
    if check_id is not None and material.kind == "未分类":
        return None
    target = payment_record(text)
    records = list(payment_records(source.text, path=source.document.path))
    if (not target or len(records) != 1 or records[0].identity != target.identity
            or source.text.strip() != source.text[slice(*records[0].span)]):
        return None
    start, end = records[0].span
    same = records[0].amount == target.amount
    reason = ("已核对同一笔交易的主体、日期、编号、用途、动作及金额，原件记录一致。" if same else
              "同一主体、日期、编号、款项用途及动作的记录金额与主张不一致。")
    reference = {**source.public(), "start": start, "end": end, "quote": source.text[start:end],
                 "relation": "SUPPORT" if same else "OPPOSE", "reason": reason}
    del reference["text"]
    return {"verdict": "SUPPORTED" if same else "CONTRADICTED", "coverage": "FULL" if same else "NONE",
            "references": [reference], "missing": [],
            "reason": reason, "assessment_complete": True, "search_status": "NOT_NEEDED"}



def verify_amount(run, claim, assessment, sources):
    if (run.authority is None or len(run.claims) != 1 or run.redactions or run.citation_spans
            or claim["quote"] != run.fragment or SOURCE_DOUBT.search(assessment["reason"])
            or any(SOURCE_DOUBT.search(value) for value in assessment["missing"])):
        return assessment
    target = payment_record(claim["quote"])
    statement = payment_record(claim["statement"])
    if not target or not statement or (target.identity, target.amount) != (statement.identity, statement.amount):
        return assessment
    refs = assessment["references"]
    if any(ref["relation"] != "SUPPORT" for ref in refs):
        return assessment
    if not refs and assessment["coverage"] != "NONE":
        return assessment
    matches = []
    unrelated = set()
    for source in sources.values():
        material = run.authority.materials.get(source.document.document_id)
        location = source.locator.get("location", {})
        if (material is None or material.document != source.document or run.private_evidence(source)
                or material.kind not in ELIGIBLE_KINDS or not isinstance(location, dict)
                or not isinstance(location.get("position"), str) or not location["position"].strip()):
            continue
        if ATTRIBUTED.search(source.text) or OBLIGATION.search(source.text) or SOURCE_DOUBT.search(source.text):
            continue
        records = list(payment_records(source.text, path=source.document.path))
        if records and len(records) == len(source.text.strip().splitlines()) and all(
                record.identity != target.identity for record in records):
            unrelated.add(source.evidence_id)
        for record in records:
            if record.identity == target.identity:
                matches.append((source, record))
    if any(ref["evidence_id"] in unrelated for ref in refs):
        reason = "引文对应其他交易，须补充本笔交易的独立原始记录。"
        refs = [{**ref, "relation": "CONTEXT", "reason": reason} if ref["evidence_id"] in unrelated else ref
                for ref in refs]
        supported = any(ref["relation"] == "SUPPORT" for ref in refs)
        assessment = {**assessment, "references": refs, "reason": reason, "missing": [reason],
                      "coverage": "PARTIAL" if supported else "UNCERTAIN",
                      "verdict": "PARTIAL" if supported else "INDETERMINATE"}
    if not matches or len(matches) + len(refs) > 200:
        return assessment
    # 只对明确引用的同一记录补齐支持。即使模型漏引，也保留同一事件的金额反证。
    verified = []
    for source, record in matches:
        start, end = record.span
        cited = any(ref["relation"] == "SUPPORT" and ref["evidence_id"] == source.evidence_id and ref["start"] <= start
                    and end <= ref["end"] for ref in refs)
        same = record.amount == target.amount
        if same and not cited:
            continue
        reason = ("原文记载的主体、日期、编号、款项用途、动作及金额一致。" if same else
                  "同一主体、日期、编号、款项用途及动作的记录金额与主张不一致。")
        verified.append({"evidence_id": source.evidence_id, "document_id": source.document.document_id,
                         "document_version": source.document.document_version, "locator": source.locator,
                         "start": start, "end": end, "quote": source.text[start:end],
                         "relation": "SUPPORT" if same else "OPPOSE", "reason": reason})
    if not verified:
        return assessment
    retained = [ref for ref in refs if ref["relation"] == "CONTEXT" or not any(
        match["evidence_id"] == ref["evidence_id"] and ref["start"] <= match["start"]
        and match["end"] <= ref["end"] for match in verified)]
    relations = {ref["relation"] for ref in verified + retained} - {"CONTEXT"}
    if relations == {"SUPPORT"}:
        if (len(refs) != 1 or len(matches) != 1 or assessment["coverage"] != "PARTIAL"
                or not re.search(r"数值|金额|空格|数字", assessment["reason"])
                or not re.search(r"(?<=[0-9０-９])[ \t\u3000](?=[0-9０-９])", verified[0]["quote"])):
            return assessment
        verdict, coverage = "SUPPORTED", "FULL"
    elif relations == {"OPPOSE"}:
        verdict, coverage = "CONTRADICTED", "NONE"
    else:
        verdict, coverage = "CONFLICT", "PARTIAL"
    return {**assessment, "references": verified + retained, "verdict": verdict, "coverage": coverage,
            "missing": [], "reason": verified[-1]["reason"]}


def apply_payment_scope(fragment, claim, assessment, evidence):
    if not any(ref["relation"] == "SUPPORT" for ref in assessment["references"]):
        return assessment
    assertion = claim["quote"]
    if ATTRIBUTED.search(containing_sentence(fragment, claim["start"], claim["end"])):
        return assessment

    negative = bool(NEGATIVE.search(assertion))
    if not negative and not PAID.search(assertion):
        return assessment

    missing = ("请补充同一债务在相关期间、账户和渠道的完整付款记录。" if negative else
               "请补充能证明该笔资金实际支付或交付的记录。")
    references = []
    changed = False
    for ref in assessment["references"]:
        if ref["relation"] == "SUPPORT":
            item = evidence[ref["evidence_id"]]
            source = containing_sentence(item.text, ref["start"], ref["end"])
            limited = ATTRIBUTED.search(source) or (OBLIGATION.search(source) and not RECEIVED.search(source))
            if negative or limited:
                reason = "该材料无法证明完整付款范围。" if negative else "该句只记载约定或当事人说法。"
                ref = {**ref, "relation": "CONTEXT", "reason": reason}
                changed = True
        references.append(ref)

    if not changed:
        return assessment
    supported = any(ref["relation"] == "SUPPORT" for ref in references)
    opposed = any(ref["relation"] == "OPPOSE" for ref in references)
    verdict = ("CONFLICT" if supported else "CONTRADICTED") if opposed else ("PARTIAL" if supported else "INDETERMINATE")
    return {**assessment, "verdict": verdict, "coverage": "PARTIAL" if supported else "UNCERTAIN",
            "references": references, "missing": list(dict.fromkeys([missing, *assessment["missing"]]))[:20],
            "reason": missing, "search_hint": "付款记录" if negative else "实际支付"}
