import re
from decimal import Decimal
from unicodedata import normalize


PAYMENT = r"(?:支付|付款|还款|偿还|给付|交付|转账|打款|清偿|结清|付清)"
PAID = re.compile(r"(?:已(?:经)?(?:实际)?|实际)" + PAYMENT + r"|(?:于|向)[^。；\n]{1,45}" + PAYMENT)
NEGATIVE = re.compile(r"(?:从未|从来没有|从来未|始终未|此后未(?:再)?|之后未(?:再)?|再未|未再|没有任何)\s*(?:实际)?" + PAYMENT)
ATTRIBUTED = re.compile(r"(?:原告|被告|对方|我方|上诉人|被上诉人|申请人|被申请人|当事人|其)(?:主张|自称|声称|称|表示|陈述)|(?:假设|即使|若|如若|不认可|不承认)")
OBLIGATION = re.compile(r"(?:应当|应于|应在|约定由|约定应|承诺于|承诺将|须于|拟于)[^。；\n]{0,60}" + PAYMENT)
RECEIVED = re.compile(r"(?:已(?:经)?(?:实际)?|实际)(?:收到|收取|到账|入账|收讫|付|款项交付|支付|转账|偿还|清偿|结清)|签收|实收|确认收款")
SETTLED = re.compile(r"结清|付清|清偿完毕|(?:全部|全额)(?:偿还|付清|清偿)")
SENTENCE = re.compile(r"[。！？；!?;\r\n]")
GENERIC_GAP = re.compile(r"(?:请补充|缺少|缺乏|未提供|未找到|没有|暂无)?(?:相关|有效|可用)?(?:证据(?:材料)?|材料|佐证)[。！!]?")
DATE = re.compile(r"(?<!\d)(?:(\d{4})[年/-])?(\d{1,2})(?:月(?:([0-3]?\d)日?)?|[/-]([0-3]?\d))(?!\d)")
QUANTITY = re.compile(r"(?<![\d.])([0-9]+(?:\.\d+)?)(万|亿)?(港元|港币|人民币|美元|元|天|%)")
NUMBER = re.compile(r"(?<![\d.])[0-9]+(?:\.\d+)?(?![\d.])")
CASE_IDENTIFIER = re.compile(r"\(\d{4}\)[\u3400-\u9fffA-Za-z0-9*]{2,40}号")
WORDS = re.compile(r"[\u3400-\u9fff]{2,}|[A-Za-z]+(?:[-_][A-Za-z0-9]+|\d+)*")
GENERIC_WORDS = {"本案", "双方", "原告", "被告", "当事", "事人", "证据", "材料", "相关", "答辩", "诉讼", "主张", "事实", "根据"}
FACT_TERMS = (
    ("清盘呈请", "清盘申请"), ("港股通",), ("担保票据",),
    ("亏损", "损失", "总盈亏", "累计盈亏", "实现盈亏", "浮亏"), ("持仓", "持有", "建仓", "持股"),
    ("卖出", "抛售", "出售"), ("买入", "购入", "购买"),
    ("签署", "签订", "订立"), ("交付", "交货", "送达", "交接"),
    ("签收", "收讫", "收到"), ("验收",), ("违约", "逾期", "未履行"),
    ("选股", "选择股票"), ("分析",), ("操盘", "交易操作"),
)
CHOICE_NOT_TO_SELL = re.compile(r"选择不(?:再)?卖出|(?:未|没有)(?:自行)?决定卖出|(?:自主|自行)决定(?:不卖出|继续持仓)")
EXPLICIT_HOLDING_CHOICE = re.compile(r"(?:决定|选择|同意|明确(?:表示)?|确认)(?:[^。；\n]{0,20})(?:不卖|继续持仓|继续持有)|(?:我|本人)(?:[^。；\n]{0,10})(?:不卖|继续持仓|继续持有)")
HISTORICAL_PROFIT = re.compile(r"(?:历史|曾|阶段性|过程|持仓期间)[^。；\n]{0,35}(?:盈利|利润|收益|分红)|(?:盈利|利润|收益|分红)[^。；\n]{0,15}(?:历史|阶段性)")
FINAL_PROFIT = re.compile(r"累计盈亏|实现盈亏|总亏损|累计亏损|最终亏损")
NO_PROFIT = re.compile(r"(?:从未|始终未|未曾|没有任何|无任何|未实际)(?:[^。；\n]{0,16})(?:盈利|利润|收益|分红|分配)")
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


def factual_exclusion(text):
    """带明确事实数量的具体经过不能仅凭模型排除理由视为已覆盖。"""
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
    identifiers = CASE_IDENTIFIER.findall(re.sub(r"\s+", "", statement))
    if not dates and not quantities and not identifiers:
        return None
    text = "\n".join(compact_numbers(quote) for quote in quotes)
    observed_dates = date_keys(text)
    observed_quantities = quantity_keys(text)
    plain = {Decimal(value) for value in NUMBER.findall(text)}
    checks = [any((year is None or year == sy) and month == sm and (day is None or day == sd)
                  for sy, sm, sd in observed_dates) for year, month, day in dates]
    # 原始账表可能仅记录数值，货币单位由表头提供；日数及比例仍须带对应单位。
    checks.extend((value, unit) in observed_quantities or (unit in {"元", "人民币", "港元", "港币", "美元"}
                   and value in plain) for value, unit in quantities)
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


def missing_event_terms(statement, quotes):
    source = "\n".join(re.sub(r"\s+", "", quote) for quote in quotes)
    missing = [terms[0] for terms in FACT_TERMS if any(term in statement for term in terms)
               and not any(term in source for term in terms)]
    if CHOICE_NOT_TO_SELL.search(statement) and not EXPLICIT_HOLDING_CHOICE.search(source):
        missing.append("当事人作出继续持仓的明确决定")
    return missing


def check_cited_support(claim, references, coverage, missing, reason):
    support = [ref for ref in references if ref["relation"] == "SUPPORT"]
    if not support:
        return references, coverage, missing, reason
    words = source_words(claim["statement"])
    unrelated = set()
    for index, ref in enumerate(references):
        if ref["relation"] != "SUPPORT":
            continue
        actual = quantitative_coverage(claim["statement"], [ref["quote"]])
        if not (actual and actual[0]) and not words.intersection(source_words(ref["quote"])):
            unrelated.add(index)
    if unrelated:
        gap = "该实际引文缺少与主张对应的事项、日期或数值，需核对证明关系。"
        references = [{**ref, "relation": "CONTEXT", "reason": gap} if index in unrelated else ref
                      for index, ref in enumerate(references)]
        support = [ref for ref in references if ref["relation"] == "SUPPORT"]
        if not support:
            return references, "UNCERTAIN", list(dict.fromkeys([gap, *missing]))[:20], gap
        if coverage == "FULL":
            coverage = "PARTIAL"
        missing, reason = list(dict.fromkeys([gap, *missing]))[:20], gap
    result = quantitative_coverage(claim["statement"], [ref["quote"] for ref in support])
    events = missing_event_terms(claim["statement"], [ref["quote"] for ref in support])
    if result is None or result[0] == result[1]:
        if events and coverage == "FULL":
            gap = "实际支持引文未记载所核事项：" + "、".join(events) + "。"
            return references, "PARTIAL", list(dict.fromkeys([gap, *missing]))[:20], gap
        return references, coverage, missing, reason
    gap = "实际支持引文未覆盖主张中的全部明确日期、数值或编号，请补充对应原始记录。"
    if result[0] == 0:
        references = [{**ref, "relation": "CONTEXT", "reason": gap} if ref["relation"] == "SUPPORT" else ref
                      for ref in references]
        coverage = "UNCERTAIN"
    elif coverage == "FULL":
        coverage = "PARTIAL"
    return references, coverage, list(dict.fromkeys([gap, *missing]))[:20], gap


def check_cited_opposition(claim, references, coverage, missing, reason):
    if not HISTORICAL_PROFIT.search(claim["statement"]):
        return references, coverage, missing, reason
    gap = "单笔交易的累计或最终盈亏不能直接否定期间内曾有盈利或实际获得分配。需核对具体交易和结算记录。"
    checked = [{**ref, "relation": "CONTEXT", "reason": gap}
               if ref["relation"] == "OPPOSE" and FINAL_PROFIT.search(ref["quote"]) and not NO_PROFIT.search(ref["quote"])
               else ref for ref in references]
    if checked == references:
        return references, coverage, missing, reason
    if not any(ref["relation"] in {"SUPPORT", "OPPOSE"} for ref in checked):
        coverage = "UNCERTAIN"
    return checked, coverage, list(dict.fromkeys([gap, *missing]))[:20], gap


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
