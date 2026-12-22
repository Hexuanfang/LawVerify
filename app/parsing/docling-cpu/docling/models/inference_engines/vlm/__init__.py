# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

"""VLM (Vision-Language Model) inference engines."""

# Import base classes and types (no circular dependency)
from docling.models.inference_engines.vlm.base import (
    BaseVlmEngine,
    BaseVlmEngineOptions,
    VlmEngineInput,
    VlmEngineOutput,
    VlmEngineType,
)

__all__ = [
    "BaseVlmEngine",
    "BaseVlmEngineOptions",
    "VlmEngineInput",
    "VlmEngineOutput",
    "VlmEngineType",
]
