# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

"""Reuse private convolution outputs in the pinned Heron inference backbone."""

import torch
from torch import nn
from transformers.models.rt_detr.modeling_rt_detr_resnet import (
    RTDetrResNetBottleNeckLayer,
    RTDetrResNetConvLayer,
    RTDetrResNetEmbeddings,
    RTDetrResNetShortCut,
)
from transformers.models.rt_detr_v2.modeling_rt_detr_v2 import (
    RTDetrV2ForObjectDetection,
    RTDetrV2FrozenBatchNorm2d,
)


class _StemMaxPool(nn.MaxPool2d):
    def forward(self, input: torch.Tensor) -> torch.Tensor:
        if (
            not torch.is_inference_mode_enabled()
            or input.dtype != torch.float32
            or input.device.type != "cpu"
            or not input.is_contiguous()
        ):
            return super().forward(input)
        # Vectorize the maximum across channels. Restore NCHW before the
        # next convolution so it keeps the same FP32 accumulation order.
        return (
            super()
            .forward(input.contiguous(memory_format=torch.channels_last))
            .contiguous()
        )


class _ConvOutputNorm(RTDetrV2FrozenBatchNorm2d):
    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if not torch.is_inference_mode_enabled() or x.dtype != torch.float32:
            return super().forward(x)
        # Keep the original rounding after each operation. Folding this
        # affine transform into the convolution can change detection scores.
        scale = self.weight * (self.running_var + 1e-5).rsqrt()
        shift = self.bias - self.running_mean * scale
        return x.mul_(scale.view(1, -1, 1, 1)).add_(shift.view(1, -1, 1, 1))


def _reuse_conv_outputs(model: nn.Module) -> None:
    if type(model) is not RTDetrV2ForObjectDetection or model.training:
        return
    _prepare_backbone(model.model.backbone)


def _prepare_backbone(backbone: nn.Module) -> None:
    for block in backbone.modules():
        if type(block) is RTDetrResNetEmbeddings:
            pool = block.pooler
            if type(pool) is nn.MaxPool2d and not pool.return_indices:
                block.pooler = _StemMaxPool(
                    pool.kernel_size,
                    pool.stride,
                    pool.padding,
                    pool.dilation,
                    ceil_mode=pool.ceil_mode,
                ).eval()
        if type(block) in (RTDetrResNetConvLayer, RTDetrResNetShortCut):
            # Both blocks pass a fresh, unshared convolution result directly
            # to normalization. Never overwrite an input on the residual path.
            norm = block.normalization
            if (
                type(block.convolution) is not nn.Conv2d
                or type(norm) is not RTDetrV2FrozenBatchNorm2d
                or norm.weight.dtype != torch.float32
            ):
                continue
            replacement = _ConvOutputNorm(norm.weight.numel())
            replacement.load_state_dict(norm.state_dict(), assign=True)
            block.normalization = replacement.eval()
        if type(block) in (RTDetrResNetConvLayer, RTDetrResNetBottleNeckLayer):
            if type(block.activation) is nn.ReLU:
                block.activation.inplace = True
