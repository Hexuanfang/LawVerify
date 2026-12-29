"""跨片段复算的专业目标和必要事实槽位。"""
from evidence_harness.core.contracts import require
from evidence_harness.runtime.skill_runtime import invoke_skill


CALCULATIONS = {
    "sale_balance": ("S4", "sale", ("number", "buyer", "cutoff")),
    "loan_balance": ("S4", "loan", ("number", "borrower", "cutoff")),
    "loan_interest": ("S4", "loan", ("number", "borrower", "cutoff")),
}
TARGETS = {
    "sale_balance": "货款余额",
    "loan_balance": "借款本金余额",
    "loan_interest": "利息合计",
}


def calculate(context, kind, procedure, anchor, evidence, inputs):
    quote = anchor["quote"]
    require(quote.lstrip().startswith(TARGETS[kind]), "CALCULATION_TARGET_TYPE_MISMATCH")
    invoke_skill("F9", "quote", context.authority.text, {"spans": [anchor]})
    _, action, _ = CALCULATIONS[kind]
    args = (context, quote, evidence)
    return invoke_skill("S4", action, *args, fragment_start=anchor["start"], bound_fields=inputs, detailed=True)
