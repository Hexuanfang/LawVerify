import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from unicodedata import normalize

from .evidence_rules import containing_sentence


RECEIPT_HEADERS = {"银行回单", "银行电子回单", "电子银行回单", "合成银行回单"}
PAYMENT_SENTENCE = re.compile(
    r"(?P<year>[0-9]{4})年(?P<month>[0-9]{1,2})月(?P<day>[0-9]{1,2})日,"
    r"(?P<payer>[\u4e00-\u9fff]{1,30}公司)向(?P<payee>[\u4e00-\u9fff]{1,30}公司)支付"
    r"(?P<device>[A-Z][A-Z0-9]*-[0-9]+)设备(?P<purpose>定金|货款|预付款)"
    r"(?P<amount>[0-9]+(?:\.[0-9]{1,2})?)元"
)


@dataclass(frozen=True)
class Payment:
    day: date
    payer: str
    payee: str
    device: str
    purpose: str
    amount: Decimal

    def distinct_from(self, other):
        return self.device != other.device and self.day != other.day and self.amount != other.amount


def sentence_text(text):
    return normalize("NFKC", text).strip().removesuffix("。").removesuffix(".").strip()


def payment_in(text):
    match = PAYMENT_SENTENCE.fullmatch(text)
    if match is None:
        return None
    try:
        day = date(int(match["year"]), int(match["month"]), int(match["day"]))
    except ValueError:
        return None
    return Payment(day, match["payer"], match["payee"], match["device"], match["purpose"], Decimal(match["amount"]))


def payment_receipt(evidence, authority):
    material = authority.materials.get(evidence.document.document_id)
    if material is None or material.document != evidence.document or material.kind != "银行回单":
        return None
    text = sentence_text(evidence.text)
    header, separator, body = text.partition(":")
    if separator:
        if header not in RECEIPT_HEADERS:
            return None
        text = body.strip()
    return payment_in(text)


def affected_claims(fragment, claims, added, authority):
    payments = {}
    for claim in claims:
        quote = sentence_text(claim["quote"])
        if quote == sentence_text(containing_sentence(fragment, claim["start"], claim["end"])):
            payments[claim["claim_id"]] = payment_in(quote)
    receipt_payments = [payment_receipt(evidence, authority) for evidence in added]
    # 每条新增回单都须对应文书中一笔可精确核对的付款。
    if any(payment is None or payment not in payments.values() for payment in receipt_payments):
        return claims
    added_docs = {evidence.document.document_id for evidence in added}
    affected = []
    for claim in claims:
        payment = payments.get(claim["claim_id"])
        if (payment is None
                or any(ref["document_id"] in added_docs for ref in claim["references"])
                or any(not payment.distinct_from(added_payment) for added_payment in receipt_payments)):
            affected.append(claim)
    return affected
