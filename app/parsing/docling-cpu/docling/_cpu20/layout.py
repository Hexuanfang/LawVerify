# SPDX-License-Identifier: MIT
"""固定 Heron 主干。保留 NCHW 卷积与原来的 FP32 舍入点。"""

import ctypes
import logging
from pathlib import Path

import torch
from torch import nn
from transformers.models.rt_detr.modeling_rt_detr_resnet import (
    RTDetrResNetConvLayer,
    RTDetrResNetShortCut,
)
from transformers.models.rt_detr_v2.modeling_rt_detr_v2 import (
    RTDetrV2ForObjectDetection,
)

from docling.models.inference_engines.object_detection._heron_cpu import _ConvOutputNorm

from .assets import checked, is_heron, supported

_log = logging.getLogger(__name__)


class _Affine(nn.Module):
    def __init__(self, norm: _ConvOutputNorm, activation: bool, kernel) -> None:
        super().__init__()
        scale = norm.weight * (norm.running_var + 1e-5).rsqrt()
        shift = norm.bias - norm.running_mean * scale
        if (
            scale.ndim != 1
            or shift.shape != scale.shape
            or any(
                a.dtype != torch.float32 or a.device.type != "cpu"
                for a in (scale, shift)
            )
        ):
            raise ValueError("不支持的归一化参数")
        self.original = norm
        self.scale = scale.contiguous()
        self.shift = shift.contiguous()
        self.activation = activation
        self.kernel = kernel

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if not (
            torch.is_inference_mode_enabled()
            and torch.get_num_threads() == 4
            and x.dtype == torch.float32
            and x.device.type == "cpu"
            and x.is_contiguous()
            and x.ndim == 4
            and x.shape[:2] == (1, self.scale.numel())
            and 0 < x.numel() <= 10_000_000
        ):
            return self._fallback(x)
        code = self.kernel(
            x.data_ptr(),
            self.scale.data_ptr(),
            self.shift.data_ptr(),
            x.shape[1],
            x.shape[2] * x.shape[3],
            int(self.activation),
        )
        if code != 0:
            return self._fallback(x)
        return x

    def _fallback(self, x: torch.Tensor) -> torch.Tensor:
        value = self.original(x)
        return torch.relu_(value) if self.activation else value


def _affine_kernel():
    kernel = ctypes.CDLL(str(checked("layout.dll"))).apply_affine
    kernel.restype = ctypes.c_int
    kernel.argtypes = [ctypes.c_void_p] * 3 + [ctypes.c_int] * 3
    return kernel


# (输入通道, 输出通道): (正方形特征图边长, 空间分块像素数)。
_SHAPES = {
    (64, 64): (160, 128),
    (64, 256): (160, 128),
    (256, 64): (160, 64),
    (256, 128): (160, 64),
    (128, 512): (80, 32),
    (256, 512): (80, 32),
    (512, 128): (80, 64),
    (512, 256): (80, 64),
    (256, 1024): (40, 16),
    (512, 1024): (40, 32),
    (1024, 256): (40, 32),
    (1024, 512): (40, 16),
    (512, 2048): (20, 16),
    (1024, 2048): (20, 16),
    (2048, 512): (20, 16),
}


def _kernel():
    func = ctypes.CDLL(str(checked("point.dll"))).point
    func.restype = ctypes.c_int
    func.argtypes = [ctypes.c_void_p] * 5 + [ctypes.c_int] * 5
    return func


class _Projection(nn.Module):
    def __init__(self, conv: nn.Conv2d, norm: _Affine, kernel) -> None:
        super().__init__()
        ci, co = conv.in_channels, conv.out_channels
        self.side, self.tile = _SHAPES[ci, co]
        w = conv.weight
        if (
            conv.stride != (1, 1)
            or conv.dilation != (1, 1)
            or conv.padding != (0, 0)
            or conv.groups != 1
            or conv.bias is not None
            or w.shape != (co, ci, 1, 1)
            or w.device.type != "cpu"
            or w.dtype != torch.float32
            or norm.scale.shape != (co,)
            or norm.shift.shape != (co,)
        ):
            raise ValueError("卷积参数不匹配")
        self.original = conv
        self.norm = norm
        self.ci, self.co = ci, co
        # 与六个输出通道的寄存器分块对应。
        self.packed = torch.cat(
            [w[min(i, co - 6) : min(i, co - 6) + 6, :, 0, 0].T for i in range(0, co, 6)]
        ).contiguous()
        self.scale = norm.scale
        self.shift = norm.shift
        self.relu = norm.activation
        self.kernel = kernel

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if not (
            torch.is_inference_mode_enabled()
            and torch.get_num_threads() == 4
            and x.device.type == "cpu"
            and x.dtype == torch.float32
            and x.is_contiguous()
            and x.shape == (1, self.ci, self.side, self.side)
        ):
            return self.norm(self.original(x))
        y = x.new_empty(1, self.co, self.side, self.side)
        rc = self.kernel(
            y.data_ptr(),
            x.data_ptr(),
            self.packed.data_ptr(),
            self.scale.data_ptr(),
            self.shift.data_ptr(),
            self.ci,
            self.co,
            self.side * self.side,
            int(self.relu),
            self.tile,
        )
        if rc:
            return self.norm(self.original(x))
        return y


@torch.inference_mode()
def prepare(model: nn.Module, folder: Path) -> bool:
    if (
        type(model) is not RTDetrV2ForObjectDetection
        or model.training
        or torch.__version__ != "2.14.1+cpu"
        or not supported(torch.get_num_threads())
    ):
        return False
    try:
        if not is_heron(folder):
            return False
        affine, point = _affine_kernel(), _kernel()
        pending = []
        for block in model.get_submodule("model.backbone.model").modules():
            if type(block) not in (RTDetrResNetConvLayer, RTDetrResNetShortCut):
                continue
            conv = block.convolution
            if (
                type(conv) is not nn.Conv2d
                or type(block.normalization) is not _ConvOutputNorm
            ):
                return False
            relu = (
                type(block) is RTDetrResNetConvLayer
                and type(block.activation) is nn.ReLU
            )
            norm = _Affine(block.normalization, relu, affine).eval()
            if conv.kernel_size == (1, 1):
                if (conv.in_channels, conv.out_channels) not in _SHAPES:
                    return False
                pending.append(
                    (block, _Projection(conv, norm, point).eval(), nn.Identity(), relu)
                )
            else:
                pending.append((block, conv, norm, relu))
    except (OSError, ValueError, RuntimeError, AttributeError) as exc:
        _log.warning("版面原生内核不可用 沿用标准推理 %s", exc)
        return False
    if sum(isinstance(layer, _Projection) for _, layer, _, _ in pending) != 36:
        return False
    # 全部层验证通过以后再一次性替换。
    for block, layer, normalizer, relu in pending:
        block.convolution = layer
        block.normalization = normalizer
        if relu:
            block.activation = nn.Identity()
    return True
