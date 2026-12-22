"""同一托管文书运行中精确复用已核法源结果，不执行额外联网。"""

from collections import OrderedDict
from copy import deepcopy
import json
from threading import Lock
from time import monotonic

from evidence_harness.legal.source_queries import RESULT_TTL
from evidence_harness.legal.legal_references import reusable_pinned_statute, unpinned_article_key
from evidence_harness.runtime.skill_runtime import skill_handler


# 元典正式网关取得成功回包并验证节省前，专项测试显式开启候选。
_ENABLE_CROSS_BATCH_PINNED_REUSE = False


class CaseLegalResults:
    def __init__(self, clock=monotonic):
        self.clock = clock
        self.results = OrderedDict()
        self.source_results = OrderedDict()
        self.lock = Lock()

    @staticmethod
    def key(value):
        return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))

    def remember(self, value, result):
        if (result.get("source_status") != "LOCATED" or
                result.get("citation", {}).get("status") not in {"VERIFIED_QUOTE", "VERIFIED_PARAPHRASE"}):
            return
        key = self.key(value)
        with self.lock:
            previous = self.results.get(key)
            if previous and previous[0] >= self.clock() and previous[1] != result:
                self.results[key] = (previous[0], None)
            else:
                self.results[key] = (self.clock() + RESULT_TTL, deepcopy(result))
            self.results.move_to_end(key)
            if len(self.results) > 128:
                self.results.popitem(last=False)

    def read(self, value):
        with self.lock:
            entry = self.results.get(self.key(value))
            return deepcopy(entry[1]) if entry and entry[0] >= self.clock() else None

    def read_statute_source(self, key):
        with self.lock:
            value = self.source_results.get(key)
            if value is None and _ENABLE_CROSS_BATCH_PINNED_REUSE:
                args, credentials = key
                unpinned = unpinned_article_key(args)
                prior = self.source_results.get((unpinned, credentials)) if unpinned is not None else None
                if reusable_pinned_statute(prior, args[2]):
                    value = prior
            return deepcopy(value) if value is not None else None

    def remember_statute_source(self, key, value):
        attempts, records = value
        if (len(records) != 1 or not any(row.get("status") == "LOCATED" for row in attempts)
                or not records[0].get("authority_verified") or not records[0].get("version")
                or not records[0].get("source_id") or not records[0].get("text")):
            return
        with self.lock:
            # 每个 CaseLegalResults 只属于一次托管文书核验。保留完整权威回包及原时效状态。
            if key not in self.source_results:
                self.source_results[key] = deepcopy(value)
            self.source_results.move_to_end(key)
            if len(self.source_results) > 128:
                self.source_results.popitem(last=False)


def reused_citation(context, results, value):
    # 已批准本地法源配置可由原 S5 校验；在线法源只允许同轮精确回包复用。
    cached = results.read(value) if results is not None and context.egress.statutes else None
    if cached is not None:
        return cached
    if context.profile_section("statutes") is not None:
        return skill_handler("harness-verify-statute-citation", "citation")(context, value)
    return {"source_status": "CASE_LEGAL_SOURCE_REQUIRED"}
