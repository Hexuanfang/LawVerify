"""默认精度配置及调用方覆盖行为。"""

from pathlib import Path

import pytest

from docling.datamodel.backend_options import ThreadedDoclingParseBackendOptions
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import (
    OcrAutoOptions,
    RapidOcrOptions,
    ThreadedPdfPipelineOptions,
)
from docling.document_converter import DocumentConverter, PdfFormatOption


@pytest.mark.parametrize("fmt", [InputFormat.PDF, InputFormat.IMAGE])
def test_precision_options_are_independent(fmt, monkeypatch):
    for key in ("DOCLING_NUM_THREADS", "OMP_NUM_THREADS", "DOCLING_DEVICE"):
        monkeypatch.delenv(key, raising=False)
    first = DocumentConverter().format_to_options[fmt].pipeline_options
    assert isinstance(first, ThreadedPdfPipelineOptions)
    assert first.accelerator_options.device == "cpu"
    assert first.accelerator_options.num_threads == 4
    assert first.layout_batch_size == 1
    assert "ocr_batch_size" not in first.model_fields_set
    assert first.do_ocr and first.do_table_structure
    assert first.table_structure_options.mode == "accurate"
    assert first.table_structure_options.do_cell_matching
    assert first.generate_page_images and first.generate_picture_images
    assert first.generate_parsed_pages
    assert first.ocr_options == RapidOcrOptions(backend="onnxruntime", lang=[])
    first.ocr_options.lang.append("en")
    second = DocumentConverter().format_to_options[fmt].pipeline_options
    assert second.ocr_options.lang == []


def test_explicit_format_replaces_precision_settings():
    options = ThreadedPdfPipelineOptions(
        layout_batch_size=3, ocr_options=OcrAutoOptions()
    )
    pdf = PdfFormatOption(
        pipeline_options=options,
        backend_options=ThreadedDoclingParseBackendOptions(parser_threads=2),
    )
    c = DocumentConverter(format_options={InputFormat.PDF: pdf})
    used = c.format_to_options[InputFormat.PDF]
    assert used.backend_options.parser_threads == 2
    assert used.pipeline_options.layout_batch_size == 3
    assert not used.pipeline_options.generate_page_images
    assert not used.pipeline_options.generate_picture_images
    assert not used.pipeline_options.generate_parsed_pages
    assert isinstance(used.pipeline_options.ocr_options, OcrAutoOptions)
    assert (
        c.format_to_options[InputFormat.IMAGE].pipeline_options.layout_batch_size == 1
    )


def test_accelerator_environment_has_priority(monkeypatch):
    monkeypatch.setenv("DOCLING_DEVICE", "auto")
    monkeypatch.setenv("DOCLING_NUM_THREADS", "2")
    options = PdfFormatOption().pipeline_options
    assert options.accelerator_options.device == "auto"
    assert options.accelerator_options.num_threads == 2


def test_default_preserves_images_and_cells():
    src = Path(__file__).resolve().parent / "data/ocr/sources/ocr_test.pdf"
    r = DocumentConverter().convert(src)
    assert r.status.value == "success" and not r.errors
    assert r.pages[0].parsed_page is not None
    assert r.pages[0].cells
    assert r.document.pages[1].image is not None
    assert r.document.export_to_markdown(traverse_pictures=True).strip()
