"""Harness S4 的执行入口，复用已登记的核验函数。"""

from .loan_interest import loan_interest_check
from .sale_balance import sale_balance_check
from .loss_share import loss_share_checks
from .case_inputs import calculate


ACTIONS = {
    "calculate": calculate,
    "loan": loan_interest_check,
    "sale": sale_balance_check,
    "loss_share": loss_share_checks,
}
