# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

"""Image-classification inference engines."""

from docling.models.inference_engines.image_classification.base import (
    BaseImageClassificationEngine,
    BaseImageClassificationEngineOptions,
    ImageClassificationEngineInput,
    ImageClassificationEngineOutput,
    ImageClassificationEngineType,
)

__all__ = [
    "BaseImageClassificationEngine",
    "BaseImageClassificationEngineOptions",
    "ImageClassificationEngineInput",
    "ImageClassificationEngineOutput",
    "ImageClassificationEngineType",
]
