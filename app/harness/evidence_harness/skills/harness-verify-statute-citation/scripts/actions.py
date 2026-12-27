"""Harness S5 的执行入口，复用已登记的核验函数。"""

from .statute import statute_review
from .applicability import apply_rule
from .planning import plan_statute, statute_references


ACTIONS = {
    "references": statute_references,
    "plan": plan_statute,
    "citation": statute_review,
    "applicability": apply_rule,
}
