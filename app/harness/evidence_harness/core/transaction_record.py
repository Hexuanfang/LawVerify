"""由明确编号、主体、日期及事项确定的单条交易记录投影。"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import re
from unicodedata import normalize


_RECORD = re.compile(
    r"(?P<actor>[\u4e00-\u9fff]{1,24}?(?:公司|企业|机构|医院|学校)|[甲乙丙丁]方|[\u4e00-\u9fff]某(?:某)?)"
    r"(?:于|在)(?P<year>[0-9]{4})年[ ]*(?P<month>[0-9]{1,2})月[ ]*(?P<day>[0-9]{1,2})日[ ]*"
    r"(?:已(?:经)?(?:实际)?|实际)?(?P<operation>支付|收到|收取|退还|返还|转账支付|给付)"
    r"(?P<label>交易编号|交易流水号|银行流水号|流水号|回单编号|回单号|编号)[ ]*(?:为|[:：])?[ ]*"
    r"(?P<identifier>[A-Za-z0-9][A-Za-z0-9._/-]{1,30})(?:的|项下)?"
    r"(?P<item>货款|服务费|运输费|工程款|预付款|定金|价款|租金|借款|退款|押金|款项)"
    r"[ ]*人民币[ ]*(?P<amount>[0-9]+(?:[ ]+[0-9]+)*(?:\.[0-9]{1,2})?)[ ]*元"
)
_UNCERTAIN_ACTOR = re.compile(r"主张|据称|声称|自称|称|认为|如果|假设|约定|预计|可能|拟|尚未|从未")


@dataclass(frozen=True)
class TransactionRecord:
    actor: str
    day: date
    operation: str
    label: str
    identifier: str
    item: str
    amount: Decimal

    @property
    def identity(self):
        return self.actor, self.day, self.operation, self.label, self.identifier, self.item


def project_transaction_record(text):
    """只接受完整、单笔、无条件的直接陈述，原件及原始引文继续由调用者保留。"""
    value = normalize("NFKC", text).strip().removesuffix("。").removesuffix(".").strip()
    match = _RECORD.fullmatch(value)
    if match is None or _UNCERTAIN_ACTOR.search(match["actor"]) or not any(c.isdigit() for c in match["identifier"]):
        return None
    try:
        day = date(int(match["year"]), int(match["month"]), int(match["day"]))
    except ValueError:
        return None
    amount = Decimal(match["amount"].replace(" ", ""))
    if amount <= 0:
        return None
    return TransactionRecord(match["actor"], day, match["operation"], match["label"],
                             match["identifier"].upper(), match["item"], amount)


def transaction_record_spans(text):
    """枚举独立句、行的原文范围；不跨文本边界拼接交易。"""
    for match in re.finditer(r"[^。！？；;\r\n]+[。]?", text):
        record = project_transaction_record(match.group())
        if record is not None:
            yield match.start(), match.end(), record
