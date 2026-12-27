"""Harness S6 的执行入口，复用已登记的核验函数。"""

from .direction_reasoning import analyze_argument
from .conflicts import reconcile, shared_conflicts
from .case_issues import issue_results

ACTIONS = {
    "reconcile": reconcile,
    "issues": issue_results,
    "conflicts": shared_conflicts,
    "reasoning": analyze_argument,
}
