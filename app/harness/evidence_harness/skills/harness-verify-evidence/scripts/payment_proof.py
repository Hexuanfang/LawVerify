"""通过 F6 复核当前交易与金额。"""
from evidence_harness.runtime.skill_runtime import invoke_skill


def local_payment(run, text, sources, *, check_id=None):
    return invoke_skill("F6", "payment", run, text, sources, check_id=check_id)


def verify_amount(run, claim, assessment, sources):
    return invoke_skill("F6", "amount", run, claim, assessment, sources)
