"""Harness S8 的执行入口，复用已登记的核验函数。"""

from .direction_cases import search_issue_cases


ACTIONS = {
    "comparison": search_issue_cases,
}
