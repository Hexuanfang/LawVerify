# SPDX-License-Identifier: MIT
"""单文档内复用。一个实例只能绑定一个配置固定的 CPU 检测器。"""

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from rapidocr.ch_ppocr_det.utils import TextDetOutput


@dataclass(frozen=True)
class _Snapshot:
    cost: int
    boxes: np.ndarray | None
    scores: list[float] | None

    def restore(self, image: np.ndarray) -> TextDetOutput:
        if self.boxes is None:
            return TextDetOutput()
        return TextDetOutput(
            image,
            self.boxes.copy(),
            None if self.scores is None else self.scores.copy(),
        )


class _ExactDetector:
    def __init__(
        self,
        detect: Callable[[np.ndarray], TextDetOutput],
        budget: int = 32 << 20,
    ) -> None:
        self._detect = detect
        self._budget = budget
        self._store: OrderedDict[tuple[tuple[int, ...], bytes], _Snapshot] = (
            OrderedDict()
        )
        self._used = 0

    def __call__(self, image: np.ndarray) -> TextDetOutput:
        # 只给小图分配键。字典在散列冲突时仍比较形状和全部像素字节。
        if (
            image.dtype != np.uint8
            or image.ndim != 3
            or image.shape[2] != 3
            or not 0 < image.nbytes <= min(self._budget, 4 << 20)
        ):
            return self._detect(image)
        key = image.shape, image.tobytes()
        saved = self._store.get(key)
        if saved is not None:
            self._store.move_to_end(key)
            return saved.restore(image)

        result = self._detect(image)
        boxes, scores = result.boxes, result.scores
        if boxes is None and (result.img is not None or scores is not None):
            return result
        cost = image.nbytes + 1024
        if boxes is not None:
            cost += boxes.nbytes
        if scores is not None:
            cost += 64 * len(scores)
        if cost > self._budget:
            return result
        while self._used + cost > self._budget or len(self._store) >= 512:
            self._used -= self._store.popitem(last=False)[1].cost
        self._store[key] = _Snapshot(
            cost,
            None if boxes is None else boxes.copy(),
            None if scores is None else scores.copy(),
        )
        self._used += cost
        return result
