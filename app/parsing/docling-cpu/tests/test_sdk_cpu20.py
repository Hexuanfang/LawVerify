# SPDX-License-Identifier: MIT
"""校验各层的部分和、残差前的归一化以及原生边界。"""

from pathlib import Path

import numpy as np
import pytest
import torch
from torch import nn

from docling._cpu20.assets import checked, supported
from docling._cpu20.layout import (
    _SHAPES,
    _Affine,
    _affine_kernel as _affine,
    _kernel,
    _Projection,
)
from docling.models.inference_engines.object_detection._heron_cpu import _ConvOutputNorm


@pytest.fixture(scope="module")
def kernels():
    if not supported(4):
        pytest.skip("native CPU required")
    try:
        funcs = (_affine(), _kernel())
    except (FileNotFoundError, RuntimeError) as exc:
        pytest.skip(str(exc))
    threads = torch.get_num_threads()
    torch.set_num_threads(4)
    try:
        yield funcs
    finally:
        torch.set_num_threads(threads)


@pytest.mark.parametrize("ci,co", list(_SHAPES))
@pytest.mark.parametrize("relu", [False, True])
@torch.inference_mode()
def test_projection(kernels, ci: int, co: int, relu: bool):
    side = _SHAPES[ci, co][0]
    g = torch.Generator().manual_seed(ci * co + int(relu))
    conv = nn.Conv2d(ci, co, 1, bias=False).eval()
    conv.weight.normal_(generator=g)
    norm = _ConvOutputNorm(co).eval()
    for p in (norm.bias, norm.running_mean, norm.weight):
        p.normal_(generator=g)
    norm.running_var.uniform_(0.01, 4, generator=g)
    x = torch.randn(1, ci, side, side, generator=g)
    x[:, :, :3] = 0
    ref = norm(conv(x))
    if relu:
        ref.relu_()
    layer = _Projection(conv, _Affine(norm, relu, kernels[0]), kernels[1])
    pred = layer(x)
    assert torch.equal(ref.view(torch.int32), pred.view(torch.int32))


@torch.inference_mode()
def test_incompatible_inputs(kernels):
    norm = _Affine(_ConvOutputNorm(64), True, kernels[0])
    with pytest.raises(ValueError, match="参数"):
        _Projection(nn.Conv2d(64, 64, 1, bias=True), norm, kernels[1])
    layer = _Projection(nn.Conv2d(64, 64, 1, bias=False), norm, kernels[1])
    x = torch.rand(2, 64, 17, 17)
    assert torch.equal(
        layer(x).view(torch.int32), norm(layer.original(x)).view(torch.int32)
    )
    other = torch.rand(1, 64, 160, 160).transpose(2, 3)
    assert torch.equal(
        layer(other).view(torch.int32), norm(layer.original(other)).view(torch.int32)
    )


def test_untrusted_binary(tmp_path, monkeypatch):
    from docling._cpu20 import assets

    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "rec.dll").write_bytes(b"invalid")
    monkeypatch.setattr(assets, "_ROOT", tmp_path)
    with pytest.raises(ValueError, match="摘要"):
        checked("rec.dll")


@pytest.fixture(scope="module")
def recognition():
    ort = pytest.importorskip("onnxruntime")
    if not supported(4) or ort.__version__ != "1.31.0":
        pytest.skip("native CPU required")
    from docling._cpu20.ocr import _session

    def options():
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = opts.inter_op_num_threads = 4
        return opts

    path = (
        Path(__file__).resolve().parents[1] / "models/RapidOcr/PP-OCRv6_rec_small.onnx"
    )
    providers = [
        ("CPUExecutionProvider", {"arena_extend_strategy": "kSameAsRequested"})
    ]
    normal = ort.InferenceSession(str(path), options(), providers=providers)
    optimized = _session(options(), providers, lambda: normal, recognition=True)
    assert optimized is not None
    return normal, optimized


@pytest.mark.parametrize(
    ("n", "w"), [(1, 320), (6, 320), (2, 389), (4, 511), (1, 1025), (7, 320)]
)
def test_recognition_scores(recognition, n, w):
    x = np.random.default_rng(n).uniform(-1, 1, (n, 3, 48, w)).astype("f")
    x[:, :, :, w // 2 :] = 0
    x[-1, -1, -1, -1] = 1e-5
    a, b = (session.run(None, {"x": x})[0] for session in recognition)
    assert a.shape == b.shape and a.dtype == b.dtype == np.float32
    assert a.tobytes() == b.tobytes()


def test_document_cache():
    from rapidocr.ch_ppocr_det.utils import TextDetOutput

    from docling._cpu20.ocr import _Document
    from docling._cpu20.reuse import _ExactDetector

    class Result:
        pass

    first, second = Result(), Result()
    state = _Document()
    state.begin(first)
    calls = 0

    def detect(image):
        nonlocal calls
        calls += 1
        return TextDetOutput()

    state.cache = _ExactDetector(detect)
    x = np.zeros((10, 10, 3), dtype="u1")
    state.cache(x)
    state.begin(first)
    state.cache(x.copy())
    assert calls == 1
    x[0, 0, 0] = 1
    state.cache(x)
    assert calls == 2
    state.begin(second)
    assert state.cache is None


def test_unsupported_threads():
    from docling._cpu20.ocr import _session

    ort = pytest.importorskip("onnxruntime")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    assert _session(opts, [], None, recognition=True) is None
