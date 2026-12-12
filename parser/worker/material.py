import os
from functools import lru_cache
from io import BytesIO
from math import isfinite
from pathlib import Path

import numpy as np
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling.utils.pdf_char_geometry import open_pdf
from docling_core.types.doc import TableItem, TextItem
from docling_core.types.io import DocumentStream

from .ocr import (
    MAX_LINES,
    OcrInputError,
    _encode_ocr_lines,
    _ocr_model,
    input_page,
    merge_ocr_lines,
    normalized_line,
)
from .semantic import MAX_TABLE_CELLS, MAX_UPLOAD_BYTES, read_word

DOCUMENTS = {".pptx", ".xlsx", ".html", ".htm", ".epub", ".odt", ".ods", ".odp", ".rtf"}
IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
TEXT = {".txt", ".md", ".markdown", ".csv", ".tsv"}


def resource_dir(variable):
    configured = os.environ.get(variable)
    if not configured or not Path(configured).is_dir():
        raise FileNotFoundError(f"请配置本地模型目录 {variable}。")
    return Path(configured).resolve()


@lru_cache(maxsize=2)
def converter(pdf_model_dir=None):
    if pdf_model_dir is None:
        return DocumentConverter()
    options = PdfPipelineOptions(
        artifacts_path=pdf_model_dir, do_ocr=False, enable_remote_services=False,
    )
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})


def pdf_locator(provenance, pages):
    page = pages.get(provenance.page_no)
    if page is None or not page.size.width or not page.size.height:
        return {"page": provenance.page_no}
    width, height = page.size.width, page.size.height
    bbox = provenance.bbox.to_top_left_origin(height)
    values = (bbox.l / width, bbox.t / height, bbox.r / width, bbox.b / height)
    box = [min(1, max(0, value)) for value in values]
    if all(isfinite(value) for value in values) and box[0] < box[2] and box[1] < box[3]:
        return {"page": provenance.page_no, "box": box}
    return {"page": provenance.page_no}


def extract(document):
    for paragraph, (item, _) in enumerate(document.iterate_items(), 1):
        if isinstance(item, TableItem):
            if item.data.num_rows * item.data.num_cols > MAX_TABLE_CELLS:
                raise ValueError("表格超过 20,000 个单元格。")
            value = item.export_to_markdown(doc=document).strip()
            kind = "table"
        elif isinstance(item, TextItem):
            value = item.text.strip()
            kind = "paragraph"
        else:
            continue
        if not value:
            continue
        if not item.prov:
            yield (kind, value, {"paragraph": paragraph})
            continue
        for part in item.prov:
            start, end = part.charspan
            text = item.text[start:end].strip() if isinstance(item, TextItem) else value
            if text:
                yield (kind, text, pdf_locator(part, document.pages))


def recognize(data, page):
    with input_page(data, page) as (image, _):
        if all(low >= 250 for low, _ in image.getextrema()):
            return [], "blank"
        model = _ocr_model(resource_dir("LAWVERIFY_OCR_MODEL_DIR"))
        result = model.reader(np.asarray(image))
        if result.boxes is None:
            return [], "unreadable"
        if len(result.boxes) > MAX_LINES:
            raise ValueError("本页识别区域超过 2000 条。")
        lines = []
        for points, value, score in zip(result.boxes, result.txts, result.scores, strict=True):
            line = normalized_line(points.tolist(), value, float(score), image.size)
            if line is not None:
                lines.append(line)
        segments = []
        for segment in merge_ocr_lines(lines, encode=_encode_ocr_lines):
            boxes = [[line.left, line.top, line.right, line.bottom]
                     for line in (lines[index] for index in segment.line_indexes)]
            left, top, right, bottom = zip(*boxes, strict=True)
            locator = {"page": page, "box": [min(left), min(top), max(right), max(bottom)], "boxes": boxes}
            segments.append(("ocr", segment.text, locator))
        return segments, None if segments else "unreadable"


def parse_material(data, suffix):
    if not data:
        raise ValueError("文件为空。")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("文件超过 100 MB。")
    warnings, gaps, rows = [], [], []
    pages, count = set(), None
    if suffix in TEXT:
        value = data.decode("utf-8-sig")
        rows = [("paragraph", line.strip(), {"paragraph": number})
                for number, line in enumerate(value.splitlines(), 1) if line.strip()]
    elif suffix in {".docx", ".doc"}:
        word = read_word(data, suffix=suffix, allow_legacy=True)
        rows = list(extract(word))
    elif suffix in IMAGES or suffix == ".pdf":
        if suffix in IMAGES:
            count = 1
        else:
            if not data.startswith(b"%PDF-"):
                raise ValueError("文件内容与 PDF 格式不符。")
            with open_pdf(BytesIO(data)) as pdf:
                count = len(pdf)
            if count > 500:
                raise ValueError("PDF 超过 500 页，请分段导入。")
            try:
                stream = DocumentStream(name="material.pdf", stream=BytesIO(data))
                converted = converter(resource_dir("LAWVERIFY_DOCLING_MODEL_DIR")).convert(stream)
                rows = list(extract(converted.document))
                pages = {locator["page"] for _, _, locator in rows if "page" in locator}
            except (OSError, RuntimeError, ValueError) as error:
                warnings.append(f"未能读取 PDF 文本层，将尝试逐页 OCR（{type(error).__name__}）。")
        for page in range(1, count + 1):
            if page in pages:
                continue
            try:
                items, reason = recognize(data, page)
            except FileNotFoundError:
                if "缺少本地 RapidOCR 模型。" not in warnings:
                    warnings.append("缺少本地 RapidOCR 模型。")
                items, reason = [], "model_unavailable"
            except OcrInputError as error:
                if suffix in IMAGES:
                    warnings.append(str(error))
                items, reason = [], "unreadable"
            except (ValueError, OSError, RuntimeError):
                items, reason = [], "unreadable"
            rows.extend(items)
            if items:
                pages.add(page)
            else:
                gaps.append({"page": page, "reason": reason})
        rows.sort(key=lambda row: row[2].get("page", 0))
        if suffix in IMAGES and gaps and not warnings:
            warnings.append("图片为空白。" if gaps[0]["reason"] == "blank" else
                            "未能识别图片中的文字，可换用清晰图片或手动补录。")
    elif suffix in DOCUMENTS:
        stream = DocumentStream(name=f"material{suffix}", stream=BytesIO(data))
        rows = list(extract(converter().convert(stream, max_file_size=MAX_UPLOAD_BYTES,
                                                max_zip_expanded_size=100 * 1024 * 1024).document))
    else:
        raise ValueError("当前解析器不支持此文件格式。")
    if len(rows) > 20_000 or sum(len(value) for _, value, _ in rows) > 500_000:
        raise ValueError("解析文本超过 20,000 个分段或 500,000 字符，请分段导入。")
    segments = [
        {"id": f"r{index}", "sequence": index, "kind": kind, "text": value, "locator": locator}
        for index, (kind, value, locator) in enumerate(rows, 1)
    ]
    return {
        "segments": segments,
        "coverage": {"pageCount": count, "readablePages": sorted(pages), "gaps": gaps},
        "warnings": warnings,
        "status": "ready" if rows else "needs_input",
    }
