"""将 GLM-OCR 视觉材料及本地原生格式投影到桌面材料分段。"""

import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from retrieval.doclingrag.provenance import verify_digest


TEXT_FORMATS = {".txt", ".md", ".markdown", ".tsv"}
IMAGE_FORMATS = {".png", ".jpg", ".jpeg", ".webp"}
DOCUMENT_FORMATS = {
    ".pdf": "PDF", ".doc": "DOC", ".docx": "DOCX", ".xlsx": "XLSX", ".csv": "CSV",
    ".pptx": "PPTX", ".html": "HTML", ".htm": "HTML", ".epub": "EPUB",
    ".odt": "ODT", ".ods": "ODS", ".odp": "ODP", ".rtf": "RTF",
}
MAX_FILE_BYTES = 100 * 1024**2
MAX_PAGES = 500


@lru_cache(maxsize=4)
def structured_converter(format_name):
    if format_name == "DOCX":
        from retrieval.doclingrag.parsing.engine import make_word_converter
        return make_word_converter()
    from docling.datamodel.base_models import InputFormat
    from retrieval.doclingrag.parsing.engine import make_converter

    return make_converter(4, formats=(InputFormat[format_name],))


def artifact(segments, digest, page_count=None, warnings=(), *, unparsed_regions=()):
    if len(segments) > 20_000 or sum(len(segment["text"]) for segment in segments) > 500_000:
        raise ValueError("解析文本超过 20,000 个分段或 500,000 字符，请分段导入。")
    readable = sorted({segment["locator"]["page"] for segment in segments if "page" in segment["locator"]})
    gaps = [{"page": page, "reason": "未定位到可检索文字"}
            for page in range(1, (page_count or 0) + 1) if page not in readable]
    warnings = list(warnings)
    unparsed_regions = list(unparsed_regions)
    if not segments:
        warnings.append("材料没有可检索文字，可进行补充识别或手工补录。")
    return {"schemaVersion": 1, "sourceSha256": digest, "status": "ready" if segments else "needs_input",
            "segments": segments, "warnings": warnings,
            "unparsedRegions": unparsed_regions, "requiresManualInput": bool(unparsed_regions or not segments),
            "coverage": {"pageCount": page_count or None, "readablePages": readable, "gaps": gaps}}


def segment(sequence, text, locator, **fields):
    return {"id": f"evidence-{sequence}", "sequence": sequence, "kind": "paragraph",
            "text": text, "locator": locator, **fields}


def plain_word_body(source, digest):
    """只接收正文段落能完整表达的 DOCX，其他版式交给原生格式管线。"""
    from .docx import FILE_LIMIT, read_document
    if source.stat().st_size > FILE_LIMIT:
        return None
    report = read_document(source, include_structure=True)
    if report["sha256"] != digest:
        raise ValueError("DOCX 原件已变化。")
    if (not report["blocks"] or report["limitations"] or
            any(row.get("element") != "sectPr" for row in report["structure_inventory"]) or
            any(len(row["segments"]) != 1 or "cell" in row["segments"][0] or
                row["kind"] == "heading" or "list" in row for row in report["blocks"])):
        return None
    rows = [segment(n, row["text"], {"paragraph": row["segments"][0]["body_index"]},
                    label=f"#/texts/{n-1}") for n, row in enumerate(report["blocks"], 1)]
    return artifact(rows, digest)


def parse_material(source, digest, *, supplement=False, progress=None, cloud=True):
    size = source.stat().st_size
    if not 0 < size <= MAX_FILE_BYTES:
        raise ValueError("材料为空或超过 100 MiB。")
    suffix = source.suffix.lower()
    verify_digest(source, digest)
    if progress is not None:
        progress(0, 0, "local")
    if suffix == ".docx":
        parsed = plain_word_body(source, digest)
        if parsed is not None:
            verify_digest(source, digest)
            if progress is not None:
                progress(0, 0, "finalize")
            return parsed
    if suffix in TEXT_FORMATS:
        rows = []
        with source.open(encoding="utf-8-sig") as stream:
            for number, line in enumerate(stream, 1):
                if text := line.strip():
                    rows.append(segment(len(rows) + 1, text, {"paragraph": number}))
                if len(rows) > 20_000:
                    raise ValueError("解析文本超过 20,000 个分段，请分段导入。")
        verify_digest(source, digest)
        if progress is not None:
            progress(0, 0, "finalize")
        return artifact(rows, digest)

    format_name = "IMAGE" if suffix in IMAGE_FORMATS else DOCUMENT_FORMATS.get(suffix)
    if not format_name:
        raise ValueError("当前解析器不支持此文件格式。")

    engine = str(Path(__file__).resolve().parents[1] / "parsing" / "docling-cpu")
    if engine not in sys.path:
        sys.path.insert(1, engine)
    from retrieval.doclingrag.parsing.evidence import extract_conversion

    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    paged = format_name in ("IMAGE", "PDF")

    def conversion_progress(event):
        if event.kind == "page_completed":
            progress(event.completed_pages, event.total_pages, "local")

    def convert():
        converter = structured_converter(format_name)
        if format_name == "DOCX":
            return converter(source, max_file_size=MAX_FILE_BYTES, max_zip_expanded_size=MAX_FILE_BYTES)
        conversion = converter.convert(
            source, raises_on_error=False, max_file_size=MAX_FILE_BYTES, max_num_pages=MAX_PAGES,
            max_zip_expanded_size=MAX_FILE_BYTES, progress_callback=conversion_progress if progress is not None else None,
        )
        return conversion
    pending = []
    if paged:
        from parsing.adapter.cache import parse_cached_visual

        audit = source.parent / ".ocr-v3" / f"{digest}-{uuid4().hex}"
        cached = parse_cached_visual(source, digest, audit, supplement=supplement, cloud=cloud,
                                     max_file_size=MAX_FILE_BYTES, max_pages=MAX_PAGES, progress=progress)
        if progress is not None and cached.audit["cache_hit"]:
            progress(0, 0, "cache")
        result, pending = cached.conversion, cached.pending
    else:
        result = convert()
        if result.status.value not in {"success", "partial_success"}:
            raise ValueError("Docling 无法读取材料")
    if progress is not None:
        progress(0, 0, "finalize")
    entries = extract_conversion(result, source, source.name)
    document = result.document
    items = {item.self_ref: item for item, _ in document.iterate_items(traverse_pictures=True)}
    segments = []
    for entry in entries:
        item_ref = re.search(r"#/(?:texts|tables)/\d+", entry.position)
        item = items.get(item_ref[0]) if item_ref else None
        locator = {}
        pages = entry.pages
        if format_name == "IMAGE" and item is not None:
            pages = tuple(sorted({region.page_no for region in item.prov}))
        if len(pages) == 1 and paged:
            page_number = pages[0]
            locator["page"] = page_number
            page = document.pages.get(page_number)
            if page is not None and item is not None:
                for region in item.prov:
                    if region.page_no == page_number:
                        box = region.bbox.to_top_left_origin(page.size.height).normalized(page.size)
                        left, top, right, bottom = (max(0, min(1, value)) for value in box.as_tuple())
                        if left < right and top < bottom:
                            locator.setdefault("boxes", []).append([left, top, right, bottom])
        elif not paged:
            if format_name in ("DOCX", "DOC") and item_ref and item_ref[0].startswith("#/texts/"):
                locator["paragraph"] = int(item_ref[0].rsplit("/", 1)[1]) + 1
            else:
                locator["paragraph"] = len(segments) + 1
        sequence = len(segments) + 1
        segments.append(segment(sequence, entry.text, locator, label=entry.position))
        if sequence > 20_000:
            raise ValueError("解析文本超过 20,000 个分段，请分段导入。")
    verify_digest(source, digest)
    page_count = max((*document.pages, *(page.page_no for page in result.pages)), default=0) if paged else None
    if format_name == "IMAGE" and not page_count:
        page_count = 1
    warnings = ["部分内容解析失败，请核对原件。"] if result.errors else []
    if pending:
        warnings.append("GLM-OCR 存在待补录区域，已识别内容可检索，可自行选择补录。")
    unparsed = [{"id": f"v3-unparsed-{number}", "status": "unable_to_parse", "text": None,
                 "requiresManualInput": True, "reason": region["reason"],
                 "locator": {"page": region["page"], "boxes": [list(region["bbox"])]}}
                for number, region in enumerate(pending, 1)]
    parsed = artifact(segments, digest, page_count, warnings, unparsed_regions=unparsed)
    if paged:
        from parsing.adapter.document_ocr import POLICY_VERSION

        parsed.update(parserVersion=POLICY_VERSION, parserSupplement=supplement)
    return parsed
