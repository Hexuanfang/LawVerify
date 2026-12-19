# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

"""Bounded, model-local reuse of CPU predictions for identical inputs."""

from collections import OrderedDict
from collections.abc import Hashable
from copy import deepcopy
from hashlib import sha256
from threading import Lock
from typing import Generic, TypeVar

import numpy as np

_T = TypeVar("_T")


def _torch_cpu_context() -> tuple[int, str] | None:
    """Bypass reuse when the caller changes arithmetic via autocast."""
    import torch

    try:
        if torch.is_autocast_enabled("cpu"):
            return None
    except TypeError:
        # Older torch releases only accept the no-argument CUDA check.
        return None
    return torch.get_num_threads(), torch.get_float32_matmul_precision()


def _pixel_key(pixels: np.ndarray) -> tuple[tuple[int, ...], str, bytes]:
    """Hash the actual model input without retaining its backing buffer."""
    return pixels.shape, pixels.dtype.str, sha256(np.ascontiguousarray(pixels)).digest()


class _PredictionCache(Generic[_T]):
    """LRU bounded by entries and estimated output size, never by input dimensions."""

    def __init__(self, *, max_entries: int = 128, budget: int = 8 * 1024 * 1024):
        self._entries: OrderedDict[Hashable, tuple[_T, int]] = OrderedDict()
        self._lock = Lock()
        self._max_entries = max_entries
        self._budget = budget
        self._size = 0

    def get(self, key: Hashable) -> _T | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries.move_to_end(key)
        return deepcopy(entry[0])

    def put(self, key: Hashable, prediction: _T, *, size: int) -> None:
        if size > self._budget:
            return
        # Downstream stages can mutate boxes, cell text and other prediction data.
        snapshot = deepcopy(prediction)
        with self._lock:
            if key in self._entries:
                return
            self._entries[key] = (snapshot, size)
            self._size += size
            while len(self._entries) > self._max_entries or self._size > self._budget:
                _, (_, evicted_size) = self._entries.popitem(last=False)
                self._size -= evicted_size
