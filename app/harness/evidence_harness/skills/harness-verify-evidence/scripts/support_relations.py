"""发现实际支持引文中尚未解释的肯否定、责任归属和证明范围差异。"""

import re
from unicodedata import normalize


CLAUSE = re.compile(r"[。！？；;\n\r]|[，,](?!\d)|(?<!\d)[，,]")
NEGATION = re.compile(r"(?:尚未|并未|亦未|也未|未能|未曾|未|没有|拒绝|无法|不能|不得|不予|不)$")
NEGATIVE_PREFIX = re.compile(
    r"(?:尚未|并未|亦未|也未|未能|未曾|未|没有|拒绝|无法|不能|不得|不予)"
    r"[^。！？；，,\n]{0,36}$"
)
REFUND_EVENT = re.compile(r"退还|返还|退费|退款")
UNCONSUMED_REFUND_OBJECT = re.compile(r"(?:尚未|未)(?:实际)?(?:消费|使用)(?=的?(?:部分|费用|服务|预付款|余额|款项))")
EVENTS = (
    (re.compile(r"签署|签订|订立|签下|办理"), re.compile(r"合同|协议|订单|采购大单")),
    (re.compile(r"(?:竣工)?验收"), None),
    (re.compile(r"确认|理解"), re.compile(r"条款|免责|保险人|投保人")),
    (re.compile(r"说明|提示"), re.compile(r"条款|免责|保险人|投保人")),
    (REFUND_EVENT, None),
    (re.compile(r"(?:承担|负担|属于|属)(?:[^。；，\n]{0,18})?(?:保证|担保)责任"), None),
)
PAYMENT_TOPIC = re.compile(r"付款|支付|转账|工程款|价款|还款")
BELONGS = re.compile(r"(?:均|都|全部)(?:属于|属|系|为)|(?:付款|款项)(?:为|属于|属)(?:本案|本合同)")
UNRELATED = re.compile(r"无关联性|无关(?:联)?|无法认定[^。；]{0,45}(?:为|属于)[^。；]{0,20}(?:付款|价款)|不属于本案")
UNCONDITIONAL = re.compile(r"无条件|不附条件|无需满足[^。；]{0,15}条件|不需满足[^。；]{0,15}条件")
CONDITION = re.compile(r"只有[^。；]{0,160}(?:才|方可)|条件未满足|尚未[^。；]{0,20}条件|(?:开具|提交|交付|验收)[^。；]{0,28}后(?:\d|[一二三四五六七八九十]|方|才|支付|给付)")
REFUND = re.compile(r"退费|退款|返还|退还")
EARLIER_REFUND = re.compile(r"(?:在|于)?(?P<event>(?:退还|返还|退款|退费)[^，。；]{1,45}?)(?:之后|后)[，,]?(?:便|即|就|遂)?不再(?:继续|进行)?(?:退款|退费|退还|返还)")
INTEREST = re.compile(r"利息|违约金|收益")
OPEN_END = re.compile(r"(?:至|到)(?:实际)?(?:清偿|履行|支付|付款|付清)(?:之|的)?日")
FIXED_END = re.compile(r"(?:至|到)[12]\d{3}年\d{1,2}月\d{1,2}日(?:止|为止)")
SETTLEMENT_EVENT = re.compile(r"支付完毕|付清|结清|清偿完毕")
FULL_SETTLEMENT = re.compile(r"(?:已(?:经)?(?:实际)?|实际|全部|全额)(?:支付完毕|付清|结清|清偿完毕)|支付完毕|清偿完毕")
UNPAID = re.compile(r"(?:尚欠|仍欠|未付|欠款|剩余[^。；]{0,15}款)[^。；]{0,35}(?:支付|给付|承担|责任)|(?:给付|支付)[^。；]{0,25}(?:剩余|欠付|拖欠)[^。；]{0,15}款")
AWARD_PAYMENT = re.compile(r"(?:裁决书|判决书)送达[^。；]{0,50}(?:支付|给付|清偿)")
NO_PAYMENT_ORDER = re.compile(r"(?:未(?:要求|判令|裁决)|没有要求|无需|不必)[^。；]{0,35}(?:支付|给付|偿还)[^。；]{0,20}(?:欠款|工程款|债务)")
FULL_INVOICE = re.compile(r"(?:提交|开具|提供)(?:了)?(?:全额|全部)发票|(?:全额|全部)发票(?:已(?:经)?)?(?:提交|开具|提供)")
INVOICE_FUTURE = re.compile(r"(?:应当|应|须|需|约定|要求)[^。；，]{0,24}(?:全额|全部)发票")
AWARD_CLAIM = re.compile(r"(?:法院|本院|仲裁庭|本庭|裁决|判决|判令)[^。；]{0,50}(?:支持|判令|认定|返还|退还|退款|给付)")
AWARD_OUTCOME = r"(?=[^。；;]{1,60}(?:支付|给付|返还|退还|赔偿|解除|驳回|撤销|维持))"
AWARD_RESULT = re.compile(r"(?:法院|本院|仲裁庭|本庭)[^。；]{0,35}(?:查明|认为|认定|判令|裁决|判决|裁定|不予支持)|(?:判决书|裁决书)送达|判决如下|裁决如下|驳回[^。；]{0,30}请求|(?:予以|不予)支持"
                          rf"|(?:^|[，,。；;\n])\s*(?:(?:最终|依法|并|因此|故|据此)(?:判决|判令|裁定|裁决)|判决确认){AWARD_OUTCOME}"
                          rf"|(?:依据|依照)[^。；;\n]{{0,100}}(?:规定|条)[，,]\s*(?:判令|判决|裁定|裁决){AWARD_OUTCOME}"
                          r"|(?:^|[。；;\n])\s*(?:最终|依法)?(?:判决|判令|裁定|裁决)(?:如下)?\s*[：:]")
REQUESTED_RULING = re.compile(r"(?:请求|诉请|要求|申请)[^，。；\n]{0,24}$")
NUMBERED_RESULT = re.compile(r"(?:^|[。；\n])\s*(?:[一二三四五六七八九十]+[、.．]|\d+[、.．])[^。；\n]{0,70}(?:支付|给付|返还|退还|退款|赔偿|驳回)")
REQUEST = re.compile(r"请求|主张|诉请")
AWARD_LIMIT = re.compile(r"不予支持|驳回[^。；]{0,25}(?:其他|其余|全部)?[^。；]{0,8}请求")
FULL_REQUEST = re.compile(r"(?:支持|返还|退还|退款|给付|支付|赔偿)[^。；，]{0,15}(?:全额|全部|所有)|(?:全额|全部|所有)[^。；，]{0,15}(?:支持|返还|退还|退款|给付|支付|赔偿)")
RESPONSIBILITY = re.compile(
    r"(?P<actor>[^。；，,：:\n]{1,45}?)(?P<role>承担(?:事故的?)?全部责任|负全部责任|负全责|全责|无责任|无责)"
)
SETTLEMENT_PHASE = re.compile(r"(?:达成|签订|签署)(?:[^，。；]{0,18})?(?:和解|调解)协议(?:之)?(?P<phase>前|后)")
EARLIER_AGREEMENT = re.compile(r"(?:达成|签订|签署)[^，。；]{0,15}(?:赔偿|购销|买卖|承包|运输|租赁|投资)协议")
SETTLEMENT_MENTION = re.compile(r"(?:和解|调解)协议")
PAYMENT_OBLIGATION = re.compile(r"付款义务|支付义务|给付义务|付款|支付|给付|清偿|欠款")
SETTLEMENT_FORMATION = re.compile(r"(?:达成|签订|签署)[^，。；]{0,18}(?:和解|调解)协议")
NONPAYMENT_EVENT = re.compile(r"(?:未|没有)(?:按[^，。；]{0,12})?(?:履行[^，。；]{0,10}(?:付款|支付|给付)义务|支付|付款|给付|清偿)|尚欠|仍欠|拖欠")
EXECUTION_SETTLEMENT_AFTER = re.compile(r"执行和解(?:协议)?(?:签订|达成|完成)?(?:之)?后")
EXECUTION_WAGE_DISCOVERY = re.compile(r"受理[^。；]{0,45}执行案件?[^。；]{0,100}(?:发现|查明)[^。；]{0,25}(?:欠薪|拖欠[^。；]{0,12}工资)")
UNPAID_WAGE = re.compile(r"(?:仍未|尚未|没有|未)(?:支付|发放|兑付|清偿)|(?:仍|尚)?拖欠")


def event_signs(text, event):
    signs = set()
    for clause in CLAUSE.split(text):
        for match in event.finditer(clause):
            before = clause[:match.start()]
            if event is REFUND_EVENT:
                # 未消费或未使用限定返还对象，不能当作否定退款行为。
                before = UNCONSUMED_REFUND_OBJECT.sub("", before)
            negative = NEGATION.search(before) or NEGATIVE_PREFIX.search(before)
            signs.add(not bool(negative))
    return signs


def responsibility_roles(text):
    return [(match["actor"].strip(), match["role"] not in {"无责", "无责任"})
            for match in RESPONSIBILITY.finditer(text)]


def matching_roles(expected, observed):
    # 必须由实际引文绑定同一主体，不能以双方均出现责任词替代主体对应。
    return {(actor, liable) for actor, liable in expected
            if any(liable == actual and (actor == subject or actor in subject or subject in actor)
                   for subject, actual in observed)}


def award_result_present(quote):
    """裁判命令必须脱离当事人请求语境；保留同句后续明确作出的裁判。"""
    for result in AWARD_RESULT.finditer(quote):
        if quote[result.start()] in "，,。；\n":
            return True
        before = CLAUSE.split(quote[:result.start()])[-1]
        if not REQUESTED_RULING.search(before):
            return True
    return False


def support_conflict(statement, quote):
    """有明确差异时保留引文供复核，不自行将模型意见改判为反证。"""
    statement, quote = (normalize("NFKC", value) for value in (statement, quote))
    for event, scope in EVENTS:
        if scope is not None and not (scope.search(statement) and scope.search(quote)):
            continue
        expected = event_signs(statement, event)
        observed = event_signs(quote, event)
        if (event is REFUND_EVENT and expected == {True}
                and not re.search(r"继续|后续|始终|全部|全额|一直|仍|不再", statement)):
            history = EARLIER_REFUND.search(quote)
            if history and event_signs(quote[:history.start('event')] + history['event'], event) == {True}:
                # 明确先退后停的原句仍可支持先发生的退款事实。
                observed = event_signs(quote[:history.start('event')] + history['event'] + quote[history.end():], event)
        if len(expected) == 1 and observed - expected:
            return "实际引文存在与主张相反的肯否定、履行或责任记载，需核对对应事实及主体。"

    if BELONGS.search(statement) and PAYMENT_TOPIC.search(statement) and PAYMENT_TOPIC.search(quote) and UNRELATED.search(quote):
        return "实际引文对款项与本案的关联关系存在否定记载。"
    if (EXECUTION_SETTLEMENT_AFTER.search(statement) and re.search(r"工资|薪酬|劳动报酬", statement)
            and UNPAID_WAGE.search(statement) and EXECUTION_WAGE_DISCOVERY.search(quote)
            and not EXECUTION_SETTLEMENT_AFTER.search(quote)):
        return "该引文仅记载执行受理后初查发现的欠薪，未证明执行和解之后仍未发放工资。"
    phase = SETTLEMENT_PHASE.search(statement)
    if phase and PAYMENT_OBLIGATION.search(statement):
        observed = SETTLEMENT_PHASE.search(quote)
        if PAYMENT_OBLIGATION.search(quote) and (observed and observed["phase"] != phase["phase"] or
                phase["phase"] == "后" and EARLIER_AGREEMENT.search(quote) and not SETTLEMENT_MENTION.search(quote)):
            return "该引文记载不同协议或相反时间范围的付款事项，不能证明和解前后所核的履行义务。"
        if phase["phase"] == "后" and NONPAYMENT_EVENT.search(statement) and SETTLEMENT_FORMATION.search(quote) and not NONPAYMENT_EVENT.search(quote):
            return "该引文只记载和解协议及付款安排，未证明协议达成后的未履行付款事实。"
    if UNCONDITIONAL.search(statement):
        if CONDITION.search(quote):
            return "实际引文列有履行或给付条件，无法据此确认无条件成立。"
        if REFUND.search(statement) and not REFUND.search(quote):
            return "实际引文未记载待核的退费或返还事项及其条件。"
    if INTEREST.search(statement) and INTEREST.search(quote) and OPEN_END.search(statement) and FIXED_END.search(quote) and not OPEN_END.search(quote):
        return "实际引文载明具体计算截止时间，需区分不同款项的计息期间。"
    if (FULL_SETTLEMENT.search(statement) and event_signs(statement, SETTLEMENT_EVENT) == {True}
            and (UNPAID.search(quote) or AWARD_PAYMENT.search(quote))):
        return "实际引文仍有尚欠或继续给付的记载，需核对是否已结清。"
    if NO_PAYMENT_ORDER.search(statement) and (UNPAID.search(quote) or AWARD_PAYMENT.search(quote)):
        return "实际引文记载继续承担欠款给付责任，需核对裁判主文及责任主体。"
    if event_signs(statement, FULL_INVOICE) == {True} and (
            True not in event_signs(quote, FULL_INVOICE) or CONDITION.search(quote) or INVOICE_FUTURE.search(quote)):
        return "实际引文未确认已经提交全额发票，需核对全额范围及实际交付。"

    if AWARD_CLAIM.search(statement):
        if not award_result_present(quote) and not (NUMBERED_RESULT.search(quote) and not REQUEST.search(quote)):
            return "该引文未明确记载裁判或仲裁的实际处理结果。"
        if FULL_REQUEST.search(statement) and AWARD_LIMIT.search(quote):
            return "实际裁判引文含有未获支持的请求或范围，需核对全额支持的说法。"

    expected = responsibility_roles(statement)
    if expected:
        if not matching_roles(expected, responsibility_roles(quote)):
            return "实际引文未能按责任方向对应主张中的具体责任主体。"
    return None


def responsibility_incomplete(statement, quotes):
    expected = responsibility_roles(normalize("NFKC", statement))
    if not expected:
        return False
    observed = responsibility_roles(normalize("NFKC", "\n".join(quotes)))
    return not set(expected) <= matching_roles(expected, observed)
