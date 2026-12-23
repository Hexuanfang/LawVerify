import re
from decimal import Decimal
from unicodedata import normalize

from .support_relations import AWARD_CLAIM, AWARD_RESULT, CLAUSE, SETTLEMENT_FORMATION, responsibility_incomplete, support_conflict


PAYMENT = r"(?:支付|付款|还款|偿还|给付|交付|转账|打款|清偿|结清|付清)"
PAID = re.compile(r"(?:已(?:经)?(?:实际)?|实际)" + PAYMENT + r"|(?:于|向)[^。；\n]{1,45}" + PAYMENT)
NEGATIVE = re.compile(r"(?:从未|从来没有|从来未|始终未|此后未(?:再)?|之后未(?:再)?|再未|未再|没有任何)\s*(?:实际)?" + PAYMENT)
ATTRIBUTED = re.compile(r"(?:原告|被告|对方|我方|上诉人|被上诉人|申请人|被申请人|当事人|其)(?:主张|自称|声称|称|表示|陈述)|(?:假设|即使|若|如若|不认可|不承认)")
OBLIGATION = re.compile(r"(?:应当|应于|应在|约定由|约定应|承诺于|承诺将|须于|拟于)[^。；\n]{0,60}" + PAYMENT)
RECEIVED = re.compile(r"(?:已(?:经)?(?:实际)?|实际)(?:收到|收取|到账|入账|收讫|付|款项交付|支付|转账|偿还|清偿|结清)|签收|实收|确认收款")
ACTUAL_PAYMENT_CLAIM = re.compile(r"实际(?:向[^，。；]{1,24})?(?:退还|返还|退款|退费|支付|付款|给付|偿还)")
ACTUAL_PAYMENT_ASSERTION = re.compile(r"(?:已(?:经)?(?:实际)?|实际)(?:向[^，。；\n]{1,24})?(?:支付|付款|给付|偿还|退还|返还|付清|结清|清偿)")
MONETARY_OBLIGATION = r"(?:全部|部分|相应|首期|首笔|第一期|第一笔)?(?:货款|工程款|设备款|服务费|价款|租金|款项|本息|本金|还款|付款|支付|给付|金钱债务)"
PAYMENT_ARRANGEMENT = re.compile(r"(?:约定|承诺|计划|拟于|应当|应于|应在|(?:达成|签订|签署)[^。；\n]{0,20}(?:协议|合同))"
                                rf"[^。；\n]{{0,70}}(?:分期付款|分[一二三四五六七八九十\d]+期支付|支付|付款|给付|偿还|退还|返还|付清|结清|清偿|履行{MONETARY_OBLIGATION})")
PAYMENT_RESULT = re.compile(r"(?:已(?:经)?(?:实际)?|实际|确实|未(?:曾|实际|能)?|尚未|没有|拒绝)"
                            r"[^，。；\n]{0,12}(?:支付|付款|给付|偿还|退还|返还|付清|结清|清偿|履行)"
                            r"|(?:支付|给付|偿还|退还|返还|付清|结清|清偿)了|出具(?:了)?收据"
                            rf"|履行了{MONETARY_OBLIGATION}"
                            r"|到账|入账|收讫|收到|履行完毕|完成付款")
ACTUAL_REFUND_ASSERTION = re.compile(r"(?:已经|实际)[^。；\n]{0,28}(?:退还|返还|退款|退费)")
HISTORICAL_REFUND_REFUSAL = re.compile(r"(?:拒绝|不予|不愿)(?:办理|进行|支付|全额)?(?:退款|退费|退还)|(?:退款|退费)(?:请求)?遭拒|(?:退款|退费|退还|返还)[^。；\n]{0,28}?(?:未果|无果|未达成一致)")
CONTINUING_REFUND_REFUSAL = re.compile(r"截至|截止|至今|迄今|始终|一直|仍|尚未|从未|未实际|没有实际")
WAGE_PAYMENT_CLAIM = re.compile(r"(?:支付|发放|兑付)(?:了)?(?:全部|全额|所有)?(?:农民工|工人)?(?:工资|薪酬|劳动报酬)")
WAGE_PAYMENT_PLAN = re.compile(r"(?:约定|明确由|应当|需要|计划|拟|将款项|将于|承诺|请求)[^。；]{0,35}(?:支付|发放|兑付)")
WAGE_PAYMENT_RESULT = re.compile(r"(?:已(?:经)?|实际)(?:支付|发放|兑付)[^。；]{0,20}(?:工资|薪酬|劳动报酬)|(?:工资|薪酬|劳动报酬)[^。；]{0,15}(?:全部|全额)?(?:发放到位|发放完毕|兑付完毕|已发放)")
PASSIVE_WAGE_RESULT = re.compile(
    r"(?P<phase>(?:调解|和解)协议(?:签订|达成|签署)后)[，,]?\s*"
    r"(?P<result>\d+(?:\.\d+)?(?:万|亿)?(?:余|多)?元(?:农民工|工人)?(?:工资|薪酬|劳动报酬)(?:已(?:经)?)?全部(?:发放到位|发放完毕|兑付完毕))"
)
COURT_PAYMENT_ORDER = re.compile(r"(?:法院|仲裁庭)[^。；]{0,20}(?:判决|判令|裁决)[^。；]{0,60}(?:退还|返还|退款|退费|支付|给付|偿还)|(?:^|[，。；\n])\s*(?:最终|依法|因此|故|据此)?(?:判决|判令|裁决)[^。；]{0,60}(?:退还|返还|退款|退费|支付|给付|偿还)")
ACTUAL_REFUND_RECEIPT = re.compile(r"(?:已(?:经)?(?:实际)?)(?:退还|返还|退款|退费)|(?:退款|款项)[^，。；]{0,12}(?:已到账|已汇入|实际到账)|(?:收到|拿到)(?:了)?退款|(?:查明|确认|认定)[^，。；]{0,24}实际(?:退还|返还)")
SETTLED = re.compile(r"结清|付清|清偿完毕|(?:全部|全额)(?:偿还|付清|清偿)")
SENTENCE = re.compile(r"[。！？；!?;\r\n]")
GENERIC_GAP = re.compile(r"(?:请补充|缺少|缺乏|未提供|未找到|没有|暂无)?(?:相关|有效|可用)?(?:证据(?:材料)?|材料|佐证)[。！!]?")
DATE = re.compile(r"(?<!\d)(?:(\d{4})[年/-])?(\d{1,2})(?:月(?:([0-3]?\d)日?)?|[/-]([0-3]?\d))(?!\d)")
DIRECT_DATE_LEAD = re.compile(rf"\s*(?:时间回溯至|时间来到|于|在)?{DATE.pattern}[，,\s]*")
DIRECT_AWARD_LEAD = re.compile(r"\s*(?:(?:人民法院|法院|本院|仲裁庭|本庭)\s*)?(?:最终|依法)?(?:判决|判令|裁定|裁决)(?:如下)?\s*[：:]\s*")
NUMBERED_AWARD_LEAD = re.compile(rf"\s*(?:[\u4e00-\u9fff]{{0,24}}?(?:人民法院|法院)|仲裁庭)\s*(?:于{DATE.pattern})?"
                                 r"(?:依法|最终)?(?:作出)?(?:[（(]\d{4}[）)][^，。；：:\r\n]{1,32}号)?"
                                 r"(?:民事|刑事|行政|一审|二审|终审)?(?:判决|裁定|裁决)(?:如下)?[：:]\s*(?:\d+[.、]|[一二三四五六七八九十]+、)?\s*")
LEADING_AWARD = re.compile(r"\s*(?:(?:人民法院|法院|本院|仲裁庭|本庭)\s*)?(?:最终|依法)?(?:判决|判令|裁定|裁决)")
EXPLICIT_COURT_DISPOSITION = re.compile(r"(?:法院|本院|仲裁庭|本庭)[^。；\n]{0,25}(?:判决|判令|裁定|裁决)")
REQUESTED_AWARD = re.compile(r"(?:请求|诉请|要求|申请)[^，。；\n]{0,24}$")
QUANTITY = re.compile(r"(?<![\d.])([0-9]+(?:\.\d+)?)(万|亿)?(港元|港币|人民币|美元|元|天|%)")
APPROXIMATE_AMOUNT = re.compile(r"(?<![\d.])([0-9]+(?:\.\d+)?)(万|亿)?(余|多)(港元|港币|人民币|美元|元)")
NUMBER = re.compile(r"(?<![\d.])[0-9]+(?:\.\d+)?(?![\d.])")
CASE_IDENTIFIER = re.compile(r"\(\d{4}\)[\u3400-\u9fffA-Za-z0-9*]{2,40}号")
WORDS = re.compile(r"[\u3400-\u9fff]{2,}|[A-Za-z]+(?:[-_][A-Za-z0-9]+|\d+)*")
GENERIC_WORDS = {"本案", "双方", "原告", "被告", "当事", "事人", "证据", "材料", "相关", "答辩", "诉讼", "主张", "事实", "根据"}
FACT_TERMS = (
    ("清盘呈请", "清盘申请"), ("港股通",), ("担保票据",),
    ("亏损", "损失", "总盈亏", "累计盈亏", "实现盈亏", "浮亏"), ("持仓", "持有", "建仓", "持股"),
    ("卖出", "抛售", "出售", "销售"), ("买入", "购入", "购买", "采购"),
    ("签署", "签订", "订立", "签下"), ("交付", "交货", "送达", "交接"),
    ("签收", "收讫", "收到"), ("验收",), ("违约", "逾期", "未履行"),
    ("选股", "选择股票"), ("分析",), ("操盘", "交易操作"),
    ("银行转账", "银行汇款", "银行划款"),
)
ENTITY_EVENT_WORDS = {"销售", "采购", "分析"}
PARTIAL_REFUND = re.compile(r"(?:退还|返还)(?:了)?[^，。；]{0,15}部分[^，。；]{0,18}(?:费用|预付款|货款|款项|余额)")
REFUND_BENEFICIARY = re.compile(r"家长|消费者|会员|学员|客户|买受人|购房人")
AFTER_COMPLETION = re.compile(r"(?:和解|调解)协议(?:已(?:经)?|全部)?履行完毕(?:之)?后")
COMPLETION_FACT = re.compile(r"(?:已(?:经)?|实际)(?:全部|完全)?履行完毕|(?:全部|完全)履行完毕")
COMPLETION_OTHER = re.compile(r"尚未|并未|未履行|没有|应当|必须|须|将(?:于|要|全部|完全|履行|支付|付清|结清)|拟|如果|若|待|预计|其他协议|另一协议")
AGREEMENT_PAYMENT = re.compile(r"支付[^，。；]{0,18}(?:货款|工程款|款项|欠款|债务)|付款义务|支付义务")
PARTIAL_EVENT_PATTERNS = (
    (re.compile(r"停止直播|停播"), re.compile(r"停止直播|停播")),
    (re.compile(r"(?:已(?:经)?|最终|实际)?(?:支付|付款|给付|清偿)"),
     re.compile(r"(?:已(?:经)?(?:实际)?|实际)(?:支付|付款|给付|清偿)|(?:依约|按约)(?:及时)?履行了?(?:全部|相应)?(?:付款|支付|给付)义务|(?:已|实际|依约)?(?:付清|结清|清偿完毕)")),
)
PARTIAL_EVENT_CONTEXT = {"协议", "和解", "调解", "合同", "义务", "付款", "支付", "最终", "已经", "款项", "实际", "及时", "依照", "全部"}
NEGATED_PARTIAL_EVENT = re.compile(r"(?:未(?:能|曾)?|没有|并未|不(?:再|能)?)(?:按[^，。；]{0,12})?(?:实际)?(?:支付|付款|给付|付清|结清|清偿|停播|停止直播|履行|恢复(?:正常)?生产|复工复产)")
REFUND_PARTY = r"(?:[\u4e00-\u9fff]{1,24}?(?:公司|企业|机构|医院|学校)|[甲乙丙丁]方|[\u4e00-\u9fff]某(?:某)?)"
DATED_PAYMENT = re.compile(rf"(?P<actor>{REFUND_PARTY})(?:于|在)?{DATE.pattern}(?:实际|已(?:经)?(?:实际)?)?(?P<event>支付|给付)(?P<object>[^，。；\n]{{2,60}})")
NAMED_REFUND_LIABILITY = re.compile(rf"(?P<actor>{REFUND_PARTY})对[^，。；]{{1,28}}(?:返还|退还|退款|退费)[^，。；]{{0,14}}(?:承担|负有)连带责任")
REFUND_LIABILITY_SCOPE = re.compile(r"(?:剩余|全部|全额|部分)(?:预付款|服务费|费用|货款|款项)")
LIABILITY_DECISION = re.compile(r"(?:法院|仲裁庭)(?:依法|最终|已经)?(?:判决|判令|裁决)")
LIABILITY_DENIAL = re.compile(r"(?:不|无需|不予|未)(?:承担|负担)连带责任")
RECOVERY_EVENT = re.compile(r"恢复(?:正常)?生产(?:经营)?|复工复产")
FIRST_INSTALLMENT = r"(?:首期|首笔|第一期|第一笔)"
REFUND_OBJECT = r"(?:货款|预付款|服务费|费用|款项|退款)"
NEGATED_RECEIPT = re.compile(r"(?:未(?:能|曾)?|没有|并未|不能|尚未)[^，。；]{0,12}(?:退款|收到|拿到|收取|汇入|转入|到账)")
NEGATED_REFUND_ORDER = re.compile(r"(?:未|没有|不(?:应|需|必|得|予)|无需|免于)[^，。；]{0,12}(?:返还|退还|退付)")
OTHER_PAYMENT = re.compile(r"另一笔|另一合同|其他款项|非本案|与本案无关|非退款|不是退款")
AWARD_COMPONENTS = re.compile(r"货款|利息|违约金|律师费|诉讼费|赔偿金|赔偿|本金|退款|工程款|损失|解除|驳回")
CHOICE_NOT_TO_SELL = re.compile(r"选择不(?:再)?卖出|(?:未|没有)(?:自行)?决定卖出|(?:自主|自行)决定(?:不卖出|继续持仓)")
EXPLICIT_HOLDING_CHOICE = re.compile(r"(?:决定|选择|同意|明确(?:表示)?|确认)(?:[^。；\n]{0,20})(?:不卖|继续持仓|继续持有)|(?:我|本人)(?:[^。；\n]{0,10})(?:不卖|继续持仓|继续持有)")
HISTORICAL_PROFIT = re.compile(r"(?:历史|曾|阶段性|过程|持仓期间)[^。；\n]{0,35}(?:盈利|利润|收益|分红)|(?:盈利|利润|收益|分红)[^。；\n]{0,15}(?:历史|阶段性)")
FINAL_PROFIT = re.compile(r"累计盈亏|实现盈亏|总亏损|累计亏损|最终亏损")
NO_PROFIT = re.compile(r"(?:从未|始终未|未曾|没有任何|无任何|未实际)(?:[^。；\n]{0,16})(?:盈利|利润|收益|分红|分配)")
FAILED_PRODUCTION = re.compile(r"(?:未能|未|没有|无法|不能)(?:正常)?(?:生产|制造)(?:出|完成)?合格(?:的)?(?:产品|制品|设备|货物)")
PRODUCT_CAUSATION = re.compile(r"原因|归责|责任|由于|因为|所致|因[^，。；]{1,20}(?:导致|造成)")
FAILED_OPERATION = re.compile(r"(?:无法|不能|未能|未可)(?:正常)?(?:运行|生产|制造)|未能生产出合格")
SUCCESSFUL_PRODUCTION = re.compile(r"(?:已(?:经)?|实际|成功|能够|可以)\s*(?:正常)?(?:生产|制造)(?:出|完成)?[^，。；]{0,14}合格(?:的)?(?:产品|制品|设备|货物)")
DELIVERY_EVENT = re.compile(r"交付|交货|送货|移交")
DELIVERY_COUNT = re.compile(r"(?:\d+|[零一二两三四五六七八九十百千万]+)\s*(?:台|件|套|批|个|辆|吨|箱|组)")
DELIVERY_QUALITY = re.compile(r"验收|合格|符合(?:合同|约定|标准)|按约|如约|依约|调试|交付质量|违约")
REJECTED_DELIVERY = re.compile(r"(?:未(?:能|曾|实际)?|没有|并未|拒绝|不予|不能)[^，。；]{0,12}(?:交付|交货|送货|移交|签收|收到)|(?:交付|交货|送货|移交)[^，。；]{0,12}(?:未完成|未发生)")
ACCEPTANCE_DISPUTE = re.compile(r"(?:未|没有|拒绝|不予|无法)[^，。；]{0,12}(?:验收|调试)|(?:调试|验收)[^，。；]{0,10}(?:不好|不合格|失败|未通过|未完成)|无法使用|没法使用|产品质量|设备瑕疵")
WORKPLACE_MANAGEMENT = re.compile(r"工作|从事|担任|管理|派遣|外包")
LABOR_CONTRACT_DENIAL = re.compile(r"未签|没有签|未订立|无书面|未建立|否认|不认可|不存在劳动合同")
BEFORE_SETTLEMENT = re.compile(r"(?:达成|签订|签署)[^，。；]{0,18}(?:和解|调解)(?:协议)?(?:之)?前|(?:和解|调解)(?:协议)?(?:之)?前")
BEFORE_NONPAYMENT = re.compile(r"(?:未|没有)(?:按[^，。；]{0,12})?(?:履行[^，。；]{0,10}(?:付款|支付|给付)义务|支付|付款|给付|清偿)|尚欠|仍欠|拖欠")
HISTORICAL_DEBT_RECORD = re.compile(r"发函|对账|结算|出具(?:了)?欠条|催告|催收|催讨|当时")
PAYMENT_ANCILLARY = re.compile(r"违约金|利息|赔偿金|律师费|诉讼费")
PAYMENT_PRINCIPAL = re.compile(r"货款|房款|购房款|工程款|本金|租金|服务费|培训费|保证金|工资")
SETTLEMENT_PAYMENT = re.compile(r"(?:已(?:经)?|实际)?(?:支付完毕|付款完毕|付清|结清|清偿完毕)|(?:依约|按约)(?:及时)?履行了?(?:全部|相应)?(?:付款|支付|给付)义务")
NAMED_COURT = re.compile(r"[\u4e00-\u9fff]{2,25}?(?:人民法院|法院)")
EXECUTION_WAGES = re.compile(r"欠薪|工人工资|农民工工资|工资发放|兑付[^，。；]{0,8}工资")
PAYMENT_FEE = r"(?:入会费(?:用)?|会员费(?:用)?|培训费(?:用)?|服务费(?:用)?|货款|工程款|合同价款|价款)"
CONSUMPTION_COUNT = re.compile(r"消费(?:了)?\s*(\d+)\s*次")
SIGNED_AGREEMENT = re.compile(r"签订|签署|订立|签下")
CURRENCY_UNITS = {"元", "人民币", "港元", "港币", "美元"}
MATERIAL_SUGGESTIONS = (
    (re.compile("入库"), "入库单或仓库入库台账"),
    (re.compile("签收"), "签收单或签收确认记录"),
    (re.compile("验收"), "验收单或验收报告"),
    (re.compile("检测|实测|测量|阻值"), "对应事项的检测报告或原始测量记录"),
    (re.compile("送货|交货|交付|发货"), "送货单或交付交接记录"),
    (re.compile("付款|转账|汇款|到账|支付|还款"), "银行转账回单或付款流水"),
    (re.compile("签订|签署|合同约定"), "双方签署的合同或补充协议"),
)


def containing_sentence(text, start, end):
    left = max((hit.end() for hit in SENTENCE.finditer(text, 0, start)), default=0)
    right = SENTENCE.search(text, max(start, end - 1))
    return text[left:right.start() if right else len(text)]


def missing_materials(claim):
    specific = [entry for entry in claim["missing"] if not GENERIC_GAP.fullmatch(entry.strip())]
    if specific:
        return list(dict.fromkeys(specific))
    for text in (claim["statement"], claim["quote"]):
        suggestions = [label for pattern, label in MATERIAL_SUGGESTIONS if pattern.search(text)]
        if suggestions:
            return suggestions
    return ["能直接证明本条主张的原始记录或凭证"]


def compact_numbers(text):
    text = normalize("NFKC", text)
    # 明示人民币单一金额内的 OCR 字内空格可恢复；保留换行、制表符及其他数值边界。
    text = re.sub(r"人民币 *([0-9]+(?: +[0-9]+)+)(?= *元)",
                  lambda match: "人民币" + match[1].replace(" ", ""), text)
    # OCR 将小数点、日期分隔符及三位分组拆开时，只恢复有明确格式的数值。
    text = re.sub(r"(?<=\d)[ \t]*([,./])[ \t]*(?=\d)", r"\1", text)
    text = re.sub(r"(?<!\d)([12])[ \t]+(\d{3})(?=[年/-])", r"\1\2", text)
    text = re.sub(r"(?<=\d),(\d[ \t]*\d[ \t]*\d)(?![ \t]*\d)",
                  lambda match: "," + re.sub(r"[ \t]", "", match[1]), text)
    text = re.sub(r"(?<=\d)\s+(?=[年月日天%元])", "", text)
    text = re.sub(r"(?<=[年月日])\s+(?=\d)", "", text)
    return re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)


def date_keys(text):
    return [(int(y) if y else None, int(m), int(d or separated) if d or separated else None)
            for y, m, d, separated in DATE.findall(text)]


def quantity_keys(text):
    return [(Decimal(value) * {"万": 10000, "亿": 100000000, "": 1}[scale], unit)
            for value, scale, unit in QUANTITY.findall(text)]


def approximate_amount_keys(text):
    """保留超出基数的金额限定，不将近似值混入精确数值比较。"""
    return [(Decimal(value) * {"万": 10000, "亿": 100000000, "": 1}[scale], qualifier, unit)
            for value, scale, qualifier, unit in APPROXIMATE_AMOUNT.findall(text)]


def factual_exclusion(text):
    """带明确事实数量的具体经过不能仅凭模型排除理由视为已覆盖。"""
    from evidence_harness.core.transaction_record import project_transaction_record

    if project_transaction_record(text) is not None:
        return True
    text = compact_numbers(text)
    quantities = quantity_keys(text)
    if len(date_keys(text)) >= 2 and any(unit == "天" for _, unit in quantities):
        return True
    if len(date_keys(text)) >= 2 and re.search(r"交易|持仓|支付|交付|收款|签订|履行", text):
        return True
    if re.search(r"(?:原告|被告|答辩人|申请人|上诉人|当事人)(?:实际|负责|明确)?提供(?:资金|选股建议)", text):
        return True
    if re.search(r"(?:约定|协议)[^。；\n]{0,12}(?:覆盖|适用|包含|包括)[^。；\n]{0,25}(?:全部|所有|期间)[^。；\n]{0,10}(?:盈亏|亏损|盈利|交易)", text):
        return True
    actual = re.search(r"实际(?:支付|收到|交付|亏损|卖出|买入)|(?:本案|全部|累计|合计|共计)亏损|持仓天数", text)
    return bool(actual and quantities)


def quantitative_coverage(statement, quotes):
    """核对明确数值锚点，只使用实际引用原文，允许多条引证共同覆盖。"""
    statement = compact_numbers(statement)
    dates, quantities = date_keys(statement), quantity_keys(statement)
    approximate = approximate_amount_keys(statement)
    identifiers = CASE_IDENTIFIER.findall(re.sub(r"\s+", "", statement))
    if not dates and not quantities and not approximate and not identifiers:
        return None
    text = "\n".join(compact_numbers(quote) for quote in quotes)
    observed_dates = date_keys(text)
    observed_quantities = quantity_keys(text)
    plain = {Decimal(value) for value in NUMBER.findall(APPROXIMATE_AMOUNT.sub("", text))}
    checks = [any((year is None or year == sy) and month == sm and (day is None or day == sd)
                  for sy, sm, sd in observed_dates) for year, month, day in dates]
    # 原始账表可能仅记录数值，货币单位由表头提供；日数及比例仍须带对应单位。
    checks.extend((value, unit) in observed_quantities or (unit in {"元", "人民币", "港元", "港币", "美元"}
                   and value in plain) for value, unit in quantities)
    observed_approximate = set(approximate_amount_keys(text))
    checks.extend(item in observed_approximate for item in approximate)
    source_identifiers = set(CASE_IDENTIFIER.findall(re.sub(r"\s+", "", text)))
    checks.extend(identifier in source_identifiers for identifier in identifiers)
    return sum(checks), len(checks)


def source_words(text):
    tokens = set()
    for word in WORDS.findall(normalize("NFKC", text).lower()):
        if word.isascii():
            tokens.add(word)
        else:
            tokens.update(word[index:index + 2] for index in range(len(word) - 1))
    return tokens - GENERIC_WORDS


def event_term_present(term, text):
    if term in ENTITY_EVENT_WORDS:
        return bool(re.search(re.escape(term) + r"(?!公司|企业|机构|部门)", text))
    return term in text


def missing_event_terms(statement, quotes):
    source = "\n".join(re.sub(r"\s+", "", quote) for quote in quotes)
    missing = [terms[0] for terms in FACT_TERMS if any(event_term_present(term, statement) for term in terms)
               and not any(event_term_present(term, source) for term in terms)]
    if CHOICE_NOT_TO_SELL.search(statement) and not EXPLICIT_HOLDING_CHOICE.search(source):
        missing.append("当事人作出继续持仓的明确决定")
    return missing


def supported_component(statement, quote):
    # 同一段引文明确同时标为支持和反证时，核对是否独立记载了其他带锚点的子句。
    for clause in CLAUSE.split(statement):
        coverage = quantitative_coverage(clause, [quote])
        if (coverage and coverage[0] == coverage[1] and
                len(source_words(clause) & source_words(quote)) >= 3 and
                not support_conflict(clause, quote) and not missing_event_terms(clause, [quote])):
            return True
    return False


def complete_named_refund_liability(statement, quote):
    """明确主体和返还范围的裁判主文足以核实该项连带责任。"""
    target = NAMED_REFUND_LIABILITY.search(statement)
    actual = NAMED_REFUND_LIABILITY.search(quote)
    if not target or not actual or target["actor"] != actual["actor"]:
        return False
    if (not LIABILITY_DECISION.search(statement) or not LIABILITY_DECISION.search(quote[:actual.start()])
            or LIABILITY_DENIAL.search(statement) or LIABILITY_DENIAL.search(quote)
            or ATTRIBUTED.search(quote) or re.search(r"请求|诉请", quote)):
        return False
    coverage = quantitative_coverage(statement, [quote])
    return (coverage is None or coverage[0] == coverage[1]) and set(REFUND_LIABILITY_SCOPE.findall(statement)) <= set(REFUND_LIABILITY_SCOPE.findall(quote))


def supported_event_at_month_precision(statement, ref, evidence):
    """同一事实只有年月原文时保留部分支持，具体日仍是待核项。"""
    parts = {re.sub(r"\s+", "", compact_numbers(part)).rstrip("。") for part in statement.splitlines() if part.strip()}
    if len(parts) != 1:
        return False
    target = parts.pop()
    dates = list(DATE.finditer(target))
    if len(dates) != 1:
        return False
    date = dates[0]
    year, month, day, separated = date.groups()
    if not year or not day or separated or not (1 <= int(month) <= 12 and 1 <= int(day) <= 31):
        return False
    if not re.search(r"入职|就职|离职|签署|签订|订立|交付|收货|支付|付款|到账|开工|完工|成立|解除", target):
        return False
    # 仅移除具体日，保留主体、事项、年月和其他全部限定，不能借相邻事件的日期补齐。
    coarse = target[:date.start()] + f"{year}年{month}月" + target[date.end():]
    item = evidence.get(ref["evidence_id"])
    quote = ref["quote"]
    if not item or item.text[ref["start"]:ref["end"]] != quote:
        return False
    sentence = containing_sentence(item.text, ref["start"], ref["end"])
    actual = re.sub(r"\s+", "", compact_numbers(quote))
    if date_keys(actual) != [(int(year), int(month), None)]:
        return False
    if not re.match(re.escape(coarse) + r"(?:[，,。；;！？!?]|$)", actual):
        return False
    # 截取的引文可能省略句首的诉请、转述或句尾的否定，按同一原文句核实。
    if (not re.sub(r"\s+", "", compact_numbers(sentence)).startswith(coarse)
            or ATTRIBUTED.search(sentence) or OBLIGATION.search(sentence)
            or re.search(r"主张|辩称|诉请|请求|假设|假定|如果|计划|拟|尚待|并未|实际上未|没有|但|然而|不实|否认", sentence)):
        return False
    return not support_conflict(target, sentence)


def supported_event_without_quantity(statement, quote):
    """定量限定缺失时，只承认有共同主体线索的已发生事件。"""
    if NEGATED_PARTIAL_EVENT.search(statement) or NEGATED_PARTIAL_EVENT.search(quote):
        return False
    if (ATTRIBUTED.search(quote) or OBLIGATION.search(quote) and not RECEIVED.search(quote)
            or re.search(r"(?:拟|计划|希望|预计|将要|尚待)[^，。；]{0,12}(?:恢复|复工)", quote)):
        return False
    if support_conflict(statement, quote) or missing_event_terms(statement, [quote]):
        return False
    # 正式核验可能把同一独占原文与模型主张并列传入，避免重复文本阻止识别同一事件。
    parts = {part.strip().rstrip("。") for part in statement.splitlines() if part.strip()}
    payment = DATED_PAYMENT.fullmatch(parts.pop()) if len(parts) == 1 else None
    if payment:
        # 日期未知时仅保留同一付款主体及对象的明确完成事件，其他合同日期不得用来证明付款日。
        actor = re.escape(payment["actor"])
        event = re.escape(payment["event"])
        obj = re.escape(payment["object"].removeprefix("了"))
        actual = re.compile(rf"(?:^|[，,；。\n])\s*{actor}(?:(?:已(?:经)?(?:实际)?|实际){event}(?:了)?|{event}了){obj}(?:[，,；。\n]|$)")
        if actual.search(quote):
            return True
    if RECOVERY_EVENT.search(statement):
        actor = re.match(REFUND_PARTY, statement)
        return bool(actor and actor[0] in quote and RECOVERY_EVENT.search(quote))
    for expected, actual in PARTIAL_EVENT_PATTERNS:
        if not (expected.search(statement) and actual.search(quote)):
            continue
        shared = (source_words(expected.sub("", statement)) & source_words(actual.sub("", quote))) - PARTIAL_EVENT_CONTEXT
        if len(shared) >= 2 or any(re.fullmatch(r"[\u4e00-\u9fff]某", word) for word in shared):
            return True
    return False


def complete_passive_wage_result(statement, quotes):
    """主张仅核工资发放结果时，引文无需省略已记载的额外付款主体。"""
    parts = {part.strip().rstrip("。") for part in statement.splitlines() if part.strip()}
    if len(parts) != 1:
        return False
    core = PASSIVE_WAGE_RESULT.fullmatch(parts.pop())
    if not core:
        return False
    pattern = re.compile(re.escape(core["phase"]) + r"[，,]?\s*(?P<middle>[^，。；\n]{1,35}(?:按期|依约|按约)履行[，,])?\s*" + re.escape(core["result"]))
    for quote in quotes:
        match = pattern.search(quote)
        if (match and not re.search(r"未|没有|拟|计划|预计|应当|将要|假设|如果|若", match["middle"] or "")
                and not ATTRIBUTED.search(quote) and not re.search(r"尚未发放|未全部发放|没有发放|未发放|并未发放", quote)):
            return True
    return False


def exact_delivery_support(statement, quote):
    """只对纯交付陈述保留已完整记载的同一行为及其数量、主体和范围。"""
    if REJECTED_DELIVERY.search(quote) or ATTRIBUTED.search(quote) or OBLIGATION.search(quote):
        return False
    def compact(value):
        value = re.sub(r"\s+", "", compact_numbers(value).strip("。；，,"))
        value = re.sub(r"(?:按约|如约|依约|实际|已(?:经)?)(?=制造|生产|交付|交货|送货|移交)", "", value)
        return re.sub(r"(交付|交货|送货|移交)(?:完毕|完成|完)", r"\1", value)
    observed = compact(quote)
    return all(compact(part) in observed for part in statement.splitlines() if part.strip())


def linked_recovery_event(statement, references):
    """同一执行法院的实名被执行人及其复工叙述，可保留日期待核的事件证据。"""
    actor = re.match(REFUND_PARTY, statement)
    if not actor or not RECOVERY_EVENT.search(statement) or not date_keys(statement):
        return []
    debtor = re.compile(rf"以{re.escape(actor[0])}为被执行人|被执行人{re.escape(actor[0])}")
    def courts(text):
        return {m[0].replace("人民法院","法院") for piece in CLAUSE.split(text) for m in NAMED_COURT.finditer(piece)}
    context = [ref for ref in references if ref["relation"]=="CONTEXT" and debtor.search(ref["quote"])
               and EXECUTION_WAGES.search(ref["quote"]) and not ATTRIBUTED.search(ref["quote"])]
    names = {name for ref in context for name in courts(ref["quote"])}
    if not names:
        return []
    return [
        ref for ref in references if ref["relation"]=="SUPPORT" and RECOVERY_EVENT.search(ref["quote"]) and
        re.search(r"该(?:公司|企业)[^。；]{0,45}(?:恢复(?:正常)?生产(?:经营)?|复工复产)", ref["quote"])
        and re.search(r"执行", ref["quote"]) and EXECUTION_WAGES.search(ref["quote"])
        and not (NEGATED_PARTIAL_EVENT.search(ref["quote"]) or ATTRIBUTED.search(ref["quote"]) or date_keys(ref["quote"]))
        and any(len(other)>=4 and (name.endswith(other) or other.endswith(name))
                for name in names for other in courts(ref["quote"]))
    ]


def linked_partial_refund(statement, references, evidence):
    """从明确的历史退款中保留部分支持，缺失日期或主体联系仍需复核。"""
    payer = re.match(REFUND_PARTY, statement)
    beneficiary = REFUND_BENEFICIARY.search(statement)
    if not payer or not beneficiary or not PARTIAL_REFUND.search(statement) or not date_keys(statement):
        return [], references
    name, recipient = payer[0], beneficiary[0]
    def binds(text):
        return name in text and recipient in text and re.search(r"预付|预存|支付|消费|退款|退还|费用", text) and not ATTRIBUTED.search(text)
    context = any(ref["relation"] == "CONTEXT" and binds(ref["quote"]) for ref in references)
    result = []
    attached = list(references)
    for ref in references:
        quote = ref["quote"]
        if (ref["relation"] != "SUPPORT" or not PARTIAL_REFUND.search(quote) or recipient not in quote
                or date_keys(quote) or ATTRIBUTED.search(quote) or support_conflict(statement, quote)):
            continue
        if name in quote:
            result.append(ref)
        elif re.search(r"该(?:公司|企业)[^。；]{0,20}(?:退还|返还)", quote):
            if context:
                result.append(ref)
                continue
            item = evidence.get(ref["evidence_id"])
            if not item or item.text[ref["start"]:ref["end"]] != quote:
                continue
            # 只从同一证据中回查紧邻的原文句，补充代词所指的既有上下文。
            bounds = [0, *[hit.end() for hit in re.finditer(r"[。！？!?\r\n]", item.text[:ref["start"]])]]
            for start,end in reversed(list(zip(bounds[:-1],bounds[1:]))[-2:]):
                if ref["start"]-start <= 500 and binds(item.text[start:end]):
                    particular = {**ref,"start":start,"end":end,"quote":item.text[start:end],"relation":"CONTEXT",
                                  "reason":"同一证据的前文明确记载经营主体和消费者付款背景。"}
                    if particular not in attached:
                        attached.append(particular)
                    result.append(ref)
                    break
    return result, attached


def linked_full_payment_amount(statement, references):
    """同一双方的同日全额实付与唯一明确合同费用共同覆盖付款金额。"""
    payer = re.match(REFUND_PARTY, statement)
    fee = re.search(rf"(?:支付|给付)(?:了)?(?:全部|全额)(?P<fee>{PAYMENT_FEE})", statement)
    amounts = {item for item in quantity_keys(compact_numbers(statement)) if item[1] in CURRENCY_UNITS}
    if not payer or not fee or len(amounts) != 1 or NEGATED_PARTIAL_EVENT.search(statement):
        return []
    label = fee["fee"].removesuffix("用") if fee["fee"].endswith("费用") else fee["fee"]
    fee_pattern = re.compile(rf"{re.escape(label)}(?:用)?(?:为|共计|计)?\s*\d+(?:\.\d+)?(?:万|亿)?(?:元|人民币|港元|港币|美元)")
    payment_label = rf"(?:{re.escape(label)}(?:用)?|费用|款项)(?![\u4e00-\u9fff])"
    payment = re.compile(rf"(?:当日|同日)[，,\s]*{re.escape(payer[0])}向(?P<payee>{REFUND_PARTY})"
                         rf"(?:已经|已|实际)?(?:支付|给付)(?:了)?(?:全部|全额){payment_label}")
    payees = {
        match["payee"] for ref in references if ref["relation"] == "SUPPORT" and
        not (ATTRIBUTED.search(ref["quote"]) or NEGATED_PARTIAL_EVENT.search(ref["quote"])
             or OTHER_PAYMENT.search(ref["quote"]) or quantity_keys(ref["quote"]))
        for match in payment.finditer(ref["quote"])
    }
    if len(payees) != 1:
        return []
    payee = payees.pop()
    linked = set()
    for ref in references:
        quote = compact_numbers(ref["quote"])
        if ref["relation"] not in {"CONTEXT", "SUPPORT"} or payer[0] not in quote or payee not in quote or ATTRIBUTED.search(quote):
            continue
        sign = SIGNED_AGREEMENT.search(quote)
        fee_match = fee_pattern.search(quote)
        signing_date = DATE.search(quote, 0, sign.start()) if sign else None
        if not signing_date or OTHER_PAYMENT.search(quote):
            continue
        values = {item for item in quantity_keys(quote) if item[1] in CURRENCY_UNITS}
        if values and not fee_match:
            return []
        if len(values) == 1:
            linked.add((signing_date.group(), fee_match.group(), next(iter(values))))
    # 金额或签订日期存在不止一种对应时，不能用任意合同价格替代实际付款金额。
    if len(linked) != 1:
        return []
    date, amount_text, amount = linked.pop()
    return [date, amount_text] if amount in amounts else []


def sentence_reference(ref, evidence):
    """将已定位引句限定扩展为同一原文句。"""
    item = evidence.get(ref["evidence_id"])
    if item is None or item.text[ref["start"]:ref["end"]] != ref["quote"]:
        return ref
    if SENTENCE.search(item.text, ref["start"], max(ref["start"], ref["end"] - 1)):
        return ref
    start = max((hit.end() for hit in SENTENCE.finditer(item.text, 0, ref["start"])), default=0)
    boundary = SENTENCE.search(item.text, max(ref["start"], ref["end"] - 1))
    end = boundary.end() if boundary else len(item.text)
    if end < ref["end"] or end-start > 500:
        return ref
    return {**ref, "start": start, "end": end, "quote": item.text[start:end]}


def direct_date_reference(statement, ref, evidence):
    """原文句首的明确时点与后续完整事实同属一项时，恢复连续原始引文。"""
    if ref["relation"] != "SUPPORT" or date_keys(ref["quote"]) or not date_keys(statement):
        return ref
    item = evidence.get(ref["evidence_id"])
    if not item or item.text[ref["start"]:ref["end"]] != ref["quote"]:
        return ref
    parts = {re.sub(r"\s+", "", part).rstrip("。") for part in statement.splitlines() if part.strip()}
    if len(parts) != 1:
        return ref
    core = re.sub(rf"(?:于|在)?{DATE.pattern}[，,]?", "", parts.pop())
    if len(core) < 8 or core not in re.sub(r"\s+", "", ref["quote"]):
        return ref
    start = max((hit.end() for hit in SENTENCE.finditer(item.text, 0, ref["start"])), default=0)
    prefix = item.text[start:ref["start"]]
    if not DIRECT_DATE_LEAD.fullmatch(prefix):
        return ref
    expected = date_keys(statement)
    actual = date_keys(prefix)
    if not any((y is None or y == sy) and m == sm and (day is None or day == sd)
               for y,m,day in expected for sy,sm,sd in actual):
        return ref
    original = item.text[start:ref["end"]]
    return {**ref,"start":start,"quote":original}


def direct_award_reference(statement, ref, evidence):
    """仅恢复同一原文句中紧邻已验证引文的明确裁判结果前缀。"""
    if (ref["relation"] != "SUPPORT" or not (AWARD_CLAIM.search(statement) or EXPLICIT_COURT_DISPOSITION.search(statement))
            or AWARD_RESULT.search(ref["quote"])):
        return ref
    item = evidence.get(ref["evidence_id"])
    if not item or item.text[ref["start"]:ref["end"]] != ref["quote"]:
        return ref
    start = max((hit.end() for hit in SENTENCE.finditer(item.text, 0, ref["start"])), default=0)
    prefix = item.text[start:ref["start"]]
    if not (DIRECT_AWARD_LEAD.fullmatch(prefix) or NUMBERED_AWARD_LEAD.fullmatch(prefix)) or SENTENCE.search(ref["quote"].rstrip("。")):
        return ref
    quote = item.text[start:ref["end"]]
    if support_conflict(statement, quote):
        return ref
    return {**ref, "start": start, "quote": quote}


def requested_award_reference(ref, evidence):
    """请求中的裁判措辞可能恰好位于选中引文的边界外。"""
    if not LEADING_AWARD.match(ref["quote"]):
        return False
    item = evidence.get(ref["evidence_id"])
    if not item or item.text[ref["start"]:ref["end"]] != ref["quote"]:
        return False
    start = max((hit.end() for hit in SENTENCE.finditer(item.text, 0, ref["start"])), default=0)
    return bool(REQUESTED_AWARD.search(item.text[start:ref["start"]]))


def historical_payment_opposition(statement, quote):
    """早期对账的欠款或不同给付项目未付，不足以证明后来该项实际付款未发生。"""
    if not ACTUAL_PAYMENT_CLAIM.search(statement) or NEGATED_PARTIAL_EVENT.search(statement) or not BEFORE_NONPAYMENT.search(quote):
        return False
    if (not date_keys(statement) and not re.search(r"当日|当时|之前|之后|期间|截至|截止|至今|迄今", statement)
            and date_keys(quote) and HISTORICAL_DEBT_RECORD.search(quote) and not CONTINUING_REFUND_REFUSAL.search(quote)):
        return True
    expected = set(PAYMENT_ANCILLARY.findall(statement))
    if not expected or PAYMENT_PRINCIPAL.search(statement) or expected.intersection(PAYMENT_ANCILLARY.findall(quote)):
        return False
    quantities = quantitative_coverage(statement, [quote])
    return bool(not quantities or not quantities[0])


def payment_arrangement_only(statement, ref, evidence):
    """给付方式或计划本身不证明实际付款或相反事实。"""
    payment = ACTUAL_PAYMENT_ASSERTION.search(statement)
    # 清偿之日等计息截止条件描述付款时间的参照点，并不陈述该次付款已经发生。
    if (payment is None or re.match(r"(?:之|的)?(?:日(?:期)?|时(?:间|点|候)?)", statement[payment.end():])
            or ATTRIBUTED.search(statement)
            or re.search(r"未(?:曾|实际|能)?|没有|尚未|从未|不曾", statement)):
        return False
    source = evidence.get(ref["evidence_id"])
    if source is None or source.text[ref["start"]:ref["end"]] != ref["quote"]:
        return False
    sentence = sentence_reference(ref, evidence)["quote"]
    return bool(PAYMENT_ARRANGEMENT.search(sentence) and not PAYMENT_RESULT.search(sentence))


def refund_context_reference(ref, evidence):
    if ref["relation"] != "CONTEXT" or not re.search(r"法院|判决|判令|裁定|裁决", ref["quote"]):
        return ref
    return sentence_reference(ref, evidence)


def first_refund_receipts(statement, references, evidence):
    """明确付款义务与收款方一致的退款、首笔到账记录可共同证明部分事实。"""
    payer = re.match(REFUND_PARTY, statement)
    if (not payer or not date_keys(statement) or not re.search(FIRST_INSTALLMENT + r"退款", statement)
            or not re.search(r"支付|付款|退还|返还", statement) or NEGATED_PARTIAL_EVENT.search(statement)):
        return [], False, references
    name = re.escape(payer[0])
    order = re.compile(
        rf"{name}[^，。；]{{0,16}}(?:返还|退还|退付)(?:向|给)?(?P<recipient>{REFUND_PARTY})(?:全部|剩余|相应|已付)?{REFUND_OBJECT}"
        rf"|{name}[^，。；]{{0,12}}向(?P<recipient2>{REFUND_PARTY})[^，。；]{{0,12}}(?:返还|退还|退付)(?:全部|剩余|相应|已付)?{REFUND_OBJECT}"
    )
    context = [refund_context_reference(ref, evidence) for ref in references]
    links = [
        (ref, match["recipient"] or match["recipient2"])
        for ref in context if ref["relation"] in {"SUPPORT", "CONTEXT"} and
        re.search(r"法院|判决|裁定|裁决|协议|约定", ref["quote"]) and not ATTRIBUTED.search(ref["quote"])
        and not NEGATED_REFUND_ORDER.search(ref["quote"])
        for match in order.finditer(ref["quote"])
    ]
    recipients = {name for _, name in links}
    if len(recipients) != 1 or payer[0] in recipients:
        return [], False, references
    quantified_award = any(re.search(r"判决|判令|裁定|裁决", ref["quote"]) and quantity_keys(ref["quote"])
                           for ref, _ in links)
    recipient = re.escape(recipients.pop())
    refund = re.compile(rf"{recipient}[^，。；]{{0,12}}(?:收到|拿到|收取)(?:了)?退款|(?:收到|拿到|收取)(?:了)?退款(?:的)?{recipient}"
                        rf"|{FIRST_INSTALLMENT}退款[^，。；]{{0,12}}(?:汇入|转入|打入){recipient}")
    installment = re.compile(rf"{FIRST_INSTALLMENT}[^，。；]{{0,18}}(?:汇入|转入|打入){recipient}(?:的)?账户"
                             rf"|{recipient}[^，。；]{{0,12}}(?:收到|拿到|收取)(?:了)?{FIRST_INSTALLMENT}(?:款项|退款)")
    support = [ref for ref in references if ref["relation"] == "SUPPORT" and not ATTRIBUTED.search(ref["quote"])
               and not NEGATED_RECEIPT.search(ref["quote"]) and not OTHER_PAYMENT.search(ref["quote"])
               and not date_keys(ref["quote"]) and not quantity_keys(ref["quote"])]
    refund_refs = [ref for ref in support if refund.search(ref["quote"])]
    installment_refs = [ref for ref in support if installment.search(ref["quote"])]
    if not installment_refs or not refund_refs and not quantified_award:
        return [], False, references
    linked_context = [ref for ref, _ in links]
    references = [expanded if expanded in linked_context else original for original, expanded in zip(references, context, strict=True)]
    return [ref for ref in support if ref in refund_refs or ref in installment_refs], not refund_refs, references


def check_cited_support(claim, references, coverage, missing, reason, evidence=None):
    if coverage in {"FULL", "PARTIAL"} and evidence:
        statement = claim["statement"]
        references = [direct_award_reference(statement, direct_date_reference(statement, ref, evidence), evidence) for ref in references]
    planned = [ref for ref in references if ref["relation"] == "SUPPORT"
               and payment_arrangement_only(claim["statement"], ref, evidence or {})]
    if planned:
        gap = "该原文仅记载付款安排，须核对实际履行或到账记录。"
        references = [{**ref, "relation": "CONTEXT", "reason": gap} if ref in planned else ref
                      for ref in references]
        if not any(ref["relation"] == "SUPPORT" for ref in references):
            return references, "UNCERTAIN", list(dict.fromkeys([gap, *missing]))[:20], gap
    support = [ref for ref in references if ref["relation"] == "SUPPORT"]
    if not support:
        return references, coverage, missing, reason
    words = source_words(claim["statement"])
    unrelated = {}
    mixed = False
    consumption = set(CONSUMPTION_COUNT.findall(claim["statement"]))
    opposed_spans = {(ref["evidence_id"], ref["start"], ref["end"])
                     for ref in references if ref["relation"] == "OPPOSE"}
    for index, ref in enumerate(references):
        if ref["relation"] != "SUPPORT":
            continue
        if (AWARD_CLAIM.search(claim["statement"]) or EXPLICIT_COURT_DISPOSITION.search(claim["statement"])) and requested_award_reference(ref, evidence or {}):
            unrelated[index] = "该引文记载的是当事人提出的裁判请求，不能证明裁判的实际处理结果。"
            continue
        if (ACTUAL_PAYMENT_CLAIM.search(claim["statement"]) and COURT_PAYMENT_ORDER.search(ref["quote"])
                and not (RECEIVED.search(ref["quote"]) or ACTUAL_REFUND_RECEIPT.search(ref["quote"]))):
            unrelated[index] = "法院判令支付或退款只记载给付义务，未证明款项已实际支付，需补充到账或履行记录。"
            continue
        if (WAGE_PAYMENT_CLAIM.search(claim["statement"]) and WAGE_PAYMENT_PLAN.search(ref["quote"])
                and not WAGE_PAYMENT_RESULT.search(ref["quote"])):
            unrelated[index] = "该引文仅记载工资支付安排，尚无实际发放或到账记载。"
            continue
        observed = set(CONSUMPTION_COUNT.findall(ref["quote"]))
        if consumption and observed and consumption.isdisjoint(observed):
            unrelated[index] = "实际引文记载不同的消费次数，不能支持所核数量。"
            continue
        conflict = support_conflict(claim["statement"], ref["quote"])
        if conflict:
            if ((ref["evidence_id"], ref["start"], ref["end"]) in opposed_spans and
                    supported_component(claim["statement"], ref["quote"])):
                # 只证明部分事实，反证仍须保留，不能形成完整支持。
                mixed = True
                continue
            unrelated[index] = conflict
            continue
        actual = quantitative_coverage(claim["statement"], [ref["quote"]])
        if not (actual and actual[0]) and not words.intersection(source_words(ref["quote"])):
            unrelated[index] = "该实际引文缺少与主张对应的事项、日期或数值，需核对证明关系。"
    if unrelated:
        gaps = list(dict.fromkeys(unrelated.values()))
        gap = gaps[0]
        references = [{**ref, "relation": "CONTEXT", "reason": unrelated[index]} if index in unrelated else ref
                      for index, ref in enumerate(references)]
        support = [ref for ref in references if ref["relation"] == "SUPPORT"]
        if not support:
            return references, "UNCERTAIN", list(dict.fromkeys([*gaps, *missing]))[:20], gap
        # 单条冗余的裁判上下文不影响仍能完整证明同一裁判金额和事项的实际引文。
        complete_award = all(value == "该引文未明确记载裁判或仲裁的实际处理结果。" for value in unrelated.values()) and any(
            ((actual := quantitative_coverage(claim["statement"], [ref["quote"]])) and actual[0] == actual[1]
             and len(words & source_words(ref["quote"])) >= 3 and not missing_event_terms(claim["statement"], [ref["quote"]])
             and set(AWARD_COMPONENTS.findall(claim["statement"])) <= set(AWARD_COMPONENTS.findall(ref["quote"]))
             or complete_named_refund_liability(claim["statement"], ref["quote"]))
            for ref in support)
        if coverage == "FULL" and complete_award:
            return references, coverage, missing, reason
        if coverage == "FULL":
            coverage = "PARTIAL"
        missing, reason = list(dict.fromkeys([*gaps, *missing]))[:20], gap
    if mixed and coverage == "FULL":
        coverage = "PARTIAL"
        gap = "同一原文仅支持主张的部分事项，并存在相反记载。"
        missing, reason = list(dict.fromkeys([gap, *missing]))[:20], gap
    statement = claim["statement"]
    source_map = evidence or {}
    linked_amount = linked_full_payment_amount(statement, references)
    if not linked_amount and re.search(r"(?:全部|全额)" + PAYMENT_FEE, statement):
        expanded = [sentence_reference(ref, source_map) if ref["relation"] == "CONTEXT" else ref for ref in references]
        linked_amount = linked_full_payment_amount(statement, expanded)
        if linked_amount:
            references = expanded
    result = quantitative_coverage(claim["statement"], [ref["quote"] for ref in support] + linked_amount)
    events = missing_event_terms(claim["statement"], [ref["quote"] for ref in support])
    if responsibility_incomplete(claim["statement"], [ref["quote"] for ref in support]):
        events.append("各责任主体及其责任方向")
    if result is None or result[0] == result[1]:
        if events and coverage == "FULL":
            gap = "实际支持引文未记载所核事项：" + "、".join(events) + "。"
            return references, "PARTIAL", list(dict.fromkeys([gap, *missing]))[:20], gap
        if (coverage == "PARTIAL" and not events and not unrelated and not mixed
                and not any(ref["relation"] == "OPPOSE" for ref in references)
                and complete_passive_wage_result(statement, [ref["quote"] for ref in support])):
            return references, "FULL", [], "实际引文完整记载所核工资发放结果及时间阶段。"
        return references, coverage, missing, reason
    gap = "实际支持引文未覆盖主张中的全部明确日期、数值或编号，请补充对应原始记录。"
    if result[0] == 0:
        # 独立事件已有实际依据但日期/金额未知时，保留真实的部分支持。
        keep = [ref for ref in support if (coverage == "PARTIAL" or
                coverage == "FULL" and not date_keys(ref["quote"]) and not quantity_keys(ref["quote"]))
                and supported_event_without_quantity(claim["statement"], ref["quote"])]
        if coverage in {"FULL", "PARTIAL"}:
            coarse_dates = [ref for ref in support if supported_event_at_month_precision(statement, ref, source_map)]
            if coarse_dates:
                keep.extend(coarse_dates)
                missing = ["同一事实已有年月记载，仍需核对具体日期的原始记录。", *missing]
        if coverage == "PARTIAL":
            receipts, missing_payment_binding, references = first_refund_receipts(
                claim["statement"], references, {item.evidence_id:item for item in (evidence or {}).values()})
            keep.extend(receipts)
            if missing_payment_binding:
                missing = ["请补充首笔到账与该退款义务的付款方及交易流水对应记录。", *missing]
            recovery = linked_recovery_event(statement, references)
            if not recovery and RECOVERY_EVENT.search(statement):
                expanded = [sentence_reference(ref, source_map) if ref["relation"] in {"CONTEXT", "SUPPORT"} else ref
                            for ref in references]
                recovery = linked_recovery_event(statement, expanded)
                if recovery:
                    references = expanded
            if recovery:
                keep.extend(recovery)
                missing = ["请补充复工企业主体与所核执行案及复工日期的对应原始材料。", *missing]
            partial_refunds, references = linked_partial_refund(statement, references, source_map)
            if partial_refunds:
                keep.extend(partial_refunds)
                missing = ["请补充同一退款的付款主体、对象、金额和实际退款日期记录。", *missing]
        references = [{**ref, "relation": "CONTEXT", "reason": gap}
                      if ref["relation"] == "SUPPORT" and ref not in keep else ref for ref in references]
        coverage = "PARTIAL" if keep else "UNCERTAIN"
    elif coverage == "FULL":
        coverage = "PARTIAL"
    return references, coverage, list(dict.fromkeys([gap, *missing]))[:20], gap


def explicit_completed_payment(statement, ref, source):
    """同名主体、同类协议及明确款项的完整实际履行，可直接反驳完成后仍未付款的主张。"""
    parts = {part.strip().rstrip("。") for part in statement.splitlines() if part.strip()}
    if len(parts) != 1 or source is None:
        return False
    target = parts.pop()
    payer = re.match(REFUND_PARTY, target)
    agreement = re.search(r"(?:执行和解|诉前调解|调解|和解)协议", target)
    objects = set(PAYMENT_PRINCIPAL.findall(target)) | set(PAYMENT_ANCILLARY.findall(target))
    if not payer or not agreement or len(objects) != 1:
        return False
    party = re.escape(payer[0])
    agreement_type = re.escape(agreement[0])
    payment = rf"(?:案涉|拖欠|所欠|应付)?{re.escape(objects.pop())}"
    # 只修正这一完整否定命题，显式协议编号、额外时间、其他款项等限定仍须另行核对。
    expected = rf"{party}(?:在|于)?{agreement_type}(?:已(?:经)?|全部)?履行完毕(?:之)?后(?:仍|尚)?(?:未|没有)(?:实际)?(?:支付|付款|给付|清偿|偿还){payment}"
    if not re.fullmatch(expected, target):
        return False
    quote = ref["quote"]
    if not 0 <= ref["start"] < ref["end"] <= len(source.text) or source.text[ref["start"]:ref["end"]] != quote:
        return False
    sentence = containing_sentence(source.text, ref["start"], ref["end"])
    # 裸露的同文片段也可能省略了请求或转述前缀，必须核对完整的实际原文句。
    compact = quote.strip().rstrip("。；！？!?")
    if (sentence.strip() != compact or ATTRIBUTED.search(sentence) or COMPLETION_OTHER.search(sentence)
            or re.search(r"请求|诉请|主张|辩称|声称|计划|承诺|另一|其他|假设|如果", sentence)):
        return False
    duty = payment + r"(?:的)?(?:付款|支付|给付|偿还)义务"
    actual = r"(?:已(?:经)?(?:实际)?|实际)?"
    full = r"(?:全部|全额|完全|悉数)"
    according = rf"(?:按|按照|依照|依据|根据){agreement_type}(?:约定的?|项下的?)?"
    result = rf"(?:{full})?(?:付清|结清|清偿完毕|支付完毕)(?:{full})?{payment}"
    direct = rf"{party}{actual}(?:{according}{actual}{result}|{according}{full}{duty}{actual}(?:{full})?履行完毕|"
    direct += rf"{according}{actual}(?:{full})?履行完毕{full}{duty}|(?:{full})?履行完毕{agreement_type}(?:项下的?|约定的?){full}{duty})"
    return bool(re.fullmatch(direct, compact))


def completed_settlement_reference(statement, ref, evidence):
    """已实际履行的引文须在同一可定位原文中对应具体付款义务。"""
    payer = re.match(REFUND_PARTY, statement)
    quote = ref["quote"]
    if not payer or ATTRIBUTED.search(quote):
        return None
    if explicit_completed_payment(statement, ref, evidence.get(ref["evidence_id"])):
        return ref
    if (payer[0] in quote and re.search(r"(?:调解|和解)协议", quote)
            and SETTLEMENT_PAYMENT.search(quote) and not (COMPLETION_OTHER.search(quote) or re.search(r"约定|承诺", quote))):
        return ref
    completion = COMPLETION_FACT.search(quote)
    if not completion:
        return None
    position = ref["start"] + completion.start()
    item = evidence.get(ref["evidence_id"])
    if not item or item.text[ref["start"]:ref["end"]] != quote:
        return None
    full_sentence = re.compile(r"[。！？!?\r\n]")
    boundaries = [hit.end() for hit in full_sentence.finditer(item.text, 0, position)]
    current_start = boundaries[-1] if boundaries else 0
    context_start = boundaries[-2] if len(boundaries) > 1 else 0
    boundary = full_sentence.search(item.text, position)
    end = boundary.end() if boundary else len(item.text)
    current = item.text[current_start:end]
    context = item.text[context_start:end]
    if (end-context_start > 700 or end < ref["end"] or COMPLETION_OTHER.search(current)
            or payer[0] not in context or not SETTLEMENT_FORMATION.search(context)
            or not AGREEMENT_PAYMENT.search(context) or ATTRIBUTED.search(context)):
        return None
    return {**ref, "start":context_start, "end":end, "quote":context}


def check_cited_opposition(claim, references, coverage, missing, reason, evidence=None):
    statement = claim["statement"]
    historical_profit = HISTORICAL_PROFIT.search(statement)
    production_result = FAILED_PRODUCTION.search(statement) and not PRODUCT_CAUSATION.search(statement)
    delivery_result = DELIVERY_EVENT.search(statement) and not (DELIVERY_QUALITY.search(statement) or REJECTED_DELIVERY.search(statement))
    labor_contract = SIGNED_AGREEMENT.search(statement) and re.search(r"劳动合同|用工协议",statement) and not re.search(r"唯一|仅|劳动关系|用人单位身份",statement)
    earlier_nonpayment = BEFORE_SETTLEMENT.search(statement) and BEFORE_NONPAYMENT.search(statement)
    completed_nonpayment = AFTER_COMPLETION.search(statement) and BEFORE_NONPAYMENT.search(statement)
    gaps = []
    delivery_gap = "该引文涉及验收、调试或产品质量，未记载相反的实际交付事实。"
    checked = []
    for ref in references:
        gap = None
        if ref["relation"] == "OPPOSE":
            quote = ref["quote"]
            if payment_arrangement_only(statement, ref, evidence or {}):
                gap = "该原文仅记载付款安排，未证明所核期间实际未付款或未付清。"
            elif completed_nonpayment:
                completed = completed_settlement_reference(statement, ref, evidence or {})
                if completed is None:
                    gap = "该引文未明确证明同一调解或和解协议的付款义务已经全部实际履行，需核对履行记录及事项关联。"
                else:
                    ref = completed
            elif historical_profit and FINAL_PROFIT.search(quote) and not NO_PROFIT.search(quote):
                gap = "单笔交易的累计或最终盈亏不能直接否定期间内曾有盈利或实际获得分配。需核对具体交易和结算记录。"
            elif (production_result and re.search(r"辩称|主张|认为|表示|解释", quote)
                  and re.search(r"导致|造成|由于|因为|原因", quote) and FAILED_OPERATION.search(quote)
                  and not SUCCESSFUL_PRODUCTION.search(quote)):
                gap = "该引文争议生产失败的原因，但未记载实际生产出合格产品，不能直接反驳生产结果。"
            elif (delivery_result and ACCEPTANCE_DISPUTE.search(quote) and not REJECTED_DELIVERY.search(quote)
                  and not (DELIVERY_EVENT.search(quote) and DELIVERY_COUNT.search(quote)
                           and set(DELIVERY_COUNT.findall(statement)) - set(DELIVERY_COUNT.findall(quote)))):
                gap = delivery_gap
            elif labor_contract and WORKPLACE_MANAGEMENT.search(quote) and not (SIGNED_AGREEMENT.search(quote) or LABOR_CONTRACT_DENIAL.search(quote)):
                gap = "该引文记载工作地点或管理主体，未否定当事人实际订立劳动合同的行为。"
            elif (earlier_nonpayment and SETTLEMENT_PAYMENT.search(quote) and not BEFORE_SETTLEMENT.search(quote)
                  and any(ref["relation"]=="SUPPORT" and BEFORE_NONPAYMENT.search(ref["quote"]) for ref in references)):
                gap = "后来或期间未明确的付清事实不能直接否定和解前存在未付款的事实，须核对同一期间的给付。"
            elif (ACTUAL_REFUND_ASSERTION.search(statement) and not date_keys(statement)
                  and not (CONTINUING_REFUND_REFUSAL.search(statement) or re.search(r"当日|当时|之前|之后|期间|未(?:实际)?退还", statement))
                  and HISTORICAL_REFUND_REFUSAL.search(quote) and not CONTINUING_REFUND_REFUSAL.search(quote)):
                gap = "一次拒绝退款仅证明当时的拒付事实，不能直接否定未经限定时间的后来实际退款，须核对后续履行。"
            elif historical_payment_opposition(statement, quote):
                gap = "历史欠款情况或不同给付项目的未付记录，未明确否定所核实际付款，须核对对应项目和履行期间。"
        if gap:
            gaps.append(gap)
            ref = {**ref, "relation": "CONTEXT", "reason": gap}
        checked.append(ref)
    if not gaps:
        return checked, coverage, missing, reason
    if (coverage == "PARTIAL" and all(gap == delivery_gap for gap in gaps) and
            not any(ref["relation"] == "OPPOSE" for ref in checked) and
            any(ref["relation"] == "SUPPORT" and exact_delivery_support(statement, ref["quote"]) for ref in checked)):
        return checked, "FULL", [], "实际引文完整记载该交付事实，验收和调试争议另作上下文。"
    if not any(ref["relation"] in {"SUPPORT", "OPPOSE"} for ref in checked):
        coverage = "UNCERTAIN"
    return checked, coverage, list(dict.fromkeys([*gaps, *missing]))[:20], gaps[0]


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
