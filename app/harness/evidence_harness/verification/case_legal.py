"""专业法条核验衔接 F8 本轮法源缓存。"""
from importlib import import_module

from evidence_harness.runtime.skill_runtime import invoke_skill

_results = import_module("evidence_harness.skills.harness-legal-resolution.scripts.case_legal")
_ENABLE_CROSS_BATCH_PINNED_REUSE = False


class CaseLegalResults(_results.CaseLegalResults):
    def __init__(self, *args, **options):
        super().__init__(*args, allow_pinned=_ENABLE_CROSS_BATCH_PINNED_REUSE, **options)


def reused_citation(context, results, value):
    # 已批准本地法源配置可由原 S5 校验；在线法源只允许同轮精确回包复用。
    cached = results.read(value) if results is not None and context.egress.statutes else None
    if cached is not None:
        return cached
    if context.profile_section("statutes") is not None:
        return invoke_skill("S5", "citation", context, value)
    return {"source_status": "CASE_LEGAL_SOURCE_REQUIRED"}
