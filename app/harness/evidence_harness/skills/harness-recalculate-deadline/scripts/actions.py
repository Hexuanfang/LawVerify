"""Harness S3 的执行入口，复用已登记的核验函数。"""

from .appeal_deadline import appeal_deadline_check
from .arbitration_deadline import calculate_period, objection_timing
from .case_inputs import calculate


ACTIONS = {
    "calculate": calculate,
    "appeal": appeal_deadline_check,
    "arbitration": calculate_period,
    "objection": objection_timing,
}
