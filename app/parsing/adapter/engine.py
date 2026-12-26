"""使用 Docling 原生格式后端，视觉材料由 GLM-OCR 处理。"""

from pathlib import Path

from docling.datamodel.base_models import InputFormat

_ENGINE_ROOT = Path(__file__).resolve().parents[1] / "docling-cpu"


def _check_engine(module, relative):
    if Path(module.__file__).resolve() != _ENGINE_ROOT / "docling" / relative:
        raise ValueError("建库需要随项目交付的解析引擎，请使用 evidence.cmd。")


def make_converter(threads: int, *, formats=None):
    from docling import document_converter

    _check_engine(document_converter, "document_converter.py")
    formats = formats or (InputFormat.DOCX, InputFormat.XLSX, InputFormat.CSV)
    if any(kind in (InputFormat.PDF, InputFormat.IMAGE) for kind in formats):
        raise ValueError("PDF 和图片通过 GLM-OCR 解析。")
    return document_converter.DocumentConverter(allowed_formats=list(formats))


def make_word_converter():
    """使用随包 Docling 的 Word 格式识别、原生后端及默认管线。"""
    from docling.backend import msword_backend
    from docling.datamodel.base_models import BaseFormatOption
    from docling.datamodel.document import _DocumentConversionInput
    from docling.datamodel.settings import DocumentLimits
    from docling.pipeline.simple_pipeline import SimplePipeline

    _check_engine(msword_backend, "backend/msword_backend.py")
    options = {InputFormat.DOCX: BaseFormatOption(backend=msword_backend.MsWordDocumentBackend)}
    pipeline = SimplePipeline(SimplePipeline.get_default_options())

    def convert(path, *, max_file_size, max_zip_expanded_size=None):
        limits = DocumentLimits(max_file_size=max_file_size)
        if max_zip_expanded_size is not None:
            limits.max_zip_expanded_size = max_zip_expanded_size
        source = _DocumentConversionInput(path_or_stream_iterator=[path], limits=limits)
        document = next(iter(source.docs(options)), None)
        if document is None or not document.valid or document.format != InputFormat.DOCX:
            raise ValueError("DOCX 原件格式或大小无效。")
        return pipeline.execute(document, raises_on_error=False)

    return convert
