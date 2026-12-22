"""普通文书前五条引文的事实覆盖与潜在差异分配。"""

from collections import defaultdict
from decimal import Decimal, InvalidOperation
import re
from unicodedata import normalize

from .rag_support import HAN_NUMBER, numeric, query_facts


TOP_FIVE = 5
COMPLEX_QUERY_LIMIT = 10
AMOUNT = re.compile(rf"(?P<number>\d[\d,.]*|[{HAN_NUMBER}]+)(?P<unit>万|亿)?(?:元|块钱|块)")
AMOUNT_ROLES = {
    "loss": re.compile(r"亏损|亏了|亏钱|亏|损失"),
    "gain": re.compile(r"盈利|利润|获利|赚了|赚取"),
    "owed": re.compile(r"尚欠|仍欠|未付|应付|欠款|余额"),
    "paid": re.compile(r"已付|已支付|付款|支付|转账|汇款|还款|收款"),
    "agreed": re.compile(r"合同总价|合同金额|订单金额|约定金额|约定价款"),
}
IDENTIFIER = re.compile(
    r"(交易流水号|银行流水号|流水号|合同编号|合同号|订单编号|订单号|回单编号|回单号)"
    r"\s*(?:为|[:：#])?\s*([A-Z0-9]+(?:[.\-_/][A-Z0-9]+)*)", re.I | re.ASCII
)
CONDITIONAL = re.compile(r"如果|若|假如|如未|除非|否则|条件")
ALTERNATIVE_CONDITION = re.compile(r"如果没|如果不|若未|若不|如未|否则")
SETTLEMENT = re.compile(r"结算|结清|还清|清偿|了结")
FINAL_SETTLEMENT = re.compile(r"终止|结束|最终|届满|到期|清仓")
SETTLEMENT_TIME = re.compile(r"年底|年末|月底|月末|次日|之后|以前|以后|日[前后]|月[前后]|年[前后]|\d{1,2}月\d{1,2}日")
SETTLEMENT_AMOUNT = re.compile(r"(?:结清|还清|清偿|支付|给付).{0,4}\d+(?:\.\d+)?[万亿]")
SUMMARY = re.compile(r"证据目录|证明目的|汇总证明|诉讼请求")
SECONDARY_STATEMENT = re.compile(r"证据目录|证明目的|汇总证明|诉讼请求|原[、,]被告|原告.{0,8}被告|被告.{0,8}原告")
EQUAL_SHARE = re.compile(r"五五|各[自占]?一半|一人(?:承担|分得|分担|支付)?一半|对半|各半|各(?:占)?50%")
DIRECT_SHARE = re.compile(r"各[自占]?一半|一人(?:承担|分得|分担|支付)?一半|对半|各半|各(?:占)?50%")
SHARING = re.compile(r"分[担配成]|分摊|承担|盈亏|亏损|盈利|利润|收益")
PARTY_REFERENCE = re.compile(r"原告|被告|答辩人|申请人|被申请人|对方|上诉人|被上诉人")
PLEADING_TITLE = re.compile(r"民事起诉状|民事答辩状|民事上诉状|仲裁申请书|仲裁答辩书|反诉状")


def ordinary_query_limit(query):
    """桌面原段关联按现有事实评分单位决定 5 条或 10 条预算。"""
    facts = query_facts(query)
    anchors = sum(fact["kind"] == "anchor" for fact in facts)
    return COMPLEX_QUERY_LIMIT if max(anchors, len(facts)-anchors) >= 3 else TOP_FIVE


def comparison_text(text):
    # 识别 OCR 字内空格，保留原始行与表格单元格的分隔。
    return re.sub(r"[^\S\r\n\t]+", "", normalize("NFKC", text))


def money_mentions(text):
    for match in AMOUNT.finditer(text):
        try:
            value = numeric(match["number"] + (match["unit"] or ""))
        except (InvalidOperation, ValueError, KeyError):
            continue
        yield match, value


def role_amounts(text):
    result = []
    for match, value in money_mentions(text):
        left = re.split(r"[。；;！？\r\n\t]", text[max(0, match.start()-16):match.start()])[-1]
        roles = [(found.end(), role) for role, pattern in AMOUNT_ROLES.items() for found in pattern.finditer(left)]
        if roles:
            result.append((max(roles)[1], value))
    return result


def identifiers(text):
    grouped = defaultdict(set)
    for label, value in IDENTIFIER.findall(text):
        kind = "合同" if label.startswith("合同") else "订单" if label.startswith("订单") else "交易"
        grouped[kind].add(value.casefold())
    return grouped


def potential_counter_score(query, evidence):
    """仅为候选位置估计可核对的差异线索，不作证据真伪或事实结论判断。"""
    query, evidence = comparison_text(query), comparison_text(evidence)
    if SUMMARY.search(evidence):
        return 0.
    expected_ids, actual_ids = identifiers(query), identifiers(evidence)
    if any(not expected_ids[kind] & actual_ids[kind] for kind in expected_ids.keys() & actual_ids.keys()):
        return 0.
    score = 0.
    expected, actual = role_amounts(query), role_amounts(evidence)
    for role, amount in expected:
        if amount < 100:
            continue
        for actual_role, other in actual:
            if role != actual_role:
                continue
            # 同类金额精度不同且差异可由舍入解释时，不优先当作金额差异。
            rounding = max(Decimal(1).scaleb(amount.as_tuple().exponent),
                           Decimal(1).scaleb(other.as_tuple().exponent)) / 2
            distance = abs(amount-other)
            relative = distance / amount
            if distance > rounding and relative <= Decimal(".01"):
                score = max(score, 1. - float(relative)*25)
    if FINAL_SETTLEMENT.search(query) and SETTLEMENT.search(query):
        for match in CONDITIONAL.finditer(evidence):
            passage = evidence[max(0, match.start()-10):match.end()+85]
            if (SETTLEMENT.search(passage) and SETTLEMENT_TIME.search(passage)
                    and (AMOUNT.search(passage) or SETTLEMENT_AMOUNT.search(passage))):
                score = max(score, 1.25 if ALTERNATIVE_CONDITION.search(passage) else .9)
    return score


def allocate_top_five(query, ordered, relevance, facts, raw, blended, joint, mass, anchors, texts):
    """在既有候选池内分配前五，保留高相关候选及必要史料对照。"""
    if len(ordered) <= TOP_FIVE:
        return ordered
    import numpy as np
    from .rag_features import chargrams

    support = blended.copy()
    support[:, ~anchors] *= np.sqrt(raw[:, ~anchors])
    support[:, anchors] = (support[:, anchors] + joint[:, anchors]) / 2
    weights = mass / max(mass.sum(), 1e-9)

    text = comparison_text(query)
    amounts = {"num:" + format(amount.normalize(), "f") for _, amount in money_mentions(text)}
    amount_columns = [i for i, fact in enumerate(facts) if anchors[i] and fact["values"] & amounts]
    exact = raw[:, amount_columns]
    money = (exact > 0) * (.6 + .4*exact)
    normalized = [comparison_text(value) for value in texts]
    share = np.zeros(len(ordered))
    if EQUAL_SHARE.search(text) and SHARING.search(text):
        share = np.asarray([bool(DIRECT_SHARE.search(value) and SHARING.search(value)
                                 and not SECONDARY_STATEMENT.search(value)) for value in normalized])
    counters = np.asarray([potential_counter_score(query, value) if relevance[i] >= .5 else 0.
                           for i, value in enumerate(texts)])
    grams = [chargrams(value) for value in texts]
    selected = list(ordered[:2])
    if PARTY_REFERENCE.search(text):
        pleading = next((i for i in ordered[:TOP_FIVE] if PLEADING_TITLE.search(normalized[i])), None)
        if pleading is not None and pleading not in selected:
            selected.append(pleading)

    while len(selected) < TOP_FIVE:
        gain = np.maximum(support - support[selected].max(axis=0), 0.) @ weights
        value = .65*relevance + .35*gain / max(gain.max(), 1e-9)
        if amount_columns:
            amount_gain = np.maximum(money - money[selected].max(axis=0), 0.).sum(axis=1)
            value += .55*amount_gain / max(amount_gain.max(), 1e-9)
        if not share[selected].any():
            value += .4*share
        if len(selected) == TOP_FIVE-1 and counters.any() and not counters[selected].any():
            # 差异线索占用一个现有位置，确保仍有高相关和必要事实候选。
            value = np.where(counters > 0, counters + relevance, -1e6)
        repeated = np.asarray([max(len(terms & grams[i])/max(1, len(terms | grams[i])) for i in selected)
                               for terms in grams])
        value -= .15*repeated
        value[selected] = -np.inf
        selected.append(max(ordered, key=lambda i: (value[i], -i)))
    return selected + [i for i in ordered if i not in selected]
