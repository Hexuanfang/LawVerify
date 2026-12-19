"""已冻结的混合 V3 解析流程，供单文件、桌面及建库入口共同使用。"""

from dataclasses import asdict
from hashlib import file_digest
import os
from pathlib import Path
from time import perf_counter

from .glm_ocr import GlmOcr, VisualSource, crop_image, nonblank, response_blocks, write_json
from .hybrid import LocalRereader, resolve_document
from .hybrid_regions import FULL_PAGE, Issue, local_pages, box
from .quality import POLICY_VERSION, classify, inspect, plan_regions

VISUAL_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}


def digest_file(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def capture_conversion(result, digest: str, seconds: float = 0):
    """沿用冻结测试的原始文字框与 Docling 节点采集口径。"""
    started = perf_counter()
    document = result.document
    markdown = document.export_to_markdown(traverse_pictures=True)
    payload = document.export_to_dict()
    for page in payload.get("pages", {}).values():
        page.pop("image", None)
    for picture in payload.get("pictures", []):
        picture.pop("image", None)
    lines = {}
    for page in result.pages:
        cells = []
        if page.size and page.size.width > 0 and page.size.height > 0:
            for cell in page.cells:
                bounds = cell.rect.to_bounding_box().to_top_left_origin(page.size.height)
                cells.append({"text": cell.text, "from_ocr": cell.from_ocr,
                              "bbox": [bounds.l / page.size.width, bounds.t / page.size.height,
                                       bounds.r / page.size.width, bounds.b / page.size.height]})
        lines[str(page.page_no)] = cells
    return {"sha256": digest, "status": result.status.value, "seconds": seconds,
            "capture_seconds": seconds + perf_counter() - started,
            "document": payload, "lines": lines,
            "reading_order": [node.self_ref for node, _ in document.iterate_items(traverse_pictures=True)],
            "errors": [error.model_dump(mode="json") for error in result.errors],
            "confidence": result.confidence.model_dump(mode="json")}, markdown


def run_regions(path: Path, local: dict, *, client=None, audit: Path | None = None, max_pages: int = 500,
                cloud=True):
    started = perf_counter()
    digest = local["sha256"]
    result = {"sha256": digest, "policy_version": POLICY_VERSION, "status": "submitted",
              "pages": [], "requests": []}
    if audit is not None:
        write_json(audit, result)
    with VisualSource(path, digest) as source:
        if not 1 <= source.page_count <= max_pages:
            raise ValueError("原件物理页数超限")
        pages = local_pages(local, source.page_count, ["raster_unknown"] * source.page_count)
        for page in pages:
            page.media = source.media(page.number, page.lines)
            kind = classify(page)
            image = source.render(page.number)
            blank = not page.lines and not page.blocks and not nonblank(image)
            issues = inspect(page, kind, not blank)
            if local["status"] != "success":
                issues.append(Issue("local_conversion_failed", page.number, FULL_PAGE, "本地转换未完全成功"))
            if str(page.number) not in local.get("document", {}).get("pages", {}):
                issues.append(Issue("page_coverage", page.number, FULL_PAGE, "本地物理页缺失"))
            regions = [] if blank and not issues else plan_regions(page, kind, issues)
            result["pages"].append({"number": page.number, "type": asdict(kind), "blank": blank,
                                    "issues": [asdict(issue) for issue in issues],
                                    "regions": [asdict(region) for region in regions]})
            for region in regions:
                request = {"region": asdict(region), "status": "missing_api_key" if cloud else "cloud_disabled"}
                if cloud and client is not None:
                    try:
                        crop = crop_image(image, region)
                        receipt = client.request(crop, source_sha256=digest, authorized=True)
                        request.update(request_id=receipt["request_id"], status=receipt["status"],
                                       cost_usd=receipt["cost_usd"], seconds=receipt["seconds"],
                                       http_status=receipt.get("http_status"))
                        if receipt["status"] == "success":
                            try:
                                invalid_blocks, image_regions = [], []
                                blocks = response_blocks(receipt["response"], crop, receipt["request_id"],
                                                         invalid_blocks=invalid_blocks, image_regions=image_regions)
                                request.update(blocks=[asdict(block) for block in blocks], image_regions=image_regions)
                                if invalid_blocks:
                                    request.update(status="partial_response", invalid_blocks=invalid_blocks)
                            except (ValueError, TypeError, KeyError) as exc:
                                request.update(status="invalid_response", error=str(exc))
                    except (ValueError, OSError) as exc:
                        request.update(status="error", error=str(exc))
                result["requests"].append(request)
                if audit is not None:
                    write_json(audit, result)
    result.update(status="completed", seconds=perf_counter() - started)
    if audit is not None:
        write_json(audit, result)
    return result


def parse_visual(path: Path, digest: str, conversion, audit: Path, *, threads=4, seconds=0,
                 cloud=True, client=None, rereader=None):
    """调用已授权的 V3；请求缺失或失败按原规则进入人工复核。每次有独立回执目录。"""
    if path.suffix.lower() not in VISUAL_SUFFIXES or digest_file(path) != digest:
        raise ValueError("原件格式或哈希无效")
    audit.mkdir(parents=True, exist_ok=False)
    if cloud and client is None and (key := os.environ.get("ZAI_API_KEY")):
        client = GlmOcr(key, audit / "requests")
    local, markdown = capture_conversion(conversion, digest, seconds)
    regions = run_regions(path, local, client=client if cloud else None, audit=audit / "regions.json", cloud=cloud)
    # 只在计划存在时初始化复识引擎，数字正文无云候选不增加模型加载。
    if rereader is None and any(r["status"] in ("success", "partial_response") for r in regions["requests"]):
        rereader = LocalRereader(threads)
    result = resolve_document(path, digest, local, markdown, regions, rereader)
    if digest_file(path) != digest:
        raise ValueError("原件在解析期间发生变化")
    record = asdict(result)
    record.update(sha256=digest, policy_version=POLICY_VERSION,
                  local_seconds=local["seconds"], region_seconds=regions["seconds"],
                  page_count=len(regions["pages"]))
    write_json(audit / "result.json", record)
    return result, regions


def pending_regions(result, regions):
    """以物理页和区域投影待核状态，候选文本独立保存在解析审计中。"""
    pending = {}

    def add(page, bounds, reason):
        key = (page, box(bounds))
        pending.setdefault(key, []).append(reason)

    for record in result.requests_needing_review:
        target = record["region"]
        add(target["page"], target["bbox"], record["status"])
    for decision in result.decisions:
        if decision.state == "needs_review" or decision.observations.get("pending_fields"):
            add(decision.page, decision.bbox, decision.reason)
    for issue in result.post_issues:
        if issue["status"] == "issue":
            add(issue["page"], issue["bbox"], issue["detail"])
    if result.status == "needs_review" and not pending:
        for page in regions["pages"]:
            if not page["blank"]:
                add(page["number"], FULL_PAGE, "解析未完全成功")
    return [{"page": page, "bbox": bounds, "reason": "；".join(dict.fromkeys(reasons))}
            for (page, bounds), reasons in pending.items()]


def project_conversion(conversion, result, regions, pending=()):
    """投影 V3 的全部解析内容，待补录区域独立记录，不过滤原文。"""
    changed = any(decision.state in ("replace_region", "add_region", "rebuild_table", "reorder_page")
                  for decision in result.decisions)
    if not changed:
        return conversion

    from docling_core.types.doc import (BoundingBox, CoordOrigin, DocItemLabel, DoclingDocument,
                                        ProvenanceItem, Size, TableCell, TableData)

    original = conversion.document
    document = DoclingDocument(name=original.name, origin=original.origin)
    for page in regions["pages"]:
        number = page["number"]
        size = original.pages[number].size if number in original.pages else Size(width=1, height=1)
        document.add_page(number, size)
    original_items = {item.self_ref: item for item, _ in original.iterate_items(traverse_pictures=True)}
    for block in result.blocks:
        size = document.pages[block.page].size
        left, top, right, bottom = block.bbox
        provenance = ProvenanceItem(page_no=block.page, charspan=(0, len(block.text)),
                                    bbox=BoundingBox(l=left * size.width, t=top * size.height,
                                                     r=right * size.width, b=bottom * size.height,
                                                     coord_origin=CoordOrigin.TOPLEFT))
        if block.grid:
            cells = [TableCell(row_span=cell.rowspan, col_span=cell.colspan,
                               start_row_offset_idx=cell.row, end_row_offset_idx=cell.row + cell.rowspan,
                               start_col_offset_idx=cell.col, end_col_offset_idx=cell.col + cell.colspan,
                               text=cell.text, column_header=cell.header) for cell in block.grid.cells]
            document.add_table(TableData(num_rows=block.grid.rows, num_cols=block.grid.cols, table_cells=cells),
                               prov=provenance)
        elif block.text.strip():
            old = original_items.get(block.ref.split("/prov/")[0])
            label = DocItemLabel.FORMULA if block.kind == "formula" else DocItemLabel.TEXT
            if old is not None and old.label in (DocItemLabel.TITLE, DocItemLabel.SECTION_HEADER):
                label = old.label
            document.add_text(label, block.text, prov=provenance)
    return conversion.model_copy(update={"document": document})
