# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

from pathlib import Path

from docling.datamodel.base_models import ConversionStatus, InputFormat
from docling.datamodel.document import ConversionAssets
from docling.document_converter import DocumentConverter


def test_conversion_result_json_roundtrip_string(tmp_path: Path):
    source = Path("tests/data/docx/sources/content_control_with_picture.docx")
    result = DocumentConverter(allowed_formats=[InputFormat.DOCX]).convert(source)
    assert result.status == ConversionStatus.SUCCESS

    archive = tmp_path / "test-conversion.zip"
    result.save(filename=archive)
    loaded = ConversionAssets.load(filename=archive)

    assert loaded.status == result.status
    assert loaded.document.name == result.document.name
    assert loaded.document.export_to_markdown() == result.document.export_to_markdown()
