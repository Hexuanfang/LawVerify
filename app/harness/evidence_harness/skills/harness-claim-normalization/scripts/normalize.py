"""首轮主张归并，保留遗漏范围及规则版本。"""
import json
from copy import deepcopy

from .decomposition_claims import RULE_VERSION, PROMPT_VERSION
from document_review.decomposition import fingerprint


def normalize_candidates(plan, extracted, progress):
    from .decomposition_normalization import normalize_claims
    from desktop_backend.files import MAX_MESSAGE

    identity, candidates, unresolved, runs, blocks, extract, permitted, mechanical_only = extracted
    if progress is not None:
        progress("decomposition_normalize", 0, 1)
    count = len(candidates)
    while True:
        payload = deepcopy({key: value for key, value in plan.items() if key != "plan_digest"})
        payload.update(input_identity=identity, run_key=fingerprint(identity),
                       extraction={"mode": "MODEL_AND_RULE" if extract else "RULE_ONLY", "rule_version": RULE_VERSION,
                                   "prompt_version": PROMPT_VERSION, "model_batches": runs,
                                   "model_status": "NOT_NEEDED" if mechanical_only else "ATTEMPTED" if extract else "UNAVAILABLE" if permitted else "NOT_AUTHORIZED"})
        gaps = list(unresolved)
        if count < len(candidates):
            payload["extraction"]["output_limit"] = {"reason": "FIRST_PASS_SIDECAR_SIZE_LIMIT", "omitted_candidates": len(candidates) - count}
            for row in candidates[count:]:
                gaps.extend({**{key: value for key, value in a.items() if key != "quote"},
                             "reason": "FIRST_PASS_SIDECAR_SIZE_LIMIT"} for a in row["anchors"])
        normalize_claims(payload, deepcopy(candidates[:count]), gaps, blocks)
        result = {**payload, "plan_digest": fingerprint(payload)}
        if len(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")) + 1 <= MAX_MESSAGE or count == 0:
            if progress is not None:
                progress("decomposition_normalize", 1, 1)
            return result
        # 准备缓存读取有既定大小上限。缩减本轮候选后重建关系及覆盖，留下明确待解析范围。
        count //= 2
