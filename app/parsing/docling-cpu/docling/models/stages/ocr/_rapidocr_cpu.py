# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

"""Local CPU inference for the pinned RapidOCR implementation."""

from collections.abc import Callable, Hashable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any, TypeVar

import cv2
import numpy as np
from rapidocr.ch_ppocr_det.main import TextDetector
from rapidocr.ch_ppocr_det.utils import DetPreProcess
from rapidocr.inference_engine.base import FileInfo, InferSession
from rapidocr.main import RapidOCR, RapidOCRError
from rapidocr.utils.download_file import DownloadFile
from rapidocr.utils.process_img import map_boxes_to_original
from rapidocr.utils.utils import filter_by_indices

from docling._cpu20.assets import _LUT
from docling._cpu20.ocr import _Document, _DocumentDetector, _fits, _session
from docling.utils._inference_cache import _pixel_key, _PredictionCache

if TYPE_CHECKING:
    # ORT wraps its native imports in a try/except and re-raises on failure.
    from onnxruntime import InferenceSession, SessionOptions  # ty: ignore[possibly-missing-import]

_DET_SMALL_SIZE = 9_929_594
_DET_SMALL_SHA256 = "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f"
_REC_SMALL_SIZE = 21_234_383
_REC_SMALL_SHA256 = "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884"
_REC_BATCH_SHAPE = (6, 3, 48, 320)
_MAX_BUFFERED_PIXELS = 3_500_000
_more_regions = ContextVar("rapidocr_more_regions", default=False)
_parallel_region = ContextVar("rapidocr_parallel_region", default=False)
_T = TypeVar("_T")


class _CoveredByPdf(Exception):
    """Stop this one read before classification, without caching an empty result."""


@dataclass
class _PdfRead:
    check: Callable[[np.ndarray, dict[str, Any]], np.ndarray]
    restore: np.ndarray | None = None


_pdf_read: ContextVar[_PdfRead | None] = ContextVar("rapidocr_pdf_read", default=None)


def _retained_crops(
    crops: list[np.ndarray], covered: np.ndarray, batch_size: int
) -> np.ndarray | None:
    """Keep exactly the original batches containing any potentially useful line."""
    if (
        not 0 < batch_size < len(crops)
        or len(crops) != len(covered)
        or not covered.any()
    ):
        return None
    # RapidOCR 3.10 sorts both stages by this ratio. Its only rotation is
    # 180 degrees. Recognition pads each batch to its own maximum width.
    ratios = np.array([img.shape[1] / float(img.shape[0]) for img in crops])
    order = np.argsort(ratios)
    keep = ~np.logical_and.reduceat(
        covered[order], np.arange(0, len(order), batch_size)
    )
    if keep.all() or not keep.any():
        return None
    wanted = order[np.repeat(keep, batch_size)[: len(order)]]
    # argsort is unstable for tied ratios. Invert the compact sort so the
    # classifier and recognizer see identical rows in identical positions.
    feed = np.empty_like(wanted)
    feed[np.argsort(ratios[wanted])] = wanted
    return feed


def _fold_zero_channels(
    expand: np.ndarray, bias: np.ndarray, project: np.ndarray
) -> None:
    """Remove subnormal operands only from provably inert Conv-GELU-Conv paths."""
    # With a zero expansion row the activation is GELU(bias). Its magnitude
    # cannot exceed |bias|. Each product is below 2^-200, far below half
    # the smallest FP32 subnormal (2^-150), even for a fused multiply-add.
    # Keep the dimensions and accumulation order of all other channels.
    limit = 2.0**-100
    inert = (
        ~np.any(expand, axis=1)
        & (np.abs(bias) < limit)
        & (np.max(np.abs(project), axis=0) < limit)
    )
    bias[inert] = 0
    project[:, inert] = 0


def _detector_source(path: Path) -> str | bytes:
    """Specialize only the verified PP-OCRv6 small ONNX graph, in memory."""
    if path.stat().st_size != _DET_SMALL_SIZE:
        return str(path)
    with path.open("rb") as stream:
        model = bytearray(stream.read(_DET_SMALL_SIZE + 1))
    if sha256(model).hexdigest() != _DET_SMALL_SHA256:
        return str(path)

    # In this exact export TensorProto.name immediately precedes raw_data
    # (field 9, then the varint byte count). The digest pins the layout and
    # the single consumer of each GELU. Never scan an unknown graph for tags.
    def weights(layer: int) -> np.ndarray:
        tag = f"conv2d_{layer}.w_0".encode() + b"J\x80\x80H"
        return np.frombuffer(model, "<f4", 384 * 768, model.index(tag) + len(tag))

    for layer, reshape in ((160, 49), (164, 52)):
        tag = f"p2o.pd_op.reshape.{reshape}.0".encode() + b"J\x80\x18"
        bias = np.frombuffer(model, "<f4", 768, model.index(tag) + len(tag))
        _fold_zero_channels(
            weights(layer).reshape(768, 384), bias, weights(layer + 1).reshape(384, 768)
        )
    return bytes(model)


def _local_model_path(section: Any, root: Path) -> Path | None:
    """Accept explicit files or checksum-verified RapidOCR cache entries."""
    if section.model_path:
        return Path(section.model_path)
    info = InferSession.get_model_url(
        FileInfo(
            section.engine_type,
            section.ocr_version,
            section.task_type,
            section.lang_type,
            section.model_type,
        )
    )
    path = root / Path(info["model_dir"]).name
    digest = info.get("SHA256")
    if digest and path.is_file() and DownloadFile.check_file_sha256(path, digest):
        return path
    return None


def _buffered_session(
    source: bytes | str,
    options: "SessionOptions",
    providers: list[tuple[str, dict[str, Any]]],
    *,
    recognition: bool = False,
) -> "InferenceSession":
    """Reuse scratch space within bounded runs of detection or recognition."""
    from onnxruntime import (
        InferenceSession,
        RunOptions,  # ty: ignore[possibly-missing-import]
    )

    caller = Lock()

    def complete(outputs, result: Future, error: str) -> None:
        if error:
            result.set_exception(RuntimeError(error))
        else:
            result.set_result(outputs)

    class _BufferedSession(InferenceSession):
        def run(self, output_names, input_feed, run_options=None):
            batch = next(iter(input_feed.values()), None)
            reuse = isinstance(batch, np.ndarray) and (
                batch.shape == _REC_BATCH_SHAPE
                if recognition
                else _more_regions.get() and batch.size <= 3 * _MAX_BUFFERED_PIXELS
            )
            if run_options is None and not reuse:
                # Keep run state local even when multiple documents share a reader.
                run_options = RunOptions()
                run_options.add_run_config_entry(
                    "memory.enable_memory_arena_shrinkage", "cpu:0"
                )
            if not _parallel_region.get():
                return super().run(output_names, input_feed, run_options)
            # 每个会话只借用一个同步调用线程。重叠请求使用 ORT 自身的工作线程。
            if caller.acquire(blocking=False):
                try:
                    return super().run(output_names, input_feed, run_options)
                finally:
                    caller.release()
            result: Future = Future()
            self.run_async(output_names, input_feed, complete, result, run_options)
            return result.result()

    # Crops have many distinct shapes. Avoid retaining a memory plan per
    # shape or stacking one large plan on top of the arena's allocations.
    options.enable_cpu_mem_arena = True
    options.enable_mem_pattern = False
    return _BufferedSession(source, sess_options=options, providers=providers)


class _DetectorInput:
    """Tabulate the detector's own normalization for every uint8 channel value."""

    def __init__(self, original: DetPreProcess, *, native: bool = False):
        self._original = original
        ramp = np.arange(256, dtype=np.uint8).reshape(256, 1, 1)
        pixels = np.repeat(ramp, 3, axis=2)
        self._lut = original.normalize(pixels).astype(np.float32)
        self._native = native and sha256(self._lut.tobytes()).hexdigest() == _LUT

    def __call__(self, image: np.ndarray) -> np.ndarray | None:
        if image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3:
            return self._original(image)
        resized = self._original.resize(image)
        if resized is None:
            return None
        if self._native and _fits(resized[None], False):
            return resized[None]
        # ONNX Runtime needs a contiguous NCHW tensor. Write the three
        # planes directly, avoiding a full-sized float64 intermediate.
        height, width, _ = resized.shape
        result = np.empty((1, 3, height, width), dtype=np.float32)
        for channel, plane in enumerate(cv2.split(resized)):
            cv2.LUT(plane, self._lut[:, :, channel].copy(), dst=result[0, channel])
        return result


class _CpuRapidOCR(RapidOCR):
    """Keep the reader's lazy loading and per-model execution providers."""

    def __init__(self, *, params: dict[str, Any]):
        super().__init__(params=params)
        self._document = _Document()
        self._native_det = False
        self._native_rec = False
        self._setup_lock = Lock()
        self._coverage_lock = Lock()
        self._region_workers = 1
        self._covered_boxes: _PredictionCache[np.ndarray] = _PredictionCache(
            max_entries=1024
        )
        self._empty_detections: _PredictionCache[bool] = _PredictionCache(
            max_entries=1024, budget=512 * 1024
        )

    @contextmanager
    def _region_buffers(
        self, index: int, count: int, workers: int = 1
    ) -> Iterator[None]:
        # 同页连续小块复用工作区。每八块及页尾请求回收。大图始终单独回收。
        token = _more_regions.set(
            count >= 4 and index <= count - workers and index % 8 != 0
        )
        parallel = _parallel_region.set(workers > 1)
        try:
            yield
        finally:
            _parallel_region.reset(parallel)
            _more_regions.reset(token)

    def _read_uncovered(
        self,
        pixels: np.ndarray,
        key: Hashable,
        covered: Callable[[np.ndarray], np.ndarray],
        read: Callable[[np.ndarray], list[_T] | None],
        cache: _PredictionCache[list[_T]],
    ) -> tuple[list[_T] | None, Hashable]:
        # Identical pixels can have different text layers or page offsets.
        # Recheck geometry on this page before reusing a partial prediction.
        previous = self._covered_boxes.get(key)
        if previous is not None:
            # 同一页的 R 树不支持并发访问。
            with self._coverage_lock:
                mask = covered(previous)
            if mask.all():
                return [], key
            partial_key = (key, mask.tobytes())
            cached = cache.get(partial_key)
            if cached is not None:
                return cached, partial_key

        result_key = key

        def check(boxes: np.ndarray, operations: dict[str, Any]) -> np.ndarray:
            nonlocal result_key
            # RapidOCR modifies the supplied array during inverse mapping.
            mapped = map_boxes_to_original(boxes.copy(), operations, *pixels.shape[:2])
            with self._coverage_lock:
                mask = covered(mapped)
            if mask.any():
                self._covered_boxes.put(key, mapped, size=1024 + mapped.nbytes)
            if mask.all():
                raise _CoveredByPdf
            result_key = (key, mask.tobytes())
            return mask

        state = _PdfRead(check)
        token = _pdf_read.set(state)
        try:
            lines = read(pixels)
            return lines, key if state.restore is None else result_key
        except _CoveredByPdf:
            return [], key
        finally:
            _pdf_read.reset(token)

    def detect_and_crop(self, img: np.ndarray, op_record: dict[str, Any]):
        # 只复用检测器明确返回的无框结果。识别失败和 PDF 文字覆盖均不算空图。
        key = (_pixel_key(img), self.cfg.Det.box_thresh, self.cfg.Det.unclip_ratio)
        empty = "The text detection result is empty"
        if self._empty_detections.get(key):
            raise RapidOCRError(empty)
        try:
            crops, detection = super().detect_and_crop(img, op_record)
        except RapidOCRError as exc:
            if exc.args == (empty,):
                self._empty_detections.put(key, True, size=512)
            raise
        state = _pdf_read.get()
        if state is None or detection.boxes is None:
            return crops, detection
        mask = state.check(detection.boxes, op_record)
        batch_size = self.cfg.Rec.rec_batch_num
        if (
            not self.use_rec
            or detection.scores is None
            or (self.use_cls and self.cfg.Cls.cls_batch_num != batch_size)
        ):
            return crops, detection
        feed = _retained_crops(crops, mask, batch_size)
        if feed is not None:
            state.restore = np.argsort(feed)
            indices = feed[state.restore]
            detection.boxes = detection.boxes[indices]
            detection.scores = [detection.scores[i] for i in indices]
            crops = [crops[i] for i in feed]
        return crops, detection

    def run_ocr_steps(self, img: np.ndarray, op_record: dict[str, Any]):
        det, cls, rec, crops = super().run_ocr_steps(img, op_record)
        state = _pdf_read.get()
        if state is not None and state.restore is not None and rec.txts is not None:
            # Restore detection order before blank/low confidence filtering.
            order = state.restore
            rec.imgs = filter_by_indices(rec.imgs, order)
            rec.txts = filter_by_indices(rec.txts, order)
            rec.scores = filter_by_indices(rec.scores, order)
            rec.word_results = filter_by_indices(rec.word_results, order)
            crops = [crops[i] for i in order]
        return det, cls, rec, crops

    def _prepare_session(self, section: Any) -> None:
        if section.get("session") is not None:
            return
        path = _local_model_path(section, Path(self.cfg.Global.model_root_dir))
        if path is None:
            # RapidOCR handles missing files, downloads and checksum failures.
            return
        from onnxruntime import InferenceSession
        from rapidocr.inference_engine.onnxruntime.main import OrtInferSession
        from rapidocr.inference_engine.onnxruntime.provider_config import ProviderConfig

        engine = self.cfg.EngineConfig[section.engine_type.value]
        provider = ProviderConfig(engine)
        providers = provider.get_ep_list()
        if [name for name, _ in providers] != ["CPUExecutionProvider"]:
            return
        OrtInferSession._verify_model(path)

        def make_options():
            options = OrtInferSession._init_sess_opts(engine)
            options.add_session_config_entry("session.intra_op.spin_duration_us", "250")
            options.add_session_config_entry("session.intra_op.spin_backoff_max", "8")
            options.add_session_config_entry("session.inter_op.allow_spinning", "0")
            return options

        source = _detector_source(path) if section is self.cfg.Det else str(path)
        recognition = section is self.cfg.Rec and (
            path.stat().st_size == _REC_SMALL_SIZE
            and DownloadFile.check_file_sha256(path, _REC_SMALL_SHA256)
        )
        options = make_options()
        if isinstance(source, bytes) or recognition:

            def fallback():
                return _buffered_session(
                    source, make_options(), providers, recognition=recognition
                )

            session = _session(options, providers, fallback, recognition=recognition)
            if recognition:
                self._native_rec = session is not None
            else:
                self._native_det = session is not None
                threads = options.intra_op_num_threads
                if threads >= 8:
                    self._region_workers = 4 if threads >= 12 else 3
            if session is None:
                session = fallback()
        else:
            session = InferenceSession(
                source, sess_options=options, providers=providers
            )
        provider.verify_providers(session.get_providers())
        # RapidOCR accepts an injected session. Its DictConfig normally permits
        # only scalar values, so allow this object on just the local section.
        section._set_flag("allow_objects", True)
        try:
            section.session = session
        finally:
            section._set_flag("allow_objects", None)

    def _load_det_model(self) -> TextDetector:
        with self._setup_lock:
            if self.text_det is not None:
                return self.text_det
            self._prepare_session(self.cfg.Det)
            if self._native_det:
                config = self.cfg.Det
                config.engine_cfg = self.cfg.EngineConfig[config.engine_type.value]
                config.model_root_dir = self.cfg.Global.model_root_dir
                detector = _DocumentDetector(config, self._document)
                self.text_det = detector
            else:
                detector = super()._load_det_model()
            original = detector.get_preprocess()
            if type(original) is DetPreProcess:
                prepare = _DetectorInput(original, native=self._native_det)
                detector.get_preprocess = lambda: prepare
            return detector

    def _load_cls_model(self):
        with self._setup_lock:
            if self.text_cls is None:
                self._prepare_session(self.cfg.Cls)
            return super()._load_cls_model()

    def _load_rec_model(self):
        with self._setup_lock:
            if self.text_rec is None:
                self._prepare_session(self.cfg.Rec)
            return super()._load_rec_model()
