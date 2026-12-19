from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP, localcontext
import re

from evidence_harness.core.calculation_inputs import DECIMAL_TEXT, anchored_reference, checked_line, evidence_reference, field_value
from evidence_harness.legal.citations import parse_date
from evidence_harness.core.contracts import HarnessError, get_text, require
from evidence_harness.core.service_contracts import fields


INTEREST = re.compile(r"[ \t]*利息合计[ \t]*[：:][ \t]*(?:(?P<amount>[0-9]{1,16}(?:\.[0-9]{1,2})?)[ \t]*元|待复算|待核验)[ \t]*。?[ \t]*")
BALANCE = re.compile(r"[ \t]*借款本金余额[ \t]*[：:][ \t]*(?:(?P<amount>[0-9]{1,16}(?:\.[0-9]{1,2})?)[ \t]*元|待复算|待核验)[ \t]*。?[ \t]*")
LEDGER_HEADER = re.compile(r"(?m)^[ \t]*流水明细[ \t]*[：:][ \t]*\r?$")
SOURCE_TYPES = {"借款合同", "放款及还款流水"}
RULE_REQUIRED = "请加载适用于当前借款快照的已评审利息计算规则。"
LEDGER_REQUIRED = "缺少与该借款编号、借款人一致的放款及还款流水。"
ROUNDING = {"HALF_EVEN": ROUND_HALF_EVEN, "HALF_UP": ROUND_HALF_UP}



def simple_interest(segments, annual_rate, day_basis, minor_units, rounding):
    with localcontext() as decimal_context:
        decimal_context.prec = 48
        principal_days = sum(principal * days for principal, days in segments)
        quantum = Decimal(1).scaleb(-minor_units)
        return (principal_days * annual_rate / day_basis).quantize(quantum, rounding=ROUNDING[rounding])


def checked_amount(value, gap, *, currency_amount=False):
    require(DECIMAL_TEXT.fullmatch(value) is not None, gap)
    amount = Decimal(value)
    require(not currency_amount or amount == amount.quantize(Decimal("0.01")), gap)
    return amount


def interest_rule(context):
    rule = fields(context.profile_section("loan_interest"), RULE_REQUIRED,
                  ("approved", "rule_id", "version", "snapshot_rule_version", "method", "day_basis", "currency",
                   "minor_units", "rounding", "repayment_basis"))
    require(rule["approved"] is True and rule["snapshot_rule_version"] == context.authority.snapshot.rule_version
            and rule["method"] == "simple_interest_actual_days" and rule["currency"] == "CNY"
            and type(rule["day_basis"]) is int and rule["day_basis"] in (360, 365, 366)
            and type(rule["minor_units"]) is int and rule["minor_units"] == 2
            and isinstance(rule["rounding"], str) and rule["rounding"] in ROUNDING
            and rule["repayment_basis"] == "principal_on_transaction_date", RULE_REQUIRED)
    for key in ("rule_id", "version"):
        get_text(rule[key], RULE_REQUIRED, 160)
    return rule


def read_ledger(ledger, ends_on, principal):
    text = ledger.text
    coverage_gap = "请补充覆盖实际放款日至计息截止日的完整流水。"
    first = parse_date(field_value(text, "覆盖起日"), coverage_gap)
    last = parse_date(field_value(text, "覆盖截止日"), coverage_gap)
    headers = list(LEDGER_HEADER.finditer(text))
    require(len(headers) == 1, "缺少可回查的放款及逐笔本金还款明细。")
    header = headers[0]
    draws, repayments, seen = [], [], set()
    for line in text[header.end():].splitlines():
        if not line.strip():
            continue
        columns = [column.strip() for column in line.split("|")]
        require(len(columns) == 4 and columns[0] and columns[0] not in seen,
                "请核对流水交易编号和明细，去除重复或无法识别的交易。")
        key, usage, day_text, amount_text = columns
        seen.add(key)
        require(usage in {"放款", "归还本金"}, "请确认还款中实际冲减本金的金额及对应交易日。")
        day = parse_date(day_text, "请补充有效的放款或归还本金日期。")
        amount = checked_amount(amount_text, "请补充有效的人民币放款或归还本金金额。", currency_amount=True)
        require(amount > 0 and first <= day <= last, "流水交易日期或金额与已提供的覆盖范围不一致。")
        (draws if usage == "放款" else repayments).append((day, amount))

    require(len(draws) == 1, "请补充并确认该合同的单笔实际放款记录。")
    starts_on, drawn = draws[0]
    require(drawn == principal, "合同本金与实际放款金额不一致，请核实计算本金。")
    require(first <= starts_on <= ends_on <= last, coverage_gap)
    require(all(day >= starts_on for day, _ in repayments), "请核实早于实际放款日的本金变动。")
    anchor = {"start": header.start(), "end": len(text), "quote": text[header.start():]}
    return starts_on, sorted(repayments), anchor


def principal_segments(starts_on, ends_on, principal, repayments):
    cursor, balance, segments = starts_on, principal, []
    for when, paid in repayments:
        if when >= ends_on:
            break
        require(paid <= balance, "流水冲减本金超过该笔借款的剩余本金，请核实还款分配。")
        if when > cursor:
            segments.append((cursor, when, balance))
        cursor, balance = when, balance - paid
    segments.append((cursor, ends_on, balance))
    return segments


def loan_interest_check(context, fragment, evidence, *, fragment_start=None, bound_fields=None, detailed=False):
    balance = BALANCE.fullmatch(fragment)
    match = balance or INTEREST.fullmatch(fragment)
    if match is None:
        return None
    claim = {"claim_id": "c1", "start": 0, "end": len(fragment), "quote": fragment,
             "statement": "借款本金余额复算" if balance else "借款利息复算",
             "search_status": "NOT_RUN", "assessment_complete": True}

    def gap(reason):
        return {**claim, "verdict": "INDETERMINATE", "reason": reason, "missing": [reason], "references": []}

    scope = context.authority
    if not checked_line(scope.text, fragment, fragment_start):
        description = "本金余额" if balance else "利息合计"
        return gap(f"请提供能在当前借款文书版本唯一回查的{description}原文。")
    number = bound_fields["number"] if bound_fields is not None else field_value(scope.text, "借款编号")
    borrower = bound_fields["borrower"] if bound_fields is not None else field_value(scope.text, "借款人")
    if not number or not borrower:
        return gap("请确认文书中的借款编号和借款人。")

    sources = {kind: [] for kind in SOURCE_TYPES}
    for item in evidence:
        material = scope.materials.get(item.document.document_id)
        if (material and material.document == item.document and material.kind in sources
                and field_value(item.text, "借款编号") == number and field_value(item.text, "借款人") == borrower):
            sources[material.kind].append(item)

    try:
        rule = interest_rule(context)
        date_key = "余额截止日" if balance else "计息截止日"
        ends_on = parse_date(bound_fields["cutoff"] if bound_fields is not None else field_value(scope.text, date_key), f"请补充文书明确的{date_key}。")
        require(len(sources["借款合同"]) == 1, "请补充或确认同一借款编号、借款人对应的借款合同原文。")
        contract = sources["借款合同"][0]
        principal = checked_amount(field_value(contract.text, "合同本金"), "请补充可核的人民币合同本金。", currency_amount=True)
        if not balance:
            raw_rate = field_value(contract.text, "年利率")
            require(raw_rate.endswith("%"), "请补充合同约定的固定年利率及百分比单位。")
            annual_rate = checked_amount(raw_rate[:-1].strip(), "请补充合同约定的固定年利率。") / 100
        require(sources["放款及还款流水"], LEDGER_REQUIRED)
        require(len(sources["放款及还款流水"]) == 1, "请确认用于计算的完整放款及还款流水版本。")
        ledger = sources["放款及还款流水"][0]
        require(field_value(contract.text, "币种") == field_value(ledger.text, "币种") == rule["currency"],
                "请补充合同与流水的人民币币种，或核实两份材料的币种差异。")
        starts_on, repayments, ledger_anchor = read_ledger(ledger, ends_on, principal)
        segments = principal_segments(starts_on, ends_on, principal, repayments)
    except HarnessError as error:
        return gap(error.code)

    if balance:
        with localcontext() as decimal_context:
            decimal_context.prec = 48
            paid = sum((value for day, value in repayments if day <= ends_on), Decimal("0"))
            if paid > principal:
                return gap("流水冲减本金超过该笔借款的剩余本金，请核实还款分配。")
            remaining = principal - paid
            asserted = Decimal(match["amount"]) if match["amount"] is not None else None
            difference = remaining - asserted if asserted is not None else None
        supported = difference in {None, Decimal(0)}
        relation = "SUPPORT" if supported else "OPPOSE"
        reason = f"截至 {ends_on}，实际放款本金 {principal:.2f} 元，累计冲减本金 {paid:.2f} 元，本金余额 {remaining:.2f} 元。"
        if difference is not None:
            reason += f"文书金额 {asserted:.2f} 元，差额（复算减文书）{difference:.2f} 元。"
        reason += f"规则 {rule['rule_id']}（{rule['version']}）。"
        result = claim | {"verdict": "SUPPORTED" if supported else "CONTRADICTED", "reason": reason, "missing": [],
                        "references": [evidence_reference(contract, "合同本金", relation, "核对合同本金。"),
                                       anchored_reference(ledger, ledger_anchor, relation, "核对截至日的实际本金变动。")]}
        if detailed:
            result["calculation"] = {"rule_id": rule["rule_id"], "rule_version": rule["version"], "currency": rule["currency"],
                                     "inputs": {"number": number, "borrower": borrower, "cutoff": ends_on.isoformat(),
                                                "principal": format(principal, ".2f"), "paid": format(paid, ".2f")},
                                     "calculated": format(remaining, ".2f"), "asserted": format(asserted, ".2f") if asserted is not None else None,
                                     "difference": format(difference, ".2f") if difference is not None else None}
        return result

    amount = simple_interest([(balance, (last - first).days) for first, last, balance in segments], annual_rate,
                             rule["day_basis"], rule["minor_units"], rule["rounding"])
    asserted = Decimal(match["amount"]) if match["amount"] is not None else None
    supported = asserted is None or amount == asserted
    relation = "SUPPORT" if supported else "OPPOSE"
    periods = "、".join(f"{first} 至 {last} 前，本金 {balance:.2f} 元计 {(last - first).days} 天"
                       for first, last, balance in segments)
    reason = f"复算利息 {amount:.2f} 元。合同年利率 {raw_rate}，实际天数除以 {rule['day_basis']}。分段为 {periods}。"
    if asserted is not None:
        with localcontext() as decimal_context:
            decimal_context.prec = 48
            difference = amount - asserted
        reason += f"文书金额 {asserted:.2f} 元，差额（复算减文书）{difference:.2f} 元。"
    reason += f"规则 {rule['rule_id']}（{rule['version']}）。"
    result = {**claim, "verdict": "SUPPORTED" if supported else "CONTRADICTED", "reason": reason, "missing": [],
            "references": [evidence_reference(contract, "合同本金", relation, "核对合同约定本金。"),
                           evidence_reference(contract, "年利率", relation, "核对合同约定年利率。"),
                           anchored_reference(ledger, ledger_anchor, relation, "核对实际放款及逐笔本金变动。")]}
    if detailed:
        result["calculation"] = {"rule_id": rule["rule_id"], "rule_version": rule["version"], "currency": rule["currency"],
                                 "inputs": {"number": number, "borrower": borrower, "cutoff": ends_on.isoformat(),
                                            "principal": format(principal, ".2f"), "annual_rate": format(annual_rate, "f"),
                                            "day_basis": rule["day_basis"], "rounding": rule["rounding"]},
                                 "segments": [{"first": first.isoformat(), "last": last.isoformat(), "days": (last - first).days,
                                               "principal": format(value, ".2f")} for first, last, value in segments],
                                 "calculated": format(amount, ".2f"), "asserted": format(asserted, ".2f") if asserted is not None else None,
                                 "difference": format(amount - asserted, ".2f") if asserted is not None else None}
    return result
