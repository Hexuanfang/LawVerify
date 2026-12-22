"""Harness S1 的执行入口，复用已登记的核验函数。"""

from .batch_evidence import verify_batch_evidence
from .facts import _Run
from .reviewed import _ReviewedRun


ACTIONS = {
    "single": _Run.evaluate,
    "batch": verify_batch_evidence,
    "reviewed": _ReviewedRun.execute_validated,
}
