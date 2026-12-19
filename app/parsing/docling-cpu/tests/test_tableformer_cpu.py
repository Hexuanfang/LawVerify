# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
import torch
from torch import nn

from docling.models.stages.table_structure._tableformer_cpu import (
    _CellImageProjection,
    _ImageAttention,
    projection_scope,
)


@pytest.mark.parametrize("bias", [False, True])
@torch.no_grad()
def test_decoder_matches_torch_with_changing_queries_and_image(bias):
    original = nn.MultiheadAttention(32, 4, bias=bias).eval()
    decoder = _ImageAttention(original).eval()
    image = torch.randn(2, 17, 32).transpose(0, 1)
    with projection_scope():
        for step in range(4):
            query = torch.randn(1, 2, 32)
            if step == 2:
                image.add_(1)
            if step == 3:
                image = torch.randn_like(image)
            actual, weights = decoder(
                query,
                image,
                image,
                attn_mask=None,
                key_padding_mask=None,
                need_weights=False,
            )
            expected, _ = original(query, image, image, need_weights=False)
            assert weights is None
            assert torch.equal(actual, expected)

        query = torch.randn(1, 2, 32)
        mask = torch.zeros(2, 17, dtype=torch.bool)
        mask[:, 2:] = True
        actual, weights = decoder(query, image, image, mask)
        expected, reference_weights = original(query, image, image, mask)
        assert torch.equal(actual, expected)
        assert torch.equal(weights, reference_weights)


def test_cell_projection_isolated_between_threads_and_released_on_error():
    linear = nn.Linear(16, 16).eval()
    projection = _CellImageProjection(linear).eval()
    both_ready = Barrier(2)
    calls = []
    linear.register_forward_hook(lambda module, inputs, output: calls.append(inputs[0]))

    @torch.no_grad()
    def predict(value):
        image = torch.full((1, 7, 16), value)
        with pytest.raises(RuntimeError, match="cancelled"), projection_scope():
            first = projection(image)
            both_ready.wait(timeout=10)
            assert torch.equal(projection(image), first)
            image.add_(2)
            assert torch.equal(
                projection(image),
                nn.functional.linear(image, linear.weight, linear.bias),
            )
            raise RuntimeError("cancelled")
        projection(image)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(predict, [1.0, -1.0]))
    assert len(calls) == 6


def test_gradients_are_never_reused():
    projection = _CellImageProjection(nn.Linear(8, 8)).eval()
    image = torch.randn(1, 3, 8, requires_grad=True)
    with projection_scope():
        for _ in range(2):
            projection(image).sum().backward()
    assert image.grad is not None
