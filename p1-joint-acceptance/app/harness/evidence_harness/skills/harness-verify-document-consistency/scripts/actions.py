"""Harness S2 的执行入口，复用已登记的核验函数。"""

from .first_instance import review_first_instance
from .appeal_comparison import review_appeal
from .arbitration_review import review_arbitration


ACTIONS = {
    "first_instance": review_first_instance,
    "appeal": review_appeal,
    "arbitration": review_arbitration,
}
