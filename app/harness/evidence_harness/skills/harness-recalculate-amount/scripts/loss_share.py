import re
from decimal import Decimal, ROUND_HALF_UP, localcontext


AMOUNT = r"\d{1,16}(?:,\d{3})*(?:\.\d{1,2})?"
LOSS = re.compile(r"(?:(?:本案)?(?:全部|总计|总|合计|共计|累计)|本案)亏损[：:\s]*(?P<total>" + AMOUNT + r")\s*元")
SHARE = re.compile(r"(?:五五(?:比例|分担)?|各半|各(?:承担|分担)\s*(?P<rate>\d{1,3}(?:\.\d{1,2})?)\s*%)"
                   r"[^。；\n]{0,80}?(?:应承担(?:的亏损金额)?|应分担(?:的亏损金额)?)\s*(?:为|金额为)?\s*"
                   r"(?P<amount>" + AMOUNT + r")\s*元")
DEMAND = re.compile(r"(?:主张(?:的)?|诉请(?:被告|答辩人)?承担)\s*(?P<demand>" + AMOUNT + r")\s*元"
                    r"[^。；\n]{0,60}?超出[^。；\n]{0,30}?(?P<amount>" + AMOUNT + r")\s*元")
TIERED = re.compile(
    r"亏损(?P<limit>" + AMOUNT + r")\s*元以内[^。；\n]{0,25}?五五(?:比例)?分(?:担)?[^。；\n]{0,25}?承担"
    r"(?P<first>" + AMOUNT + r")\s*元[^。；\n]{0,40}?总亏损(?P<total>" + AMOUNT + r")\s*元中剩余(?:的)?"
    r"(?P<remaining>" + AMOUNT + r")\s*元[^。；\n]{0,45}?五五(?:比例)?分担[^。；\n]{0,35}?另行承担"
    r"(?P<second>" + AMOUNT + r")\s*元[^。；\n]{0,30}?合计[^。；\n]{0,20}?应承担(?P<sum>" + AMOUNT + r")\s*元"
)
CENT = Decimal("0.01")


def amount(value):
    return Decimal(value.replace(",", ""))


def calculation(fragment, start, end, statement, detail, calculated, asserted, premise):
    difference = calculated - asserted
    reason = f"{detail}；文书列示 {asserted:.2f} 元，复算差额 {difference:.2f} 元。"
    reason += ("算术一致。" if difference == 0 else "算术不一致。") + premise
    return {"claim_id": "d1", "start": start, "end": end, "quote": fragment[start:end],
            "statement": statement, "search_status": "NOT_RUN", "assessment_complete": True,
            "verdict": "INDETERMINATE" if difference == 0 else "CONTRADICTED", "reason": reason,
            "missing": [premise], "references": []}


def tiered_loss_checks(fragment, match):
    # 文书以假设分段论证分担额，应核对阈值、剩余金额以及分别取分后的合计。
    with localcontext() as context:
        context.prec = 48
        limit, total = amount(match["limit"]), amount(match["total"])
        first_loss = min(limit, total)
        remaining = total - first_loss
        first = (first_loss / 2).quantize(CENT, rounding=ROUND_HALF_UP)
        second = (remaining / 2).quantize(CENT, rounding=ROUND_HALF_UP)
        entries = (
            ("假设分段首段分担额", f"{first_loss:.2f} ÷ 2 = {first:.2f} 元", first, "first"),
            ("假设分段剩余亏损", f"{total:.2f} − {first_loss:.2f} = {remaining:.2f} 元", remaining, "remaining"),
            ("假设分段剩余分担额", f"{remaining:.2f} ÷ 2 = {second:.2f} 元", second, "second"),
            ("假设分段合计分担额", f"{first:.2f} + {second:.2f} = {first + second:.2f} 元", first + second, "sum"),
        )
        return [calculation(fragment, match.start(), match.end(), label, detail, expected, amount(match[key]),
                            "按文书假设的分段和比例复算，实际分担约定及其适用范围仍需核实。")
                for label, detail, expected, key in entries]


def loss_share_checks(fragment):
    """仅复算文书明列的分担比例与差额；事实基础仍由 S1/S2 核对。"""
    tiered = TIERED.search(fragment)
    if tiered is not None:
        return tiered_loss_checks(fragment, tiered)
    totals = list(LOSS.finditer(fragment))
    if len(totals) != 1:
        return []
    total, = totals
    if re.search(r"以内|中剩余|另行承担|分段", fragment):
        return []
    share = SHARE.search(fragment, total.end())
    if share is None or share.start() - total.end() > 100:
        return []
    ratio = Decimal(share["rate"]) / 100 if share["rate"] is not None else Decimal("0.5")
    if not 0 <= ratio <= 1:
        return []
    with localcontext() as context:
        context.prec = 48
        loss, claimed_share = amount(total["total"]), amount(share["amount"])
        expected_share = (loss * ratio).quantize(CENT, rounding=ROUND_HALF_UP)
        results = [calculation(fragment, total.start(), share.end(), "亏损分担金额（按文书所列比例复算）",
                               f"{loss:.2f} × {ratio * 100:g}% = {expected_share:.2f} 元（四舍五入到分）",
                               expected_share, claimed_share,
                               "仍需原始损失记录与分担比例约定支持计算前提。")]
        demand = DEMAND.search(fragment, share.end())
        if demand is not None and demand.start() - share.end() <= 80:
            requested, claimed_excess = amount(demand["demand"]), amount(demand["amount"])
            excess = requested - expected_share
            results.append(calculation(fragment, share.start(), demand.end(), "诉请超出金额（按文书列值复算）",
                                       f"{requested:.2f} − {expected_share:.2f} = {excess:.2f} 元",
                                       excess, claimed_excess,
                                       "仍需核实实际诉请金额，并确认损失与分担前提。"))
    return results
