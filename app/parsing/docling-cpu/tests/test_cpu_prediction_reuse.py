# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from PIL import Image

from docling.datamodel.accelerator_options import AcceleratorOptions
from docling.datamodel.object_detection_engine_options import (
    TransformersObjectDetectionEngineOptions,
)
from docling.datamodel.pipeline_options import RapidOcrOptions
from docling.datamodel.stage_model_specs import EngineModelConfig
from docling.models.inference_engines.object_detection.base import (
    ObjectDetectionEngineInput,
)
from docling.models.inference_engines.object_detection.transformers_engine import (
    TransformersObjectDetectionEngine,
)
from docling.models.stages.ocr.rapid_ocr_model import RapidOcrModel
from docling.utils._inference_cache import _pixel_key, _PredictionCache


@pytest.mark.parametrize("channels,stride", [(16, 1), (32, 2)])
def test_heron_preserves_residual_input_and_frozen_norm(channels, stride):
    transformers = pytest.importorskip("transformers")
    if transformers.__version__ != "5.24.1":
        pytest.skip("Heron CPU specialization requires Transformers 5.24.1")
    from transformers.models.rt_detr.modeling_rt_detr_resnet import (
        RTDetrResNetBottleNeckLayer,
        RTDetrResNetConfig,
    )
    from transformers.models.rt_detr_v2.modeling_rt_detr_v2 import (
        RTDetrV2FrozenBatchNorm2d,
        replace_batch_norm,
    )

    from docling.models.inference_engines.object_detection._heron_cpu import (
        _prepare_backbone,
    )

    with torch.random.fork_rng(devices=[]), torch.no_grad():
        torch.manual_seed(17)
        block = RTDetrResNetBottleNeckLayer(
            RTDetrResNetConfig(), 16, channels, stride=stride
        ).eval()
        replace_batch_norm(block)
        for layer in block.modules():
            if type(layer) is RTDetrV2FrozenBatchNorm2d:
                layer.weight.normal_()
                layer.bias.normal_()
                layer.running_mean.normal_()
                layer.running_var.uniform_(0, 2)
        optimized = deepcopy(block)
        _prepare_backbone(optimized)
        pixels = torch.randn(2, 16, 12, 16)
        snapshot = pixels.clone()
    with torch.inference_mode():
        expected = block(pixels)
        actual = optimized(pixels)
        assert torch.equal(snapshot, pixels)
        assert torch.equal(actual, expected)
        assert optimized.state_dict().keys() == block.state_dict().keys()


def test_heron_stem_pooling_preserves_values_and_convolution_layout():
    transformers = pytest.importorskip("transformers")
    if transformers.__version__ != "5.24.1":
        pytest.skip("Heron CPU specialization requires Transformers 5.24.1")
    from transformers.models.rt_detr.modeling_rt_detr_resnet import (
        RTDetrResNetConfig,
        RTDetrResNetEmbeddings,
    )

    from docling.models.inference_engines.object_detection._heron_cpu import (
        _prepare_backbone,
    )

    with torch.random.fork_rng(devices=[]), torch.inference_mode():
        torch.manual_seed(7)
        stem = RTDetrResNetEmbeddings(RTDetrResNetConfig()).eval()
        optimized = deepcopy(stem)
        _prepare_backbone(optimized)
        for shape in ((1, 3, 39, 44), (3, 3, 48, 47)):
            pixels = torch.randn(shape)
            expected = stem(pixels)
            actual = optimized(pixels)
            assert torch.equal(actual, expected)
            assert actual.stride() == expected.stride()
        # Never drop the indices if an embedding requests them.
        stem.pooler.return_indices = True
        _prepare_backbone(stem)
        pooled, indices = stem(torch.randn(1, 3, 47, 47))
        assert indices.shape == pooled.shape


def test_equal_bytes_with_different_pixel_layouts_do_not_match():
    image = np.arange(12, dtype=np.uint8).reshape(2, 2, 3)
    assert _pixel_key(image) != _pixel_key(image.reshape(3, 2, 2))
    assert _pixel_key(image) != _pixel_key(image.view(np.int8))


def test_size_and_count_limits_prevent_unbounded_retention():
    cache = _PredictionCache[str](budget=10, max_entries=2)
    cache.put(1, "a", size=4)
    cache.put(2, "b", size=4)
    assert cache.get(1) == "a"
    cache.put(3, "c", size=1)
    assert cache.get(2) is None
    cache.put(4, "d", size=8)
    assert cache.get(1) is None
    cache.put(5, "oversized", size=11)
    assert cache.get(5) is None
    assert cache.get(3) == "c" and cache.get(4) == "d"


def test_ocr_retries_empty_reads_and_rechecks_changed_pixels_and_flags(monkeypatch):
    calls = []

    def read(pixels, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return None
        return SimpleNamespace(
            boxes=np.array([[[1, 2], [3, 2], [3, 4], [1, 4]]]),
            txts=[str(pixels[0, 0, 0])],
            scores=[0.95],
        )

    model = RapidOcrModel(
        enabled=False,
        artifacts_path=None,
        options=RapidOcrOptions(backend="onnxruntime"),
        accelerator_options=AcceleratorOptions(device="cpu"),
    )
    model._line_cache = _PredictionCache()
    model._reader_flags = (None, None, None)
    monkeypatch.setattr(model, "reader", read, raising=False)
    image = Image.new("RGB", (8, 8))
    assert model._read(image) is None
    first = model._read(image)
    assert first is not None
    first[0][0][0][0] = 42
    assert model._read(image.copy())[0][0][0][0] == 1
    assert len(calls) == 2
    image.putpixel((0, 0), (7, 0, 0))
    assert model._read(image)[0][1] == "7"
    model.options.use_cls = False
    model._read(image)
    assert len(calls) == 4 and calls[-1]["use_cls"] is False


def test_layout_preserves_ordered_batch_threshold_and_current_metadata(monkeypatch):
    from transformers import BatchFeature

    class Processor:
        def __call__(self, *, images, return_tensors):
            values = [image.getpixel((0, 0))[0] for image in images]
            return BatchFeature({"pixels": torch.tensor(values)})

        def post_process_object_detection(self, outputs, *, target_sizes, threshold):
            return [
                dict(
                    labels=value.reshape(1),
                    scores=torch.tensor([threshold]),
                    boxes=torch.tensor([[0, 0, 1, 1]]),
                )
                for value in outputs
            ]

    class Detector:
        dtype = torch.float32
        calls = 0

        def __call__(self, *, pixels):
            self.calls += 1
            return pixels + torch.arange(len(pixels))

    engine = TransformersObjectDetectionEngine(
        options=TransformersObjectDetectionEngineOptions(),
        model_config=EngineModelConfig(repo_id="test"),
        accelerator_options=AcceleratorOptions(device="cpu"),
    )
    detector = Detector()
    engine._device = torch.device("cpu")
    monkeypatch.setattr(engine, "_processor", Processor())
    monkeypatch.setattr(engine, "_model", detector)
    engine._batch_cache = _PredictionCache()
    a = ObjectDetectionEngineInput(
        image=Image.new("RGB", (2, 2)), metadata={"page_no": 1}
    )
    b = ObjectDetectionEngineInput(image=Image.new("RGB", (2, 2), "red"))
    engine.predict_batch([a, b])[0].bboxes[0][0] = 9
    a.metadata = {"page_no": 3}
    repeated = engine.predict_batch([a, b])
    assert detector.calls == 1
    assert repeated[0].metadata == {"page_no": 3}
    assert repeated[0].bboxes[0][0] == 0
    assert engine.predict_batch([b, a])[1].label_ids == [1]
    engine.options.score_threshold = 0.5
    assert engine.predict_batch([a, b])[0].scores == [0.5]
    assert detector.calls == 3
