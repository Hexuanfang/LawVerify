# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

"""Reuse invariant image projections during a single CPU TableFormer call."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import torch
from torch import Tensor, nn
from torch.nn import functional as F

from docling.utils._inference_cache import _torch_cpu_context


@dataclass
class _Projection:
    source: Tensor
    version: int
    values: tuple[Tensor, ...]

    def matches(self, source: Tensor) -> bool:
        return self.source is source and self.version == source._version


_active: ContextVar[dict[nn.Module, _Projection] | None] = ContextVar(
    "tableformer_projections", default=None
)


@contextmanager
def projection_scope() -> Iterator[None]:
    """Isolate concurrent calls and release image tensors even on errors."""
    token = _active.set({} if _torch_cpu_context() is not None else None)
    try:
        yield
    finally:
        _active.reset(token)


def _can_reuse(module: nn.Module, source: Tensor) -> bool:
    return (
        not module.training
        and not torch.is_grad_enabled()
        and source.device.type == "cpu"
        and source.dtype == torch.float32
        and not source.is_inference()
    )


class _ImageAttention(nn.Module):
    """Keep the original attention kernel and the packed K/V projection."""

    def __init__(self, attention: nn.MultiheadAttention):
        super().__init__()
        self.attention = attention

    def forward(
        self, query: Tensor, key: Tensor, value: Tensor, *args, **kwargs
    ) -> tuple[Tensor, Tensor | None]:
        layer = self.attention
        cache = _active.get()
        if (
            cache is None
            or args
            or key is not value
            or query is key
            or query.ndim != 3
            or key.ndim != 3
            or kwargs
            != {"attn_mask": None, "key_padding_mask": None, "need_weights": False}
            or not _can_reuse(layer, key)
        ):
            return layer(query, key, value, *args, **kwargs)

        projection = cache.get(self)
        dim = layer.embed_dim
        if projection is None or not projection.matches(key):
            bias = layer.in_proj_bias
            packed = F.linear(
                key, layer.in_proj_weight[dim:], None if bias is None else bias[dim:]
            )
            length, batch, _ = key.shape
            values = tuple(
                part.contiguous()
                .view(length, batch * layer.num_heads, dim // layer.num_heads)
                .transpose(0, 1)
                for part in packed.chunk(2, dim=-1)
            )
            projection = cache[self] = _Projection(key, key._version, values)

        # PyTorch projects its inputs even with static K/V. An empty sequence
        # leaves only the query to project, with the original weights and bias.
        empty = key[:0]
        k, v = projection.values
        return F.multi_head_attention_forward(
            query,
            empty,
            empty,
            dim,
            layer.num_heads,
            layer.in_proj_weight,
            layer.in_proj_bias,
            None,
            None,
            False,
            layer.dropout,
            layer.out_proj.weight,
            layer.out_proj.bias,
            training=False,
            need_weights=False,
            static_k=k,
            static_v=v,
        )


class _CellImageProjection(nn.Module):
    def __init__(self, linear: nn.Linear):
        super().__init__()
        self.linear = linear

    def forward(self, source: Tensor) -> Tensor:
        cache = _active.get()
        if cache is None or not _can_reuse(self.linear, source):
            return self.linear(source)
        projection = cache.get(self)
        if projection is None or not projection.matches(source):
            projection = cache[self] = _Projection(
                source, source._version, (self.linear(source),)
            )
        return projection.values[0]


def install_image_projections(model: nn.Module) -> None:
    """Adapt only the known TableFormer decoder on this predictor instance."""
    if type(model).__name__ != "TableModel04_rs" or model.training:
        return
    for name, module in list(model.named_modules()):
        if isinstance(module, nn.TransformerDecoderLayer):
            layer = module.multihead_attn
            if (
                type(layer) is nn.MultiheadAttention
                and not layer.batch_first
                and layer.in_proj_weight is not None
                and layer.bias_k is None
                and layer.bias_v is None
                and not layer.add_zero_attn
            ):
                module.multihead_attn = _ImageAttention(layer).eval()
        elif name == "_bbox_decoder._attention":
            linear = dict(module.named_children()).get("_encoder_att")
            if type(linear) is nn.Linear:
                module.add_module("_encoder_att", _CellImageProjection(linear).eval())
