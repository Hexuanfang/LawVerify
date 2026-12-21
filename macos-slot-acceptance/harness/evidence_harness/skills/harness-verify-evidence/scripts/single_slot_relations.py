"""单槽候选的保守关系核对，只使用已选的可回切原文。"""
import re

from .evidence_rules import (
    ACTUAL_REFUND_ASSERTION, ACTUAL_REFUND_RECEIPT, HISTORICAL_REFUND_REFUSAL,
    ATTRIBUTED, BEFORE_NONPAYMENT, BEFORE_SETTLEMENT, PARTIAL_REFUND,
    REFUND_BENEFICIARY, REFUND_PARTY, FIRST_INSTALLMENT, NEGATED_REFUND_ORDER, date_keys, quantity_keys, source_words,
    explicit_completed_payment,
)
from .support_relations import AWARD_RESULT, SETTLEMENT_FORMATION, award_result_present


REFUND_ORDER = re.compile(r"退还|返还|退款|退费")
NONPERFORMANCE = re.compile(r"拒绝|不予|拖延|拖欠|尚未|仍未|未(?:实际)?(?:退还|返还|退款|退费|履行)|没有(?:实际)?(?:退还|返还|退款|退费)")
REFUND_DELAY = re.compile(r"拖延(?:办理|进行)?(?:退款|退费)|(?:退款|退费)(?:请求)?(?:未果|无果)")
CUTOFF = re.compile(r"截至|截止|直到|直至|至今|迄今|从未|(?:此后|之后)[^。；]{0,12}(?:均未|一直未|始终未)")
PAYMENT = re.compile(r"支付|付款|转账|充值|收款|到账")
COUNT = re.compile(r"(?:共计|合计|总计|共|分)\s*([0-9]+)\s*(?:笔|次)")
PAYMENT_ACTOR = re.compile(r"^([\u4e00-\u9fff]{1,25}?)(?:已(?:经)?(?:实际)?|实际)?(?:支付|付款|转账|充值|收款)")
COURT_BODY = re.compile(r"^(?:人民法院|法院|本院|仲裁庭|本庭)(?:依法|最终)?(?P<body>(?:判令|判决|裁决|裁定)[^。；\n]+)[。]?$" )
LEGAL_BASIS_BODY = re.compile(r"^(?:依据|依照)[^。；\n]{1,100}(?:规定|条)[，,]\s*(?P<body>(?:判令|判决|裁决|裁定)[^。；\n]+)[。]?$" )
REQUEST_CONTEXT = re.compile(r"请求|诉请|主张|要求|申请|建议|拟|应判|假设|如果|希望|当事人认为")
JUDICIAL_REASONING = re.compile(r"^(?:本案中|法院认为|本院认为|法院查明|本院查明|经审理查明|经审理认为)")
BEFORE_CONTINUOUS = re.compile(r"始终|一直|截至|截止|持续|从未|迄今|至今|整个期间|仍未")


def candidate_semantic_hints(statement, anchors):
    """仅标注待模型审查的授权原文跨度，不预先判定其证明关系。"""
    hints = {}
    payer = re.match(REFUND_PARTY, statement)
    beneficiary = REFUND_BENEFICIARY.search(statement)
    if payer and beneficiary and PARTIAL_REFUND.search(statement) and date_keys(statement):
        name, recipient = payer[0], beneficiary[0]
        candidates = [span_id for span_id, anchor in anchors.items()
                      if name in anchor["quote"] and recipient in anchor["quote"]
                      and re.search(r"预付|预存|支付|消费|退款|退还|费用", anchor["quote"])
                      and not ATTRIBUTED.search(anchor["quote"])]
        if candidates:
            hints["refund_identity_context_candidates"] = candidates
    if payer and date_keys(statement) and re.search(FIRST_INSTALLMENT + r"退款", statement):
        obligation = re.compile(rf"{re.escape(payer[0])}[^。；]{{0,25}}(?:退还|返还|退付)")
        candidates = [span_id for span_id, anchor in anchors.items()
                      if obligation.search(anchor["quote"]) and re.search(r"判决|判令|裁决|协议|约定", anchor["quote"])
                      and not (ATTRIBUTED.search(anchor["quote"]) or REQUEST_CONTEXT.search(anchor["quote"])
                               or NEGATED_REFUND_ORDER.search(anchor["quote"]))]
        if candidates:
            hints["first_refund_obligation_candidates"] = candidates
    if BEFORE_SETTLEMENT.search(statement) and BEFORE_NONPAYMENT.search(statement) and not BEFORE_CONTINUOUS.search(statement):
        nonpayment = [span_id for span_id, anchor in anchors.items() if BEFORE_NONPAYMENT.search(anchor["quote"])]
        settlement = [span_id for span_id, anchor in anchors.items() if SETTLEMENT_FORMATION.search(anchor["quote"])]
        transition = [span_id for span_id, anchor in anchors.items()
                      if re.search(r"之后|随后|继而|诉前|保全|进一步协商|多轮协商", anchor["quote"])]
        if nonpayment and settlement:
            hints["earlier_nonperformance_candidates"] = nonpayment
            hints["settlement_formation_candidates"] = settlement
            if transition:
                hints["chronology_bridge_candidates"] = transition
    if COURT_BODY.fullmatch(statement.strip()):
        candidates = [span_id for span_id, anchor in anchors.items() if award_result_present(anchor["quote"])
                      and not REQUEST_CONTEXT.search(anchor["quote"]) and not ATTRIBUTED.search(anchor["quote"])]
        if candidates:
            hints["explicit_disposition_candidates"] = candidates
    return hints


def exact_disposition_assessment(claim, row, references, by_alias):
    """以完整裁判动作的实际引文核对模型遗漏，不借用推测出的结果。"""
    statement = claim["statement"].strip()
    target = COURT_BODY.fullmatch(statement)
    if (not target or claim["quote"].strip().rstrip("。") != statement.rstrip("。")
            or row["coverage"] == "FULL" or any(ref["relation"] == "OPPOSE" for ref in references)
            or any(ref["relation"] == "OPPOSE" for ref in claim.get("references", []))):
        return None
    for ref in references:
        quote = ref["quote"].strip()
        excerpt = COURT_BODY.fullmatch(quote)
        legal_basis = LEGAL_BASIS_BODY.fullmatch(quote)
        actual = excerpt or legal_basis
        source = by_alias.get(ref["evidence_id"])
        if (not actual or not source or actual["body"] != target["body"] or not award_result_present(quote)
                or source.text[ref["start"]:ref["end"]] != ref["quote"]
                or REQUEST_CONTEXT.search(source.text[:ref["end"]]) or ATTRIBUTED.search(source.text[:ref["end"]])):
            continue
        if legal_basis:
            # 无法院主体前缀的法律依据句，要求已选审理段落明确对应同一金额及责任方。
            amounts = set(quantity_keys(statement))
            if (len(amounts) != 1 or not {"原告", "被告"} <= set(re.findall(r"原告|被告", statement))
                    or not any(other["relation"] == "CONTEXT" and JUDICIAL_REASONING.search(other["quote"].strip())
                               and not REQUEST_CONTEXT.search(other["quote"]) and not ATTRIBUTED.search(other["quote"])
                               and amounts == set(quantity_keys(other["quote"]))
                               and all(role in other["quote"] for role in ("原告", "被告"))
                               and re.search(r"被告[^。；]{0,36}(?:退还|返还|给付|支付|赔偿)[^。；]{0,20}原告", other["quote"])
                               for other in references if other is not ref)):
                continue
        reason = "可定位的实际裁判处理结果逐字覆盖完整主张。"
        return {**row, "coverage": "FULL", "reason": reason, "missing": [],
                "references": [{**other, "relation": "SUPPORT", "reason": reason} if other is ref else other
                               for other in references]}
    return None


def refund_context(statement, quote):
    if not ACTUAL_REFUND_ASSERTION.search(statement):
        return None
    if AWARD_RESULT.search(quote) and REFUND_ORDER.search(quote) and not (
            NONPERFORMANCE.search(quote) or ACTUAL_REFUND_RECEIPT.search(quote)):
        return "裁判仅记载退款义务，未记载相反的实际退款事实。"
    target_dates, cited_dates = date_keys(statement), date_keys(quote)
    if (len(target_dates) == 1 and len(cited_dates) == 1
            and all(target_dates[0]) and all(cited_dates[0]) and cited_dates[0] < target_dates[0]
            and not CUTOFF.search(quote)
            and (HISTORICAL_REFUND_REFUSAL.search(quote) or REFUND_DELAY.search(quote))):
        return "该退款争议记录早于所核实际退款日期，且没有覆盖该日的截止记载。"
    return None


def contradictory_payment_support(statement, references):
    """已有反证且两处引文都明确记载相同交易的相反总笔数，消除重复的错误支持。"""
    counts = COUNT.findall(statement)
    amounts = set(quantity_keys(statement))
    actor = PAYMENT_ACTOR.match(statement)
    if len(counts) != 1 or len(amounts) != 1 or actor is None:
        return set()
    name = actor[1]
    object_words = source_words(re.split(r"\d", statement[actor.end():], maxsplit=1)[0])
    if not object_words:
        return set()

    def opposite_count(ref):
        quote = ref["quote"]
        observed = COUNT.findall(quote)
        if (name in quote and PAYMENT.search(quote) and amounts <= set(quantity_keys(quote))
                and len(observed) == 1 and observed[0] != counts[0]):
            return observed[0]
        return None

    confirmed = {opposite_count(ref) for ref in references if ref["relation"] == "OPPOSE"} - {None}
    return {index for index, ref in enumerate(references)
            if ref["relation"] == "SUPPORT" and opposite_count(ref) in confirmed
            and len(object_words & source_words(ref["quote"])) >= min(2, len(object_words))}


def check_single_slot_relations(statement, references, by_alias=None):
    contradictory = contradictory_payment_support(statement, references)
    checked = []
    for index, ref in enumerate(references):
        if (by_alias and ref["relation"] != "OPPOSE"
                and explicit_completed_payment(statement, ref, by_alias.get(ref["evidence_id"]))):
            checked.append({**ref, "relation": "OPPOSE", "reason": "该原文明确记载同一付款义务已全部实际履行。"})
            continue
        gap = refund_context(statement, ref["quote"]) if ref["relation"] == "OPPOSE" else None
        if index in contradictory:
            gap = "同一付款的明确总笔数与主张相反，该引文不能作为支持。"
        checked.append({**ref, "relation": "CONTEXT", "reason": gap} if gap else ref)
    return checked
