# SPDX-License-Identifier: MIT
"""固定 PP-OCRv6 模型的 CPU 路径 保留原始图用于其他形状。"""

import logging
from threading import Lock, local
from weakref import ref

import numpy as np
from rapidocr.ch_ppocr_det.main import TextDetector

from .assets import checked, supported
from .reuse import _ExactDetector

_log = logging.getLogger(__name__)


class _Document(local):
    """只在当前线程处理同一转换结果时保留检测框。"""

    owner = None
    cache = None
    params = None

    def begin(self, result):
        if self.owner is None or self.owner() is not result:
            self.owner = ref(result)
            self.cache = None


class _DocumentDetector(TextDetector):
    def __init__(self, cfg, document: _Document):
        super().__init__(cfg)
        self.document = document

    def __call__(self, img):
        state = self.document
        if state.owner is None or state.owner() is None:
            return super().__call__(img)
        params = (self.postprocess_op.box_thresh, self.postprocess_op.unclip_ratio)
        if state.cache is None or state.params != params:
            state.cache = _ExactDetector(super().__call__)
            state.params = params
        return state.cache(img)


def _fits(x: np.ndarray, recognition: bool) -> bool:
    if x.ndim != 4:
        return False
    if recognition:
        n, c, h, w = x.shape
        return (
            x.dtype == np.float32
            and 1 <= n <= 6
            and c == 3
            and h == 48
            and 1 <= w <= 8192
        )
    n, h, w, c = x.shape
    return (
        x.dtype == np.uint8
        and n == 1
        and c == 3
        and 0 < h <= 32768
        and 0 < w <= 32768
        and h % 32 == w % 32 == 0
        and h * w <= 8388608
        and x.flags.c_contiguous
    )


def _session(options, providers, fallback, *, recognition: bool):
    """仅在上层已经校验原始模型后尝试加载。"""
    import onnxruntime as ort
    from onnxruntime.capi import onnxruntime_pybind11_state as ort_errors

    if not supported(options.intra_op_num_threads) or ort.__version__ != "1.31.0":
        return None

    class _Native(ort.InferenceSession):
        _held = 0
        _stock = None
        _lock = Lock()

        def run(self, output_names, input_feed, run_options=None):
            x = input_feed["x"]
            if not _fits(x, recognition):
                with self._lock:
                    if self._stock is None:
                        self._stock = fallback()
                return self._stock.run(None, input_feed, run_options)
            if run_options is None:
                keep = (
                    x.shape[3] <= 1024
                    if recognition
                    else x.shape[1] * x.shape[2] <= 4500000
                )
                with self._lock:
                    if keep and self._held < 31:
                        self._held += 1
                    else:
                        self._held = 0
                        run_options = ort.RunOptions()
                        run_options.add_run_config_entry(
                            "memory.enable_memory_arena_shrinkage", "cpu:0"
                        )
            return super().run(output_names, input_feed, run_options)

    try:
        names = ("rec.dll",) if recognition else ("packed.dll", "front.dll")
        graph = checked("recognize.onnx" if recognition else "detect.onnx")
        for name in names:
            options.register_custom_ops_library(str(checked(name)))
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
        options.enable_mem_pattern = False
        options.enable_cpu_mem_arena = True
        return _Native(graph.read_bytes(), options, providers=providers)
    except (
        ValueError,
        OSError,
        RuntimeError,
        ort_errors.Fail,
        ort_errors.InvalidArgument,
        ort_errors.RuntimeException,
        ort_errors.NotImplemented,
    ) as exc:
        _log.warning("CPU 原生会话不可用 沿用标准图 %s", exc)
        return None
