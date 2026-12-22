"""文书准备的重排批次内部检查点，仅保存完整且有效的模型分数。"""

import json
import math
from hashlib import sha256
from pathlib import Path

from desktop_backend.files import directory, encode, publish, read_file


class RerankBatchCache:
    def __init__(self, path):
        self.path = directory(Path(path))

    def key(self, ranker, batch):
        # INT8 推理分数依赖整个有序批次，不能按独立候选对重新组合。
        return sha256(encode({"version": 1, "model": ranker.fingerprint, "threads": ranker.threads,
                              "maxTokens": ranker.max_tokens, "batch": batch})).hexdigest()

    def read(self, key, size):
        try:
            entry = json.loads(read_file(self.path / f"{key}.json", 4096))
            scores = entry["scores"]
            if (entry["key"] == key and isinstance(scores, list) and len(scores) == size
                    and all(type(score) in (int, float) and math.isfinite(score) for score in scores)
                    and entry["digest"] == sha256(encode(scores)).hexdigest()):
                return scores
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            pass
        return None

    def write(self, key, scores):
        path = self.path / f"{key}.json"
        try:
            if path.exists():
                if self.read(key, len(scores)) is not None:
                    return
                path.unlink()
            publish(path, encode({"key": key, "scores": scores, "digest": sha256(encode(scores)).hexdigest()}))
        except (OSError, ValueError):
            # 缓存不可写时仍交付本轮有效的完整评分。
            pass
