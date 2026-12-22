"""Harness S7 的执行入口，复用已登记的核验函数。"""

from .case_citation import case_citation_review, review_case_candidates


ACTIONS = {
    "citation": case_citation_review,
    "candidates": review_case_candidates,
}
