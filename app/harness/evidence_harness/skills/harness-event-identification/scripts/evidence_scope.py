from importlib import import_module

containing_sentence = import_module("...harness-source-projection.scripts.text_fields", __package__).containing_sentence


from . import payment_events as _events
Payment = _events.Payment
payment_in, payment_receipt, sentence_text = _events.payment_in, _events.payment_receipt, _events.sentence_text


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
