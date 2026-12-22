"""使用 Docling 原生格式后端，视觉材料由 GLM-OCR 处理。"""

from pathlib import Path

from docling import document_converter
from docling.datamodel.base_models import InputFormat
from docling.document_converter import DocumentConverter

_ENGINE_ROOT = Path(__file__).resolve().parents[1] / "docling-cpu"
def make_converter(threads: int, *, formats=None) -> DocumentConverter:
    engine_module = Path(document_converter.__file__).resolve()
    if engine_module != _ENGINE_ROOT / "docling/document_converter.py":
        raise ValueError("建库需要随项目交付的解析引擎，请使用 evidence.cmd。")

    formats = formats or (InputFormat.DOCX, InputFormat.XLSX, InputFormat.CSV)
    if any(kind in (InputFormat.PDF, InputFormat.IMAGE) for kind in formats):
        raise ValueError("PDF 和图片通过 GLM-OCR 解析。")
    return DocumentConverter(allowed_formats=list(formats))
