"""Harness S6 的执行入口，复用已登记的核验函数。"""

from .direction_reasoning import analyze_argument


ACTIONS = {
    "reasoning": analyze_argument,
}
