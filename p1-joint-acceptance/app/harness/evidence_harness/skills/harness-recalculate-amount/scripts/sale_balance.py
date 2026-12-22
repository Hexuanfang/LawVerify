import re
from decimal import Decimal, localcontext

from evidence_harness.core.calculation_inputs import anchored_reference, checked_line, evidence_reference, field_value
from evidence_harness.legal.citations import parse_date
from evidence_harness.core.contracts import HarnessError, get_text, require
from .loan_interest import checked_amount
from evidence_harness.core.service_contracts import fields


BALANCE = re.compile(r"[ \t]*货款余额[ \t]*[：:][ \t]*(?:(?P<amount>[0-9]{1,16}(?:\.[0-9]{1,2})?)[ \t]*元|待复算|待核验)[ \t]*。?[ \t]*")
LEDGER = re.compile(r"(?m)^[ \t]*分配明细[ \t]*[：:][ \t]*\r?$")
RULE_GAP = "请加载适用于当前快照的已评审货款余额规则。"
LEDGER_GAP = "请提供当前买卖合同与买方对应的完整货款分配流水。"


def paid_until(item, first, last):
    start = parse_date(field_value(item.text, "覆盖起日"), LEDGER_GAP)
    stop = parse_date(field_value(item.text, "覆盖截止日"), LEDGER_GAP)
    require(start <= first <= last <= stop, LEDGER_GAP)
    markers = list(LEDGER.finditer(item.text))
    require(len(markers) == 1, LEDGER_GAP)
    header = markers[0]
    lines = [row for row in item.text[header.end():].splitlines() if row.strip()]
    require(bool(lines), LEDGER_GAP)
    seen, payments = set(), []
    if [row.strip() for row in lines] != ["无已分配交易"]:
        for line in lines:
            columns = [column.strip() for column in line.split("|")]
            require(len(columns) == 4, LEDGER_GAP)
            key, purpose, date_text, raw_amount = columns
            require(key and key not in seen and purpose == "支付货款",
                    "请核对重复、冲正或未分配交易并提供已评审的货款分配明细。")
            seen.add(key)
            day = parse_date(date_text, LEDGER_GAP)
            amount = checked_amount(raw_amount, LEDGER_GAP, currency_amount=True)
            require(start <= day <= stop and amount > 0, LEDGER_GAP)
            if first <= day <= last:
                payments.append(amount)
            else:
                require(day > last, "货款分配流水存在账期起日前交易，请核对期初余额。")
    anchor = {"start": header.start(), "end": len(item.text), "quote": item.text[header.start():]}
    return sum(payments, Decimal("0")), anchor


def sale_balance_check(context, fragment, evidence, *, fragment_start=None, bound_fields=None, detailed=False):
    match = BALANCE.fullmatch(fragment)
    if match is None:
        return None
    claim = {"claim_id": "c1", "start": 0, "end": len(fragment), "quote": fragment, "statement": "货款余额复算",
             "search_status": "NOT_RUN", "assessment_complete": True}
    scope = context.authority
    try:
        rule = fields(context.profile_section("sale_balance"), RULE_GAP,
                      ("approved", "rule_id", "version", "snapshot_rule_version", "method", "currency"))
        require(rule["approved"] is True and rule["snapshot_rule_version"] == scope.snapshot.rule_version
                and rule["method"] == "due_less_allocated_payments" and rule["currency"] == "CNY", RULE_GAP)
        for key in ("rule_id", "version"):
            get_text(rule[key], RULE_GAP, 160)
        require(checked_line(scope.text, fragment, fragment_start), "货款余额原文无法唯一回查。")
        number, buyer = ((bound_fields["number"], bound_fields["buyer"]) if bound_fields is not None else
                         tuple(field_value(scope.text, label) for label in ("买卖合同编号", "买方")))
        require(bool(number and buyer), "请补充买卖合同编号和买方。")
        last = parse_date(bound_fields["cutoff"] if bound_fields is not None else field_value(scope.text, "核算截止日"), "请补充核算截止日。")
        sources = {"买卖合同": [], "货款分配流水": []}
        for item in evidence:
            member = scope.materials.get(item.document.document_id)
            if (member is not None and member.document == item.document and member.kind in sources
                    and field_value(item.text, "买卖合同编号") == number and field_value(item.text, "买方") == buyer):
                sources[member.kind].append(item)
        require(len(sources["买卖合同"]) == 1, "请补充同一合同和买方的唯一授权买卖合同。")
        require(len(sources["货款分配流水"]) == 1, LEDGER_GAP)
        contract, = sources["买卖合同"]
        ledger, = sources["货款分配流水"]
        require(field_value(contract.text, "币种") == field_value(ledger.text, "币种") == rule["currency"],
                "请核实到期货款和付款分配的币种。")
        first = parse_date(field_value(contract.text, "账期起日"), "请补充已评审账期起日。")
        require(field_value(contract.text, "到期货款核定截止日") == last.isoformat(),
                "请确认与核算截止日一致的已到期货款金额。")
        due = checked_amount(field_value(contract.text, "已到期货款"), "请补充已到期货款。", currency_amount=True)
        with localcontext() as decimal_context:
            decimal_context.prec = 48
            paid, ledger_anchor = paid_until(ledger, first, last)
            require(paid <= due, "已分配付款超过到期货款，请复核结算及其他应收。")
            balance = due - paid
            asserted = Decimal(match["amount"]) if match["amount"] else None
            difference = balance - asserted if asserted is not None else None
    except HarnessError as error:
        return claim | {"verdict": "INDETERMINATE", "reason": error.code, "missing": [error.code], "references": []}
    supported = difference in {None, Decimal(0)}
    relation = "SUPPORT" if supported else "OPPOSE"
    detail = f"截至 {last}，到期货款 {due:.2f} 元减已分配付款 {paid:.2f} 元，余额 {balance:.2f} 元。"
    if difference is not None:
        detail += f"文书金额 {asserted:.2f} 元，差额（复算减文书）{difference:.2f} 元。"
    detail += f"规则 {rule['rule_id']}（{rule['version']}）。"
    result = claim | {"verdict": "SUPPORTED" if supported else "CONTRADICTED", "reason": detail, "missing": [],
                    "references": [evidence_reference(contract, "已到期货款", relation, "核对截止日的已到期货款。"),
                                   anchored_reference(ledger, ledger_anchor, relation, "核对同合同逐笔付款分配。")]}
    if detailed:
        result["calculation"] = {"rule_id": rule["rule_id"], "rule_version": rule["version"], "currency": rule["currency"],
                                 "inputs": {"number": number, "buyer": buyer, "first": first.isoformat(), "cutoff": last.isoformat(),
                                            "due": format(due, ".2f"), "paid": format(paid, ".2f")},
                                 "calculated": format(balance, ".2f"), "asserted": format(asserted, ".2f") if asserted is not None else None,
                                 "difference": format(difference, ".2f") if difference is not None else None}
    return result
