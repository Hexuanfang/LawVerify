"""构建使用内置第 20 轮引擎的转换器。"""

from pathlib import Path

from docling import document_converter
from docling.datamodel.accelerator_options import AcceleratorOptions
from docling.datamodel.backend_options import ThreadedDoclingParseBackendOptions
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import OcrMode
from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption
from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline

_ENGINE_ROOT = Path(__file__).resolve().parents[1] / "docling-cpu"
_MODEL_FILES = (
    "RapidOcr/PP-OCRv6_det_small.onnx",
    "RapidOcr/PP-OCRv6_rec_small.onnx",
    "RapidOcr/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
    "docling-project--docling-layout-heron/model.safetensors",
    "docling-project--docling-layout-heron/config.json",
    "docling-project--docling-layout-heron/preprocessor_config.json",
    "docling-project--docling-models/model_artifacts/tableformer/accurate/"
    "tableformer_accurate.safetensors",
    "docling-project--docling-models/model_artifacts/tableformer/accurate/tm_config.json",
)


def make_converter(threads: int, *, formats=None, full_page_ocr=False) -> DocumentConverter:
    engine_module = Path(document_converter.__file__).resolve()
    if engine_module != _ENGINE_ROOT / "docling/document_converter.py":
        raise ValueError("建库需要随项目交付的解析引擎，请使用 evidence.cmd。")

    formats = formats or (InputFormat.PDF, InputFormat.DOCX, InputFormat.XLSX, InputFormat.CSV)
    if not any(kind in (InputFormat.PDF, InputFormat.IMAGE) for kind in formats):
        return DocumentConverter(allowed_formats=list(formats))

    artifacts = _ENGINE_ROOT / "models"
    for name in _MODEL_FILES:
        if not (artifacts / name).is_file():
            raise ValueError(f"内置离线模型缺失。{name}")

    options = StandardPdfPipeline.get_default_options()
    options.accelerator_options = AcceleratorOptions(device="cpu", num_threads=threads)
    options.artifacts_path = artifacts
    if full_page_ocr:
        options.ocr_options.mode = OcrMode.FULL_PAGE
    return DocumentConverter(
        allowed_formats=list(formats),
        format_options={
            InputFormat.PDF: PdfFormatOption(
                pipeline_options=options,
                backend_options=ThreadedDoclingParseBackendOptions(
                    parser_threads=threads
                ),
            ),
            InputFormat.IMAGE: ImageFormatOption(pipeline_options=options),
        },
    )
