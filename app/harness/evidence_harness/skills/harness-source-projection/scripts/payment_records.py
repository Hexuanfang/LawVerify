"""单笔交易的保守投影。只对完整记录比较金额，所有坐标均指向未经改写的原文。"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import re
from unicodedata import normalize


_RECORD = re.compile(
    r"(?P<party>[\u4e00-\u9fff]{1,30}(?:公司|银行|事务所|中心|集团))于"
    r"(?P<year>[0-9]{4})年(?P<month>[0-9]{1,2})月(?P<day>[0-9]{1,2})日"
    r"(?P<action>支付|收到|退还|转账支付)(?P<kind>交易|回单|流水)?编号[:：]?"
    r"(?P<number>[A-Za-z0-9][A-Za-z0-9._/-]{1,30})的"
    r"(?P<purpose>货款|服务费|运输费|预付款|工程款|定金|租金|价款|保证金)"
    r"人民币(?P<amount>[0-9][0-9, \t\u3000]*(?:\.[0-9]{1,2})?)元[。.]?"
)
_AMOUNT = re.compile(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?")
_AMBIGUOUS = re.compile(
    r"未|拟|约定|应当|将|可能|如果|假设|主张|表示|称|据|不|否认|计划|预计|仅|要求|请求|判令|"
    r"双方|关于|证明|陈述|证人|原告|被告"
)
_IMAGE_EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff")
PAYMENT_SOURCE_KINDS = frozenset({"银行回单", "银行流水", "货款分配流水", "未分类"})


@dataclass(frozen=True)
class PaymentRecord:
    identity: tuple
    amount: Decimal
    amount_span: tuple[int, int]
    span: tuple[int, int]


def payment_record(text, *, ocr=False, offset=0):
    raw = text.strip()
    offset += len(text) - len(text.lstrip())
    normalized = normalize("NFKC", raw)
    if len(raw) != len(normalized):
        return None
    match = _RECORD.fullmatch(normalized)
    if not match or _AMBIGUOUS.search(match["party"]) or not any(c.isdigit() for c in match["number"]):
        return None
    number = match["amount"]
    if ocr:
        # 只在同一币种和单位之间合并单个 OCR 空格，跨行、连续空白和多列记录保留待核。
        number = re.sub(r"(?<=[0-9])[ \t](?=[0-9])", "", number)
    if not _AMOUNT.fullmatch(number):
        return None
    amount = Decimal(number.replace(",", ""))
    if amount <= 0:
        return None
    try:
        day = date(int(match["year"]), int(match["month"]), int(match["day"]))
    except ValueError:
        return None
    identity = (match["party"], day, match["action"], match["kind"], match["number"], match["purpose"])
    return PaymentRecord(identity, amount, tuple(offset + n for n in match.span("amount")),
                         (offset, offset + len(raw)))


def payment_records(text, *, path):
    """按原始行隔离相邻记录，避免跨表格行或跨句拼接身份和金额。"""
    ocr = path.lower().endswith(_IMAGE_EXTENSIONS)
    for line in re.finditer(r"[^\r\n]+", text):
        record = payment_record(line.group(), ocr=ocr, offset=line.start())
        if record is not None:
            yield record
