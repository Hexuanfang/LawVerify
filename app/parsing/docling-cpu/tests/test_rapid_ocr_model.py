# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from docling.datamodel.accelerator_options import AcceleratorOptions
from docling.datamodel.pipeline_options import RapidOcrOptions
from docling.models.stages.ocr.rapid_ocr_model import RapidOcrModel

pytestmark = pytest.mark.ml_ocr


def test_zero_channel_folding_keeps_every_live_projection():
    from docling.models.stages.ocr._rapidocr_cpu import _fold_zero_channels

    # Only the first column is inert. Others have a nonzero expansion,
    # a significant bias or a single significant weight in the last row.
    tiny = np.float32(2.0**-130)
    expand = np.zeros((4, 2), dtype=np.float32)
    expand[1, 1] = 1
    bias = np.array([-tiny, tiny, 1, tiny], dtype=np.float32)
    project = np.full((2, 4), tiny, dtype=np.float32)
    project[1, 3] = -1
    original_bias, original_project = bias.copy(), project.copy()
    _fold_zero_channels(expand, bias, project)
    assert bias[0] == 0 and not project[:, 0].any()
    np.testing.assert_array_equal(bias[1:], original_bias[1:])
    np.testing.assert_array_equal(project[:, 1:], original_project[:, 1:])


def test_detector_ignores_unverified_graph_with_matching_size(tmp_path):
    from docling.models.stages.ocr._rapidocr_cpu import (
        _DET_SMALL_SIZE,
        _detector_source,
    )

    path = tmp_path / "PP-OCRv6_det_small.onnx"
    with path.open("wb") as stream:
        stream.write(b"conv2d_160.w_0")
        stream.truncate(_DET_SMALL_SIZE)
    assert _detector_source(path) == str(path)


def test_cpu_detector_preserves_raw_probability_maps(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from docling.datamodel.settings import settings
    from docling.models.stages.ocr._rapidocr_cpu import (
        _buffered_session,
        _CpuRapidOCR,
        _detector_source,
        _more_regions,
    )

    ort = pytest.importorskip("onnxruntime")
    root = settings.artifacts_path or settings.cache_dir / "models"
    path = root / RapidOcrModel._model_repo_folder / "PP-OCRv6_det_small.onnx"
    if not path.is_file():
        pytest.skip("Local PP-OCRv6 small detector is unavailable")
    digest = sha256(path.read_bytes()).digest()
    source = _detector_source(path)
    assert isinstance(source, bytes) and sha256(source).digest() != digest
    assert sha256(path.read_bytes()).digest() == digest
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 4
    opts.enable_cpu_mem_arena = False
    providers = [
        ("CPUExecutionProvider", {"arena_extend_strategy": "kSameAsRequested"})
    ]
    original = ort.InferenceSession(str(path), opts, providers=providers)
    optimized = _buffered_session(source, opts, providers)
    name = original.get_inputs()[0].name
    rng = np.random.default_rng(42)
    retained = []
    for h, w, more in ((64, 320, True), (256, 96, True), (64, 320, False)):
        pixels = rng.uniform(-2.1, 2.6, (1, 3, h, w)).astype(np.float32)
        expected = original.run(None, {name: pixels})[0]
        token = _more_regions.set(more)
        try:
            actual = optimized.run(None, {name: pixels})[0]
        finally:
            _more_regions.reset(token)
        retained.append((expected, actual))
    # Later runs must not recycle buffers still owned by earlier results.
    for expected, actual in retained:
        assert actual.shape == expected.shape and actual.tobytes() == expected.tobytes()

    # 第一个同步调用尚未完成时,第二个请求必须能从同一会话取回自己的结果。
    reader = _CpuRapidOCR(params={})
    started, release = Event(), Event()
    run = ort.InferenceSession.run
    inputs = [rng.random((1, 3, h, w), np.float32) for h, w in [(96, 128), (160, 64)]]
    reference = [original.run(None, {name: a})[0] for a in inputs]

    def hold(self, *args, **kwargs):
        started.set()
        assert release.wait(timeout=15)
        return run(self, *args, **kwargs)

    def detect(i):
        with reader._region_buffers(i + 1, 8, 2):
            return optimized.run(None, {name: inputs[i]})[0]

    monkeypatch.setattr(ort.InferenceSession, "run", hold)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(detect, 0)
        try:
            assert started.wait(timeout=5)
            second = pool.submit(detect, 1)
            assert second.result(timeout=10).tobytes() == reference[1].tobytes()
        finally:
            release.set()
        assert first.result(timeout=5).tobytes() == reference[0].tobytes()


@pytest.mark.parametrize(("threads", "workers"), [(4, 1), (8, 3), (12, 4)])
def test_cpu_detector_limits_region_workers(threads, workers, monkeypatch):
    import os

    from docling.datamodel.settings import settings
    from docling.utils.utils import safe_version

    pytest.importorskip("onnxruntime")
    if safe_version("rapidocr") != "3.10.0":
        pytest.skip("Requires the pinned RapidOCR reader")
    root = settings.artifacts_path or settings.cache_dir / "models"
    path = root / RapidOcrModel._model_repo_folder / "PP-OCRv6_det_small.onnx"
    if not path.is_file():
        pytest.skip("Local PP-OCRv6 small detector is unavailable")
    from docling.models.stages.ocr._rapidocr_cpu import _CpuRapidOCR

    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    reader = _CpuRapidOCR(
        params={
            "Det.model_path": str(path),
            "EngineConfig.onnxruntime.intra_op_num_threads": threads,
        }
    )
    reader._load_det_model()
    assert reader._region_workers == workers


def test_dense_regions_keep_rendering_and_results_in_order(monkeypatch):
    from threading import Event, get_ident

    from docling_core.types.doc import BoundingBox, CoordOrigin
    from PIL import Image

    from docling.datamodel.base_models import Page
    from docling.utils.utils import safe_version

    pytest.importorskip("onnxruntime")
    if safe_version("rapidocr") != "3.10.0":
        pytest.skip("Requires the pinned RapidOCR reader")
    model = RapidOcrModel(
        enabled=True,
        artifacts_path=None,
        options=RapidOcrOptions(backend="onnxruntime", lang=[], scale=1),
        accelerator_options=AcceleratorOptions(device="cpu", num_threads=4),
    )
    reader = model._cpu_reader
    assert reader is not None
    monkeypatch.setattr(reader, "_load_det_model", lambda: None)
    reader._region_workers = 2
    page = Page(page_no=1)
    boxes = [
        BoundingBox(l=x, t=0, r=x + 64, b=48, coord_origin=CoordOrigin.TOPLEFT)
        for x in range(0, 8 * 64, 64)
    ]
    caller = get_ident()
    rendered = []
    second = Event()

    def render(scale, cropbox):
        assert get_ident() == caller
        index = int(cropbox.l // 64)
        rendered.append(index)
        return Image.new("RGB", (64, 48), (index, 0, 0))

    monkeypatch.setattr(page, "_backend", SimpleNamespace(get_page_image=render))

    def read(image):
        index = image.getpixel((0, 0))[0]
        if not index:
            assert second.wait(timeout=5)
        if index == 1:
            second.set()
        return [([[0, 0], [1, 1]], str(index), 1.0)]

    monkeypatch.setattr(model, "_read", read)
    stream = model._read_regions(page, boxes, None, None)
    first = next(stream)
    assert len(rendered) <= 4
    results = [first, *stream]
    assert rendered == list(range(8))
    assert [int(lines[0][1]) for _, _, lines in results if lines] == rendered

    def fail(image):
        if image.getpixel((0, 0))[0] == 1:
            raise RuntimeError("region failed")
        return []

    monkeypatch.setattr(model, "_read", fail)
    stream = model._read_regions(page, boxes, None, None)
    assert next(stream)[0] == boxes[0]
    with pytest.raises(RuntimeError, match="region failed"):
        next(stream)

    def serial(image):
        assert get_ident() == caller
        return []

    monkeypatch.setattr(model, "_read", serial)
    assert len(list(model._read_regions(page, boxes[:2], None, None))) == 2
    wide = boxes[0].model_copy(update={"r": 3000})
    assert len(list(model._read_regions(page, [wide, *boxes], None, None))) == 9
    tall = boxes[0].model_copy(update={"b": 2200})
    assert len(list(model._read_regions(page, [tall, *boxes], None, None))) == 9
    reader._region_workers = 1
    assert len(list(model._read_regions(page, boxes, None, None))) == 8


def test_empty_detection_reuse_requires_identical_pixels_and_thresholds(monkeypatch):
    pytest.importorskip("onnxruntime")
    from rapidocr.ch_ppocr_det.utils import TextDetOutput
    from rapidocr.main import RapidOCRError

    from docling.models.stages.ocr._rapidocr_cpu import _CpuRapidOCR

    reader = _CpuRapidOCR(params={})
    calls = []

    def detect(img):
        calls.append(img.shape)
        if img[0, 0, 0] and len(calls) == 2:
            raise RapidOCRError("inference unavailable")
        if img[0, 0, 0]:
            boxes = np.array([[[2, 2], [36, 2], [36, 20], [2, 20]]], np.float32)
            return TextDetOutput(img, boxes, [1.0])
        return TextDetOutput()

    monkeypatch.setattr(reader, "_load_det_model", lambda: detect)
    pixels = np.zeros((64, 96, 3), np.uint8)
    for img in (pixels, pixels.copy()):
        with pytest.raises(RapidOCRError, match="detection result is empty"):
            reader.detect_and_crop(img, {})
    assert len(calls) == 1
    changed = pixels.copy()
    changed[0, 0, 0] = 1
    with pytest.raises(RapidOCRError, match="inference unavailable"):
        reader.detect_and_crop(changed, {})
    crops, _ = reader.detect_and_crop(changed, {})
    assert len(crops) == 1
    reader.update_params(box_thresh=0.25)
    with pytest.raises(RapidOCRError, match="detection result is empty"):
        reader.detect_and_crop(pixels, {})
    assert len(calls) == 4


def test_cpu_ocr_threads_override_preserves_custom_engine_settings():
    from docling.utils.utils import safe_version

    pytest.importorskip("onnxruntime")
    if safe_version("rapidocr") != "3.10.0":
        pytest.skip("Requires the pinned RapidOCR reader")
    key = "EngineConfig.onnxruntime.intra_op_num_threads"
    accelerator = AcceleratorOptions(device="cpu", num_threads=4)

    def create(params):
        return RapidOcrModel(
            enabled=True,
            artifacts_path=None,
            options=RapidOcrOptions(
                backend="onnxruntime", lang=[], rapidocr_params=params
            ),
            accelerator_options=accelerator,
        )

    single = create({key: 1})
    assert single.reader.cfg.EngineConfig.onnxruntime.intra_op_num_threads == 1
    assert not single._prefer_single_page
    assert single._cpu_reader is single.reader
    assert accelerator.num_threads == 4
    custom = create({key: 1, "Det.box_thresh": 0.33})
    assert custom.reader.cfg.Det.box_thresh == 0.33
    assert custom._cpu_reader is None and custom._line_cache is None


def test_recognition_buffers_preserve_logits_across_width_changes():
    from docling.datamodel.settings import settings
    from docling.models.stages.ocr._rapidocr_cpu import _buffered_session

    ort = pytest.importorskip("onnxruntime")
    root = settings.artifacts_path or settings.cache_dir / "models"
    path = root / RapidOcrModel._model_repo_folder / "PP-OCRv6_rec_small.onnx"
    if not path.is_file():
        pytest.skip("Local PP-OCRv6 small recognizer is unavailable")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.enable_cpu_mem_arena = False
    providers = [
        ("CPUExecutionProvider", {"arena_extend_strategy": "kSameAsRequested"})
    ]
    original = ort.InferenceSession(str(path), opts, providers=providers)
    optimized = _buffered_session(str(path), opts, providers, recognition=True)
    name = original.get_inputs()[0].name
    rng = np.random.default_rng(13)
    for n, width in ((6, 320), (6, 320), (1, 810), (6, 320), (2, 320)):
        pixels = rng.uniform(-1, 1, (n, 3, 48, width)).astype(np.float32)
        expected = original.run(None, {name: pixels})[0]
        actual = optimized.run(None, {name: pixels})[0]
        assert isinstance(actual, np.ndarray) and isinstance(expected, np.ndarray)
        assert actual.shape == expected.shape and actual.tobytes() == expected.tobytes()


def test_pdf_coverage_is_rechecked_before_skipping_recognition(monkeypatch):
    from docling_core.types.doc import BoundingBox, CoordOrigin, Size
    from docling_core.types.doc.page import (
        BoundingRectangle,
        PdfCellRenderingMode,
        PdfTextCell,
        TextCell,
    )
    from PIL import Image

    from docling.datamodel.base_models import Page
    from docling.datamodel.pipeline_options import OcrMode
    from docling.models.base_ocr_model import _empty_segmented_page
    from docling.utils.utils import safe_version

    pytest.importorskip("onnxruntime")
    if safe_version("rapidocr") != "3.10.0":
        pytest.skip("Requires the pinned RapidOCR reader")
    from rapidocr.ch_ppocr_det.utils import TextDetOutput
    from rapidocr.main import RapidOCR

    model = RapidOcrModel(
        enabled=True,
        artifacts_path=None,
        options=RapidOcrOptions(backend="onnxruntime", lang=[], use_cls=False, scale=2),
        accelerator_options=AcceleratorOptions(device="cpu"),
    )
    image = Image.new("RGB", (120, 60))
    page = Page(page_no=1, size=Size(width=500, height=500))
    page.parsed_page = _empty_segmented_page(page)
    region = BoundingBox(l=50, t=40, r=110, b=70, coord_origin=CoordOrigin.TOPLEFT)
    first = region.model_copy(update={"r": 70})
    second = region.model_copy(update={"l": 90})
    page.parsed_page.textline_cells = [
        TextCell(
            index=i,
            text="native",
            orig="native",
            from_ocr=False,
            rect=BoundingRectangle.from_bounding_box(box),
        )
        for i, box in enumerate((first, second))
    ]
    batches = []

    def detect(self, img, record):
        boxes = np.array(
            [[[x, 4], [x + 20, 4], [x + 20, 24], [x, 24]] for x in (6, 90)],
            dtype=np.float32,
        )
        return [img, img], TextDetOutput(img, boxes, [1.0, 1.0])

    def recognize(crops):
        batches.append(len(crops))
        return SimpleNamespace(
            imgs=crops,
            txts=("one", "two"),
            scores=[0.9, 0.95],
            word_results=(None, None),
            elapse=0.0,
        )

    monkeypatch.setattr(RapidOCR, "detect_and_crop", detect)
    monkeypatch.setattr(model.reader, "recognize_txt", recognize)
    assert model._read(image, model._prioritized_text(page), region) == []
    assert batches == []
    # The second line is now invisible, even though the pixels did not change.
    page.parsed_page.textline_cells[1] = PdfTextCell.model_construct(
        rect=BoundingRectangle.from_bounding_box(second),
        rendering_mode=PdfCellRenderingMode.INVISIBLE,
    )
    lines = model._read(image, model._prioritized_text(page), region)
    assert lines is not None and [line[1] for line in lines] == ["one", "two"]
    assert batches == [2]
    model.options.detect_orientation = True
    assert model._prioritized_text(page) is None
    model.options.detect_orientation = False
    for mode in (OcrMode.LAYOUT_REGIONS, OcrMode.FULL_PAGE):
        model.options.mode = mode
        assert model._prioritized_text(page) is None


def test_partial_pdf_coverage_preserves_batches_and_reading_order(monkeypatch):
    from docling_core.types.doc import BoundingBox, CoordOrigin
    from PIL import Image

    from docling.datamodel.spatial import BoundingBoxSpatialIndex
    from docling.utils.utils import safe_version

    pytest.importorskip("onnxruntime")
    if safe_version("rapidocr") != "3.10.0":
        pytest.skip("Requires the pinned RapidOCR reader")
    from rapidocr.ch_ppocr_det.utils import TextDetOutput
    from rapidocr.main import RapidOCR

    model = RapidOcrModel(
        enabled=True,
        artifacts_path=None,
        options=RapidOcrOptions(backend="onnxruntime", lang=[], use_cls=False, scale=1),
        accelerator_options=AcceleratorOptions(device="cpu"),
    )
    image = Image.new("RGB", (512, 128))
    region = BoundingBox(l=0, t=0, r=512, b=128, coord_origin=CoordOrigin.TOPLEFT)
    # Interleave tied ratios across batch boundaries and a short final batch.
    widths = [
        60,
        20,
        60,
        30,
        20,
        20,
        30,
        90,
        30,
        20,
        60,
        20,
        90,
        30,
        20,
        60,
        20,
        30,
        60,
        30,
        60,
    ]
    order = np.argsort(widths)
    batches = []

    def detect(self, img, record):
        crops = [np.full((10, w, 3), i, np.uint8) for i, w in enumerate(widths)]
        boxes = np.array(
            [
                [[x, 8], [x + 10, 8], [x + 10, 18], [x, 18]]
                for x in range(0, 20 * len(crops), 20)
            ],
            dtype=np.float32,
        )
        return crops, TextDetOutput(img, boxes, [1.0] * len(crops))

    def recognize(crops):
        ids = [int(c[0, 0, 0]) for c in crops]
        sorted_ids = np.argsort([c.shape[1] / c.shape[0] for c in crops])
        batches.append([ids[i] for i in sorted_ids])
        return SimpleNamespace(
            imgs=crops,
            txts=tuple(str(i) for i in ids),
            scores=[0.8 + i / 1000 for i in ids],
            word_results=(None,) * len(ids),
            elapse=0.0,
        )

    monkeypatch.setattr(RapidOCR, "detect_and_crop", detect)
    monkeypatch.setattr(model.reader, "recognize_txt", recognize)

    def read_with_gaps(gaps):
        text = BoundingBoxSpatialIndex._from_boxes(
            [
                region.model_copy(update={"l": i * 20, "r": i * 20 + 10})
                for i in range(len(widths))
                if i not in gaps
            ]
        )
        lines = model._read(image, text, region)
        assert lines is not None
        return [(box[0][0], txt, score) for box, txt, score in lines]

    wanted = [*order[:6], *order[12:]]
    expected = [(i * 20, str(i), 0.8 + i / 1000) for i in sorted(wanted)]
    gaps = {order[1], order[13], order[-1]}
    assert read_with_gaps(gaps) == expected
    assert read_with_gaps(gaps) == expected
    assert batches == [wanted]
    assert len(read_with_gaps({order[6]})) == 6
    assert batches[-1] == list(order[6:12])
    # The same pixels on a scan must still produce every line.
    full = model._read(image)
    assert full is not None and len(full) == len(widths)
    assert batches[-1] == list(order)


def test_detector_rejects_changed_library_cache_file(tmp_path, monkeypatch):
    from rapidocr.inference_engine.base import InferSession
    from rapidocr.main import RapidOCR

    from docling.models.stages.ocr._rapidocr_cpu import _local_model_path

    config = RapidOCR().cfg.Det
    expected = b"model bytes"
    info = {
        "model_dir": "https://example.org/models/det.onnx",
        "SHA256": sha256(expected).hexdigest(),
    }
    monkeypatch.setattr(InferSession, "get_model_url", lambda file_info: info)
    path = tmp_path / "det.onnx"
    assert _local_model_path(config, tmp_path) is None
    path.write_bytes(expected)
    assert _local_model_path(config, tmp_path) == path
    path.write_bytes(b"changed")
    assert _local_model_path(config, tmp_path) is None
    info.pop("SHA256")
    assert _local_model_path(config, tmp_path) is None


def test_detector_input_matches_rapidocr_for_all_pixel_values():
    from rapidocr.ch_ppocr_det.utils import DetPreProcess

    from docling.models.stages.ocr._rapidocr_cpu import _DetectorInput

    # Different channel statistics and reversed strides expose swapped channels.
    original = DetPreProcess(
        limit_side_len=32, mean=[0.4, 0.5, 0.6], std=[0.21, 0.22, 0.23]
    )
    optimized = _DetectorInput(original)
    ramp = np.arange(256, dtype=np.uint8)
    image = np.stack([ramp, ramp[::-1], np.roll(ramp, 19)], axis=-1)
    image = np.tile(image[None], (32, 1, 1))
    for pixels in (image, image[::2, ::-3], image.astype(np.float32)):
        expected = original(pixels)
        actual = optimized(pixels)
        assert actual is not None and expected is not None
        assert actual.shape == expected.shape and actual.dtype == expected.dtype
        assert actual.tobytes() == expected.tobytes()


def _capture_params(
    monkeypatch: pytest.MonkeyPatch,
    options: RapidOcrOptions,
    artifacts_path: Path,
    resolved_device: str = "cpu",
) -> dict[str, object]:
    """Build a RapidOcrModel with real rapidocr resolution but faked inference
    and downloading, returning the params dict handed to RapidOCR.

    artifacts_path is strictly offline, so the checkpoints are prefetched first.
    """
    import rapidocr

    captured: dict[str, object] = {}

    class FakeRapidOCR:
        def __init__(self, *, params):
            captured["params"] = params

    monkeypatch.setattr(rapidocr, "RapidOCR", FakeRapidOCR)
    monkeypatch.setattr(
        "docling.models.stages.ocr.rapid_ocr_model.decide_device",
        lambda device: resolved_device,
    )
    monkeypatch.setattr(
        "docling.models.stages.ocr.rapid_ocr_model.download_url_with_progress",
        lambda url, *, progress: BytesIO(b"dummy content"),
    )
    RapidOcrModel.download_models(
        backend=options.backend,
        lang=options.lang[0],
        local_dir=artifacts_path / RapidOcrModel._model_repo_folder,
    )

    RapidOcrModel(
        enabled=True,
        artifacts_path=artifacts_path,
        options=options,
        accelerator_options=AcceleratorOptions(device="cpu", num_threads=4),
    )
    return captured["params"]


@pytest.mark.parametrize(
    ("backend", "engine_key"),
    [
        ("onnxruntime", "EngineConfig.onnxruntime.intra_op_num_threads"),
        ("openvino", "EngineConfig.openvino.inference_num_threads"),
        ("paddle", "EngineConfig.paddle.cpu_math_library_num_threads"),
    ],
)
def test_rapidocr_num_threads_propagated_per_engine(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    backend: str,
    engine_key: str,
):
    params = _capture_params(monkeypatch, RapidOcrOptions(backend=backend), tmp_path)
    # num_threads must reach the engine actually in use, not only ONNXRuntime.
    assert params[engine_key] == 4


@pytest.mark.parametrize("backend", ["onnxruntime", "paddle", "torch"])
def test_rapidocr_gpu_device_uses_cuda_ep_cfg_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    backend: str,
):
    params = _capture_params(
        monkeypatch,
        RapidOcrOptions(backend=backend),
        tmp_path,
        resolved_device="cuda:2",
    )
    # The GPU device id must use the engine's real key; the legacy top-level
    # `gpu_id` key is not read by RapidOCR (see #3049 for the torch fix).
    assert f"EngineConfig.{backend}.cuda_ep_cfg.device_id" in params
    assert params[f"EngineConfig.{backend}.cuda_ep_cfg.device_id"] == 2
    assert params[f"EngineConfig.{backend}.use_cuda"] is True
    assert f"EngineConfig.{backend}.gpu_id" not in params


def test_rapidocr_pins_explicit_model_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    params = _capture_params(
        monkeypatch, RapidOcrOptions(backend="onnxruntime"), tmp_path
    )
    # Paths are always pinned now, so rapidocr never lazy-resolves models.
    assert params["Det.model_path"] is not None
    assert params["Rec.model_path"] is not None
    assert "Det.lang_type" not in params
    assert "Rec.lang_type" not in params
