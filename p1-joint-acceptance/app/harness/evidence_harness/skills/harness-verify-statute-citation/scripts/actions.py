"""Harness S5 的执行入口，复用已登记的核验函数。"""

from .statute import statute_review
from .applicability import apply_rule


ACTIONS = {
    "citation": statute_review,
    "applicability": apply_rule,
}
