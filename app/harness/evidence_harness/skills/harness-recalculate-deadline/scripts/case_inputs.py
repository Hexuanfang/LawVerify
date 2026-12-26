"""跨片段复算的专业目标和必要事实槽位。"""
from evidence_harness.core.contracts import require
from evidence_harness.runtime.skill_runtime import invoke_skill


CALCULATIONS = {
    "appeal_deadline": ("S3", "appeal", ("case_number", "appellant")),
}
TARGETS = {
    "appeal_deadline": "上诉期限",
}


def calculate(context, kind, procedure, anchor, evidence, inputs):
    quote = anchor["quote"]
    require(quote.lstrip().startswith(TARGETS[kind]), "CALCULATION_TARGET_TYPE_MISMATCH")
    invoke_skill("F9", "quote", context.authority.text, {"spans": [anchor]})
    _, action, _ = CALCULATIONS[kind]
    args = (context, procedure, quote, evidence)
    return invoke_skill("S3", action, *args, fragment_start=anchor["start"], bound_fields=inputs, detailed=True)
