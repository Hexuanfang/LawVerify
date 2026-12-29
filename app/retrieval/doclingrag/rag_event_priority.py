"""复杂原段的扩展证据位置，优先补齐仍未覆盖的具体事件原文。"""

from decimal import Decimal, InvalidOperation
import re

import numpy as np

from .rag_features import chargrams
from .rag_priority import (COMPLEX_QUERY_LIMIT, SECONDARY_STATEMENT, SUMMARY, TOP_FIVE,
                           comparison_text, identifiers, ordinary_query_limit)
from .rag_support import DATE, PART_DATE, anchor_values, compatible_value, numeric


ASSET = re.compile(r"股票|证券|股权|股份|股价|持仓|持股|港股|炒股|仓位")
SELL = re.compile(r"卖出|出售|清仓|卖掉|转让")
COMPLETED = re.compile(r"实际|最终|已经|自行|全部|清仓|已于")
EXTERNAL_CASE = re.compile(r"该案中|在该案中|该案确立|该案与本案")
SALE_NEGATION = re.compile(r"(?:未|不|没有|拒绝|否认|避免)(?:再|继续|实际|自行)?$")
RETROSPECTIVE = re.compile(r"已经|已")
SALE_SPEECH = re.compile(
    r"(?:我|本人)(?:已经|已|刚刚|刚|自己|就|都|把|将){0,6}(?:所持|全部|所有)?(?:股票|证券|股份|股权|这只票|这个票)"
    r"(?:已经|已|都|全部)?(?:卖了|卖掉了|卖出了|出售了|清仓了)"
    r"|(?:股票|证券|股份|股权)(?:我|本人)(?:已经|已|刚刚|刚|都)?(?:卖了|卖掉了|卖出了|出售了|清仓了)"
)
DEMAND = re.compile(r"结清|结算|给我.{0,3}钱|把钱给我|还钱|给付|支付")
QUERY_SETTLEMENT = re.compile(r"结算|结清|偿还|清偿|终止|了结")
QUERY_HOLD = re.compile(r"继续持仓|继续持有|持仓建议|继续拿着|继续留着")
HOLD_QUESTION = re.compile(r"(?:继续|还要|还|一直)?(?:拿着|留着|持有|持仓)(?:吗|么|[？?])")
HOLD_ADVICE = re.compile(r"(?:拿着|留着|持有|持仓)(?:吧|先)|先(?:拿着|留着|持有)|(?:不能|不要|别|不宜)(?:抛|卖)")
HOLD_REPLY = re.compile(r"我看着呢|没事儿|没事|等等|等反弹|不着急|没问题")
REASONS = {
    "横盘": re.compile(r"横盘|横着|盘整"),
    "筑底": re.compile(r"筑底|底部"),
    "洗盘": re.compile(r"洗盘|打压"),
    "降息": re.compile(r"降息|利率下调"),
    "房地产": re.compile(r"房地产"),
    "反弹": re.compile(r"反弹|大涨|暴涨"),
    "政策": re.compile(r"政策|降息|加息|利率调整|货币宽松|货币紧缩|调控"),
    "财报": re.compile(r"财报|业绩"),
}
THRESHOLD = re.compile(r"(?:(\d[\d,.]*)元?(?:的)?(?:止损线|止损阈值|止损限额)|(?:止损线|止损阈值|止损限额)(?:为|是|[:：])?(\d[\d,.]*)元?)")
LOSS_VALUE = re.compile(r"(?:亏损|亏了|损失)\s*(\d[\d,.]*)")
SHARE_PAYMENT = re.compile(r"每人|一人|各半|各承担|/2|÷2")
PAYMENT = re.compile(r"已被接收|转账|已支付|已付款|收款")
HALF_EQUATION = re.compile(r"(\d[\d,.]*)[/÷]2=(\d[\d,.]*)")
SUM_EQUATION = re.compile(r"(\d[\d,.]*(?:\+\d[\d,.]*)+)=(\d[\d,.]*)")
PAYMENT_AMOUNT = re.compile(r"[¥￥](\d[\d,.]*)|(?:转账金额|付款金额|支付金额|收款金额)(?:为|[:：])?(\d[\d,.]*)")
APPROX = re.compile(r"(?:约|大约|大概)\s*(\d[\d,.]*)(万|亿)?(?:余|多|左右|上下)?元")
PROFIT = re.compile(r"盈利|收益|利润|分得|获利")
PROFIT_RECORD = re.compile(r"累计(?:盈利|利润|收益)(?:每人|一人|各自)?[^。！？\r\n]{0,110}")
RESULT_VALUE = re.compile(r"(?:=|为|合计|共计)(\d[\d,.]*)")
LEDGER = re.compile(r"交易明细|交易记录|交割单")
LEDGER_FIELDS = [re.compile(r"成交价"), re.compile(r"成交量"), re.compile(r"成交额"),
                 re.compile(r"实现盈亏|累计盈亏"), re.compile(r"卖出清仓|买入建仓")]
LOSS_CONTEXT = re.compile(r"投资亏损|巨额亏损|实现亏损|证券账户.{0,20}亏损|涉案股票.{0,20}亏损")
QUERY_RISK = re.compile(r"经营危机|市场.{0,4}风险|重大利空|违约|暴雷|清盘|退市")
NEWS = re.compile(r"资讯|公告|报道|新闻")
RISK_EVENTS = [re.compile(r"违约|暴雷|爆雷"), re.compile(r"清盘|退市|停牌"), re.compile(r"经营危机|负面消息|风险")]


def compact(text):
    return re.sub(r"\s+", "", comparison_text(text))


def nearest_dates(text):
    matches = [*DATE.finditer(text), *PART_DATE.finditer(text)]
    if not matches:
        return set()
    values = anchor_values(max(matches, key=lambda m: (m.end(), m.end()-m.start()))[0])
    return {v for v in values if v.startswith("date:") or v.startswith("md:") and
            not any(x.startswith("date:") and x.endswith(v[3:]) for x in values)}


def date_support(expected, available):
    return max((max(compatible_value(value, available),
                    .5 if value.startswith("md:") and any(v.startswith("date:") and v.endswith(value[3:]) for v in available) else 0.)
                for value in expected), default=0.)


def amount(value):
    try:
        return numeric(value)
    except (InvalidOperation, ValueError, KeyError):
        return None


def settled_threshold(text, losses, threshold):
    """只给同一超阈值亏损的分担算式及相应付款金额共同出现的记录额外优先级。"""
    shares = set()
    for match in HALF_EQUATION.finditer(text):
        loss, part = map(amount, match.groups())
        if loss is not None and part is not None and loss in losses and loss > threshold and loss/2 == part:
            shares.add(part)
    paid = {value for match in PAYMENT_AMOUNT.finditer(text)
            if PAYMENT.search(text[max(0, match.start()-20):match.end()+20]) and
            (value := amount(match[1] or match[2])) is not None}
    if shares & paid:
        return True
    for match in SUM_EQUATION.finditer(text):
        addends = [amount(value) for value in match[1].split("+")]
        total = amount(match[2])
        if None not in addends and total is not None and sum(addends) == total and shares & set(addends) and total in paid:
            return True
    return False


def sale_signals(query, texts, direct, sources, relevance):
    sale_dates = set()
    completed_sale = False
    for match in SELL.finditer(query):
        preceding = query[max(0, match.start()-42):match.start()]
        if SALE_NEGATION.search(compact(preceding)):
            continue
        local = preceding + query[match.start():match.end()+18]
        local_dates = nearest_dates(preceding) or nearest_dates(query[match.end():match.end()+18])
        sale_dates.update(local_dates)
        completed_sale |= bool(local_dates or COMPLETED.search(local))
    if not ASSET.search(compact(query)) or not completed_sale:
        return {}
    dated, demands, speech = [], [], []
    expected_years = {value[5:9] for value in sale_dates if value.startswith("date:")}
    for text, allowed in zip(texts, direct, strict=True):
        matches = []
        if allowed:
            for occurrence in SALE_SPEECH.finditer(text):
                available = nearest_dates(text[max(0, occurrence.start()-40):occurrence.start()])
                strength = date_support(sale_dates, available)
                actual_years = {value[5:9] for value in available if value.startswith("date:")}
                if expected_years and actual_years and not expected_years & actual_years:
                    continue
                # 无同日记录的事后陈述仍可供核对支付要求，但不增加成交日期的支持。
                if sale_dates and available and strength == 0 and not RETROSPECTIVE.search(occurrence[0]):
                    continue
                matches.append((occurrence, strength))
        speech.append(float(bool(matches)))
        dated.append(max((strength for _, strength in matches), default=0.))
        demands.append(float(any(DEMAND.search(compact(text[match.end():match.end()+75])) for match, _ in matches)))
    signals = {"completed_sale_date": np.asarray(dated)} if sale_dates else {"completed_sale": np.asarray(speech)}
    if QUERY_SETTLEMENT.search(compact(query)) and any(demands):
        # 最多两份相关原件中的直接支付要求，各自保留来源，重复陈述不是独立事实。
        eligible = [source for source in sorted(set(sources))
                    if any(value and current == source for value, current in zip(demands, sources, strict=True))]
        eligible.sort(key=lambda source: -max(float(relevance[i]) for i, current in enumerate(sources)
                                              if current == source and demands[i]))
        for source in eligible[:2]:
            signals[("sale_demand", source)] = np.asarray([value if current == source else 0.
                                                          for value, current in zip(demands, sources, strict=True)])
    return signals


def holding_signals(query, texts, direct):
    if not QUERY_HOLD.search(query):
        return {}
    hold, contexts = [], []
    for text, allowed in zip(texts, direct, strict=True):
        questions = list(HOLD_QUESTION.finditer(text)) if allowed else []
        advice = list(HOLD_ADVICE.finditer(text)) if allowed else []
        reply = any(HOLD_REPLY.search(text[match.end():match.end()+150]) for match in questions)
        paired = any(abs(first.start()-second.start()) <= 160 for first in questions for second in advice)
        hold.append(1. if paired else .75 if advice else .6 if reply else .35 if questions else 0.)
        contexts.append([compact(text[max(0, match.start()-75):match.end()+110]) for match in questions+advice])
    signals = {"holding_dialogue": np.asarray(hold)}
    for name, pattern in REASONS.items():
        if pattern.search(query):
            signals[("holding_reason", name)] = np.asarray([
                strength if any(pattern.search(context) for context in passages) else 0.
                for strength, passages in zip(hold, contexts, strict=True)])
    return signals


def event_signals(query, texts, sources, relevance):
    """按原段中的实际事件收集局部证据线索，保持原件身份及事实核验边界。"""
    query = comparison_text(query)
    query_text = compact(query)
    if EXTERNAL_CASE.search(query_text):
        return {}
    normalized = [comparison_text(text) for text in texts]
    compacted = [compact(text) for text in texts]
    expected_ids = identifiers(query)
    direct = []
    for text, original in zip(compacted, normalized, strict=True):
        actual_ids = identifiers(original)
        direct.append(not SUMMARY.search(text) and not any(
            not expected_ids[kind] & actual_ids[kind] for kind in expected_ids.keys() & actual_ids.keys()))
    signals = sale_signals(query, normalized, direct, sources, relevance)
    signals.update(holding_signals(query_text, normalized, direct))
    limit = THRESHOLD.search(query_text)
    if limit and (threshold := amount(limit[1] or limit[2])):
        values = []
        for text, allowed in zip(normalized, direct, strict=True):
            losses = {value for match in LOSS_VALUE.finditer(text) if (value := amount(match[1])) is not None}
            comparable = allowed and any(value > threshold for value in losses)
            if comparable and settled_threshold(text, losses, threshold):
                values.append(1.5)
            elif comparable and SHARE_PAYMENT.search(text) and PAYMENT.search(text):
                values.append(.75+.2*min(2, len(losses)))
            else:
                values.append(0.)
        signals["historical_threshold_comparison"] = np.asarray(values)
    approximate = APPROX.search(query_text)
    if approximate and PROFIT.search(query_text[max(0, approximate.start()-35):approximate.end()]):
        expected = amount(approximate[1]+(approximate[2] or ""))
        if expected:
            values = []
            for text, allowed in zip(normalized, direct, strict=True):
                candidates = [value for clause in PROFIT_RECORD.finditer(text) for match in RESULT_VALUE.finditer(clause[0])
                              if (value := amount(match[1])) is not None] if allowed else []
                values.append(max((1.-float(abs(expected-value)/expected) for value in candidates
                                   if 0 <= value-expected <= expected*Decimal(".1")), default=0.))
            signals["approximate_profit_record"] = np.asarray(values)
    if ASSET.search(query_text) and LOSS_CONTEXT.search(query_text):
        signals["actual_transaction_ledger"] = np.asarray([
            min(1., sum(bool(pattern.search(text)) for pattern in LEDGER_FIELDS)/4)
            if allowed and LEDGER.search(text) else 0. for text, allowed in zip(compacted, direct, strict=True)])
    if ASSET.search(query_text) and QUERY_RISK.search(query_text):
        signals["market_event_original"] = np.asarray([
            min(1., .35*sum(bool(pattern.search(text)) for pattern in RISK_EVENTS))
            if allowed and NEWS.search(text) else 0. for text, allowed in zip(compacted, direct, strict=True)])
    return {name: values for name, values in signals.items() if values.any()}


def allocate_extended(query, ordered, relevance, facts, raw, blended, joint, mass, anchors, texts, sources):
    """保留基础五条，只替换复杂原段扩展位置中事实增量不足的候选。"""
    if ordinary_query_limit(query) <= TOP_FIVE or len(ordered) <= COMPLEX_QUERY_LIMIT:
        return ordered
    events = event_signals(query, texts, sources, relevance)
    if not events:
        return ordered
    matrix = np.column_stack(list(events.values()))
    support = blended.copy()
    support[:, ~anchors] *= np.sqrt(raw[:, ~anchors])
    support[:, anchors] = (support[:, anchors] + joint[:, anchors])/2
    weights = mass/max(mass.sum(), 1e-9)
    grams = [chargrams(text) for text in texts]
    secondary = [bool(SECONDARY_STATEMENT.search(compact(text))) for text in texts]
    selected = list(ordered[:COMPLEX_QUERY_LIMIT])
    for _ in range(3):
        current = matrix[selected].max(axis=0)
        supported = support[selected].max(axis=0)
        anchor_present = (raw[selected][:, anchors] > 0).any(axis=0)
        available = [i for i in ordered if i not in selected]
        best = None
        for position in range(TOP_FIVE, COMPLEX_QUERY_LIMIT):
            removed = selected[position]
            kept = selected[:position]+selected[position+1:]
            after = np.maximum(matrix[available], matrix[kept].max(axis=0))
            gains = after-current
            # 只在有新事件线索且其他已找到的事件和明确原文值不丢失时替换。
            valid = (gains > .1).any(axis=1) & (gains >= -.001).all(axis=1)
            anchor_after = (raw[available][:, anchors] > 0) | (raw[kept][:, anchors] > 0).any(axis=0)
            valid &= (anchor_after | ~anchor_present).all(axis=1)
            after_support = np.maximum(support[available], support[kept].max(axis=0))
            loss = np.maximum(supported-after_support, 0.) @ weights
            duplicate = max(len(grams[removed] & grams[i])/max(1, len(grams[removed] | grams[i])) for i in kept)
            value = gains.sum(axis=1)-2.*loss+.22*relevance[available]-.12*relevance[removed]+.04*duplicate+.04*secondary[removed]
            for i in np.flatnonzero(valid):
                candidate = available[int(i)]
                decision = (float(value[i]), float(gains[i].sum()), -position, -candidate)
                if best is None or decision > best:
                    best = decision
        if best is None or best[0] < .2:
            break
        selected[-best[2]] = -best[3]
    return selected + [i for i in ordered if i not in selected]
