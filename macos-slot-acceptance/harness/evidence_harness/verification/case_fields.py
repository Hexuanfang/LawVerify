"""案件事实字段的保守归一化。原值仍由引用和批准配置保留。"""

from datetime import date
from decimal import Decimal, localcontext
import re


AMOUNT = re.compile(r"(?P<prefix>人民币|CNY|USD|美元|EUR|欧元)?[ \t]*(?P<value>\d{1,16}(?:,\d{3})*(?:\.\d{1,8})?)[ \t]*(?P<scale>亿|万)?[ \t]*(?P<unit>人民币|CNY|USD|美元|EUR|欧元|元)?\Z")
CURRENCIES = {"人民币": "CNY", "CNY": "CNY", "美元": "USD", "USD": "USD", "欧元": "EUR", "EUR": "EUR"}
ISO_DATE = re.compile(r"(?P<year>\d{4})(?:-(?P<month>\d{2})(?:-(?P<day>\d{2}))?)?\Z")
CHINESE_DATE = re.compile(r"(?P<year>\d{4})年(?:(?P<month>\d{1,2})月(?:(?P<day>\d{1,2})日)?)?\Z")


def normalize_amount(value):
    # 不把无币种的裸数字解释成某一外币，也不把金额大小相同解释成同一笔交易。
    match = AMOUNT.fullmatch(value.strip())
    if not match:
        return None
    number = match["value"]
    if "," in number and not re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", number):
        return None
    currencies = {CURRENCIES[part] for part in (match["prefix"], match["unit"]) if part in CURRENCIES}
    if len(currencies) > 1:
        return None
    scale = {None: Decimal(1), "万": Decimal(10_000), "亿": Decimal(100_000_000)}[match["scale"]]
    plain = number.replace(",", "")
    if len(plain.partition(".")[0]) > 16:
        return None
    with localcontext() as context:
        context.prec = 48
        amount = Decimal(plain) * scale
        canonical = format(amount.normalize(), "f")
    return {"value": canonical, "currency": next(iter(currencies), None)}


def normalize_date(value):
    if "至" in value:
        parts = value.split("至")
        if len(parts) != 2:
            return None
        first, last = map(normalize_date, parts)
        if (first and last and first["precision"] == last["precision"] == "DAY"
                and first["value"] <= last["value"]):
            return {"value": [first["value"], last["value"]], "precision": "RANGE"}
        return None
    match = ISO_DATE.fullmatch(value.strip()) or CHINESE_DATE.fullmatch(value.strip())
    if not match:
        return None
    year, month, day = (int(match[name]) if match[name] else None for name in ("year", "month", "day"))
    try:
        parsed = date(year, month or 1, day or 1)
    except ValueError:
        return None
    if day is not None:
        return {"value": parsed.isoformat(), "precision": "DAY"}
    if month is not None:
        return {"value": parsed.isoformat()[:7], "precision": "MONTH"}
    return {"value": parsed.isoformat()[:4], "precision": "YEAR"}


def normalize_field(name, raw):
    if not isinstance(raw, str) or not raw.strip():
        return None
    if name == "amount":
        return normalize_amount(raw)
    if name == "currency":
        currency = CURRENCIES.get(raw.strip())
        return {"value": currency} if currency else None
    if name in {"date", "period_start", "period_end"}:
        return normalize_date(raw)
    if name == "polarity":
        value = {"是": "AFFIRMED", "已": "AFFIRMED", "肯定": "AFFIRMED", "AFFIRMED": "AFFIRMED",
                 "否": "DENIED", "未": "DENIED", "否定": "DENIED", "DENIED": "DENIED"}.get(raw.strip())
        return {"value": value} if value else None
    return {"value": raw.strip()}


def source_role(kind):
    if kind in {"银行回单", "银行流水", "放款及还款流水", "货款分配流水", "签收单", "验收单", "送货单", "交付记录"}:
        return "PERFORMANCE_RECORD"
    if kind in {"合同", "买卖合同", "借款合同", "补充协议", "仲裁协议"}:
        return "CONTRACT_TERM"
    if kind in {"民事判决书", "民事裁定书", "仲裁裁决书", "裁判文书"}:
        return "ADJUDICATION_RECORD"
    if kind in {"起诉状", "民事起诉状", "答辩状", "上诉状", "仲裁申请书", "仲裁答辩书", "证人证言"}:
        return "PARTY_STATEMENT"
    if kind in {"送达回证", "民事送达回证"}:
        return "SERVICE_RECORD"
    return "UNKNOWN"
