"""整文件 GLM-OCR，使用原件物理页和现有文档结构类型。"""

from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import asdict, dataclass, replace
from difflib import SequenceMatcher
from hashlib import file_digest, sha256
from io import BytesIO
from itertools import chain
from pathlib import Path
from time import perf_counter
import re
import unicodedata

from PIL import Image, ImageOps
import numpy as np
import pypdfium2 as pdfium

from .glm_ocr import Crop, MAX_IMAGE_PIXELS, response_blocks
from .hybrid_regions import Block, FULL_PAGE, coverage, normalized


POLICY_VERSION = "glm-document-v1"
VISUAL_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
MAX_PDF_BYTES = 12 * 1024**2
MAX_IMAGE_BYTES = 9_900_000
IMAGE_COMPRESS_BYTES = 2 * 1024**2
MAX_CHUNK_PAGES = 30
SCAN_CHUNK_PAGES = 10
SCAN_CHUNK_BYTES = 6 * 1024**2
SCAN_IMAGE_TARGET_BYTES = 3 * 1024**2 // 2
SCAN_PARALLEL_REQUESTS = 4
EDGE_PARALLEL_REQUESTS = 1
_HEADER = re.compile(r"日期|时间|编号|流水号|摘要|项目|借方|贷方|收入|支出|余额|金额|单价|数量|名称|序号|规格|单位|账户|收款|付款|date|description|debit|credit|balance|qty|amount|price", re.I)


def digest_file(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _encode_image(image, original=None):
    image = image.convert("RGB")
    if original is None:
        output = BytesIO()
        image.save(output, "PNG")
        original = output.getvalue(), "image/png"
    if len(original[0]) <= IMAGE_COMPRESS_BYTES:
        return original
    for quality in (95, 85, 75):
        output = BytesIO()
        image.save(output, "JPEG", quality=quality, subsampling=0)
        if len(original[0]) <= MAX_IMAGE_BYTES and len(original[0]) <= output.tell():
            return original
        if output.tell() <= MAX_IMAGE_BYTES:
            return output.getvalue(), "image/jpeg"
    raise ValueError("图像编码超过云端文件大小限制")


def image_chunk(path):
    return _prepare_image(path)[0]


def _prepare_image(path):
    with Image.open(path) as source:
        if source.format not in ("JPEG", "PNG", "WEBP") or source.width * source.height > MAX_IMAGE_PIXELS:
            raise ValueError("原件图像格式或像素超限")
        image = ImageOps.exif_transpose(source)
        width, height = image.size
        if source.format in ("JPEG", "PNG") and source.getexif().get(274, 1) == 1 and path.stat().st_size <= MAX_IMAGE_BYTES:
            data = path.read_bytes()
            mime = "image/jpeg" if source.format == "JPEG" else "image/png"
            if len(data) > IMAGE_COMPRESS_BYTES:
                transparent = (source.format == "PNG" and ("A" in image.getbands() or "transparency" in image.info)
                               and image.convert("RGBA").getchannel("A").getextrema()[0] < 255)
                if not transparent:
                    data, mime = _encode_image(image, (data, mime))
        else:
            data, mime = _encode_image(image)
        return Crop(1, FULL_PAGE, data, mime, width, height), image.convert("RGB")


def _pdf_image(pdf, index, size):
    page = pdf[index]
    try:
        scale = min(3.0, (MAX_IMAGE_PIXELS / (size[0] * size[1])) ** .5)
        bitmap = page.render(scale=scale)
        try:
            image = bitmap.to_pil().convert("RGB")
            data, mime = _encode_image(image)
        finally:
            bitmap.close()
    finally:
        page.close()
    return Crop(index + 1, FULL_PAGE, data, mime, *size), [size]


@dataclass
class EdgeRegion:
    page: int
    bbox: tuple
    image: Image.Image
    content_top: int
    content_height: int


@dataclass
class ChatRegion:
    page: int
    bbox: tuple
    avatar_bbox: tuple
    chat_side: str
    message_top: float


def _edge_regions(image, page, blocks):
    """检测布局结果上下边缘之外仍可见的连续印刷行，避免漏掉页眉和页脚。"""
    if not blocks:
        return []
    thumb = image.convert("L")
    thumb.thumbnail((650, 900))
    pixels = np.asarray(thumb)
    h, w = pixels.shape
    if h < 20 or w < 20:
        return []
    top = max(0, int((min(block.bbox[1] for block in blocks) - .012) * h))
    bottom = min(h, int((max(block.bbox[3] for block in blocks) + .012) * h))
    dark = pixels < 165
    regions = []
    for start, end in ((0, top), (bottom, h)):
        if end - start < 4:
            continue
        active = np.flatnonzero(dark[start:end].sum(axis=1) >= max(4, int(w * .015))) + start
        if len(active) < 3:
            continue
        groups = np.split(active, np.flatnonzero(np.diff(active) > max(3, int(h * .015))) + 1)
        for group in groups:
            if len(group) < 3:
                continue
            y1, y2 = int(group[0]), int(group[-1]) + 1
            columns = np.flatnonzero(dark[y1:y2].any(axis=0))
            if len(columns) < max(10, int(w * .08)):
                continue
            x1, x2 = int(columns[0]), int(columns[-1]) + 1
            iw, ih = image.size
            l = max(0, int((x1 / w - .015) * iw))
            r = min(iw, int((x2 / w + .015) * iw) + 1)
            t = max(0, int((y1 / h - .012) * ih))
            b = min(ih, int((y2 / h + .012) * ih) + 1)
            target = image.crop((l, t, r, b)).convert("RGB")
            padded_height = max(target.height, (target.width + 3) // 4)
            padding = (padded_height - target.height) // 2
            padded = Image.new("RGB", (target.width, padded_height), "white")
            padded.paste(target, (0, padding))
            regions.append(EdgeRegion(page, (l / iw, t / ih, r / iw, b / ih), padded, padding, target.height))
    return regions


def _render_for_check(pdf, page_number):
    page = pdf[page_number - 1]
    try:
        w, h = page.get_size()
        bitmap = page.render(scale=min(3.0, 2400 / max(w, h)))
        try:
            # RGB 位图的 PIL 解码已独立持有像素，避免再复制整页。
            image = bitmap.to_pil()
            return image if bitmap.mode in ("RGB", "BGR") else image.convert("RGB")
        finally:
            bitmap.close()
    finally:
        page.close()


def _chat_regions(image, page, blocks):
    """依据头像区域与相邻消息的位置建立关系，图像内容用占位符表达。"""
    if not any(re.search(r"\b\d{1,2}:\d{2}\b", b.text) and .25 < (b.bbox[0]+b.bbox[2])/2 < .75 for b in blocks):
        return []
    thumb = image.copy().convert("RGB")
    thumb.thumbnail((650, 900))
    pixels = np.asarray(thumb)
    h, w = pixels.shape[:2]
    colored = (pixels.max(axis=2) - pixels.min(axis=2) >= 25) & (pixels.min(axis=2) < 220)
    iw, ih = image.size
    found = []
    for side, l, r in (("left", 0, int(w*.125)), ("right", int(w*.875), w)):
        active = np.flatnonzero(colored[:, l:r].sum(axis=1) >= max(6, int(w*.025)))
        for group in np.split(active, np.flatnonzero(np.diff(active) > max(2, int(h*.008)))+1):
            if not len(group) or not .02*h <= group[-1]-group[0]+1 <= .13*h:
                continue
            avatar_top, avatar_end = group[0]/h, (group[-1]+1)/h
            messages = [b for b in blocks if b.kind == "text" and b.bbox[2]-b.bbox[0] > .12
                        and abs(b.bbox[1]-avatar_top) < .045
                        and ((b.bbox[0] < .35) if side == "left" else (b.bbox[2] > .55))]
            if not messages:
                continue
            message = min(messages, key=lambda b: abs(b.bbox[1]-avatar_top))
            top = max(0, int((min(avatar_top,message.bbox[1])-.035)*ih))
            end = min(ih, int((max(avatar_end,message.bbox[3])+.035)*ih))
            x1 = 0 if side == "left" else max(0, int((message.bbox[0]-.035)*iw))
            x2 = iw if side == "right" else min(iw, int((message.bbox[2]+.035)*iw))
            avatar = (l/w, avatar_top, r/w, avatar_end)
            found.append(ChatRegion(page, (x1/iw, top/ih, x2/iw, end/ih), avatar, side, message.bbox[1]))
    # 需要左右消息均有视觉证据，避免把其他带时间的表单误认为对话。
    if {region.chat_side for region in found} != {"left", "right"}:
        return []
    found.sort(key=lambda region: region.message_top)
    for index, region in enumerate(found):
        l, t, r, b = region.bbox
        end = found[index + 1].bbox[1] if index + 1 < len(found) else min(1., b + .08)
        timestamps = [block.bbox[1] for block in blocks
                      if region.message_top < block.bbox[1] < end and re.search(r"\b\d{1,2}:\d{2}\b", block.text)
                      and .25 < (block.bbox[0]+block.bbox[2])/2 < .75]
        region.bbox = (l, t, r, max(b, min([end, *timestamps])))
    return found


def _edge_pdf(regions):
    images = [region.image for region in regions]
    buffer = BytesIO()
    # 去掉动态时间，确保中断恢复时同一裁剪分段产生相同的回执键。
    images[0].save(buffer, "PDF", save_all=True, append_images=images[1:], creationDate=None, modDate=None,
                   title=None, quality=95, subsampling=0)
    return buffer.getvalue()


def _map_edge(block, region):
    l, t, r, b = block.bbox
    top = max(0., (t * region.image.height - region.content_top) / region.content_height)
    bottom = min(1., (b * region.image.height - region.content_top) / region.content_height)
    if top >= bottom:
        return None
    x1, y1, x2, y2 = region.bbox
    return replace(block, page=region.page, bbox=(x1 + l * (x2 - x1), y1 + top * (y2 - y1),
                                                 x1 + r * (x2 - x1), y1 + bottom * (y2 - y1)), source="glm-edge")


def _recognition_failure(receipt):
    status = receipt["status"]
    if receipt.get("failure_reason"):
        return receipt["failure_reason"]
    if status == "rejected":
        code = receipt.get("http_status")
        return "云端拒绝了识别请求" + (f"（HTTP {code}）" if isinstance(code, int) else "")
    return {
        "not_sent": "识别请求未发出，请检查账号权限和积分预算",
        "unknown": "未收到完整回执，云端识别结果尚无法确认",
        "missing_api_key": "缺少云端识别凭据，请重新登录",
        "success": "云端解析结果的页数或页面信息与原件不符",
    }.get(status, "云端未完成识别")


def _append_edges(client, digest, regions, page_blocks, receipts, raw_blocks, add_pending, *, workers=1):
    def chunks():
        for start in range(0, len(regions), MAX_CHUNK_PAGES):
            group = regions[start:start + MAX_CHUNK_PAGES]
            data = _edge_pdf(group)
            if len(data) > MAX_PDF_BYTES:
                yield None, group
            else:
                yield Crop(group[0].page, FULL_PAGE, data, "application/pdf", *group[0].image.size), group

    for chunk, group, receipt in _request_chunks(chunks(), client, digest, workers=workers):
        expected = len(group)
        if chunk is None:
            for region in group:
                add_pending(region.page, region.bbox, "未覆盖文字区域超过补识大小限制")
            continue
        status, request_id = receipt["status"], receipt.get("request_id")
        receipts.append({"page": chunk.page, "page_count": expected, "request_id": request_id, "status": status,
                         "regions": [{"page": region.page, "bbox": region.bbox} for region in group]})
        response = receipt.get("response") or {}
        details, info = response.get("layout_details"), response.get("data_info") or {}
        dimensions = info.get("pages")
        complete = (status == "success" and info.get("num_pages") == expected and isinstance(details, list)
                    and len(details) == expected and isinstance(dimensions, list) and len(dimensions) == expected)
        for offset, region in enumerate(group):
            try:
                if not complete:
                    add_pending(region.page, region.bbox, "边缘文字补识失败，" + _recognition_failure(receipt))
                    continue
                page_response = {"data_info": {"num_pages": 1, "pages": [dimensions[offset]]},
                                 "layout_details": [details[offset]]}
                blocks = response_blocks(page_response, Crop(region.page, FULL_PAGE, b"", "image/png", *region.image.size),
                                         request_id)
                mapped = [value for block in blocks if (value := _map_edge(block, region)) is not None]
                if not mapped:
                    add_pending(region.page, region.bbox, "边缘补识区域未返回文字")
                    continue
                raw_blocks.extend(asdict(block) for block in mapped)
                existing = page_blocks[region.page]
                for block in mapped:
                    if any(coverage(block.bbox, current.bbox) >= .85 for current in existing):
                        continue
                    # 补识只填入原有块外的边缘文字，原始正文及表格顺序保持。
                    index = next((i for i, current in enumerate(existing) if current.bbox[1] > block.bbox[1]), len(existing))
                    existing.insert(index, block)
            except (ValueError, KeyError, TypeError, IndexError, ZeroDivisionError):
                add_pending(region.page, region.bbox, "布局之外的可见文字区域未完成补识")


def _pdf_chunk(pdf, sizes, start, end):
    with pdfium.PdfDocument.new() as chunk:
        chunk.import_pages(pdf, list(range(start, end)))
        buffer = BytesIO()
        chunk.save(buffer)
    if buffer.tell() <= MAX_PDF_BYTES:
        yield Crop(start + 1, FULL_PAGE, buffer.getvalue(), "application/pdf", *sizes[start]), sizes[start:end]
    elif end - start == 1:
        yield _pdf_image(pdf, start, sizes[start])
    else:
        middle = (start + end) // 2
        yield from _pdf_chunk(pdf, sizes, start, middle)
        yield from _pdf_chunk(pdf, sizes, middle, end)


def _is_scan_pdf(pdf):
    """只有整份均为无文字层的图像页才使用扫描压缩。"""
    from pypdfium2 import raw

    for index in range(len(pdf)):
        page = pdf[index]
        try:
            text = page.get_textpage()
            try:
                if text.count_chars():
                    return False
            finally:
                text.close()
            kinds = {obj.type for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT, raw.FPDF_PAGEOBJ_IMAGE])}
            if raw.FPDF_PAGEOBJ_TEXT in kinds or raw.FPDF_PAGEOBJ_IMAGE not in kinds:
                return False
        finally:
            page.close()
    return True


def _save_scan_pdf(document):
    output = BytesIO()
    document.save(output)
    data = output.getvalue()
    # 仅规范化新文档的元数据，保持对象长度和交叉引用偏移不变。
    first_stream = data.find(b"stream")
    if first_stream != -1:
        header = re.sub(rb"(/CreationDate\(D:)\d{14}[+-]\d{2}'\d{2}'(\))",
                        rb"\g<1>20000101000000+00'00'\2", data[:first_stream], count=1)
        data = header + data[first_stream:]
    trailer = data.rfind(b"\ntrailer")
    if trailer != -1:
        # PDFium 每次保存会生成不同的文档 ID。同源分段须有稳定的回执哈希。
        identity = sha256(data[:trailer]).hexdigest()[:32].upper().encode("ascii")
        suffix = re.sub(rb"(/ID\s*\[\s*<)[0-9A-Fa-f]{32}(>\s*<)[0-9A-Fa-f]{32}(>\s*\])",
                        lambda match: match[1] + identity + match[2] + identity + match[3], data[trailer:])
        data = data[:trailer] + suffix
    return data


def _scan_image_jpeg(image):
    try:
        width, height = image.get_px_size()
        if not 0 < width * height <= MAX_IMAGE_PIXELS:
            return None
        original_size = len(image.get_data())
        if original_size <= SCAN_IMAGE_TARGET_BYTES:
            return None
        # 保留扫描图片实际像素，避免整页固定 DPI 栅格化后损失嵌入截图中的细字。
        bitmap = image.get_bitmap()
        raster = bitmap.to_pil()
        if raster.mode not in ("RGB", "L"):
            return None
        # 在合理的上传体积内优先保留更高的 JPEG 质量，尽量保留小字识别所需细节。
        for quality in (100, 98, 95):
            output = BytesIO()
            raster.save(output, "JPEG", quality=quality, subsampling=0)
            if output.tell() <= SCAN_IMAGE_TARGET_BYTES:
                break
        if output.tell() >= original_size:
            return None
        rendered = image.get_bitmap(render=True)
        visible = rendered.to_pil()
        if "A" in visible.getbands() and visible.getchannel("A").getextrema()[0] < 255:
            return None
        return output.getvalue()
    except (pdfium.PdfiumError, OSError, ValueError):
        return None


def _scan_page(pdf, index):
    from pypdfium2 import raw

    with pdfium.PdfDocument.new() as copied:
        copied.import_pages(pdf, [index])
        page = copied[0]
        try:
            changed = False
            for image in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=1):
                data = _scan_image_jpeg(image)
                if data is not None:
                    # 只替换图像内容；原图矩阵、页面裁剪、旋转及其他图形继续使用原 PDF 定义。
                    image.load_jpeg(BytesIO(data), pages=[page], inline=True)
                    changed = True
            if changed:
                page.gen_content()
        except (pdfium.PdfiumError, OSError, ValueError):
            with pdfium.PdfDocument.new() as original:
                original.import_pages(pdf, [index])
                return _save_scan_pdf(original)
        finally:
            page.close()
        if changed:
            # 再导入一次只带走当前页仍引用的对象，避免旧图像流被保留在输出文件中。
            with pdfium.PdfDocument.new() as cleaned:
                cleaned.import_pages(copied, [0])
                return _save_scan_pdf(cleaned)
        return _save_scan_pdf(copied)


def _scan_chunk(pdf, sizes, start, pages):
    end = start + len(pages)
    with pdfium.PdfDocument.new() as document:
        for page in pages:
            with pdfium.PdfDocument(page) as source:
                document.import_pages(source, [0])
        data = _save_scan_pdf(document)
    if len(data) <= MAX_PDF_BYTES:
        yield Crop(start + 1, FULL_PAGE, data, "application/pdf", *sizes[start]), sizes[start:end]
    elif len(pages) == 1:
        yield from _pdf_chunk(pdf, sizes, start, end)
    else:
        middle = len(pages) // 2
        yield from _scan_chunk(pdf, sizes, start, pages[:middle])
        yield from _scan_chunk(pdf, sizes, start + middle, pages[middle:])


def _scan_chunks(pdf, sizes, limit):
    start, byte_count = 0, 0
    pages = []
    for index in range(len(sizes)):
        data = _scan_page(pdf, index)
        if pages and (len(pages) >= limit or byte_count + len(data) > SCAN_CHUNK_BYTES):
            yield from _scan_chunk(pdf, sizes, start, pages)
            start, byte_count, pages = index, 0, []
        pages.append(data)
        byte_count += len(data)
    if pages:
        yield from _scan_chunk(pdf, sizes, start, pages)


def _request_chunks(chunks, client, digest, *, workers):
    def request(chunk, items):
        if chunk is not None:
            return client.request_document(chunk, expected_pages=len(items), source_sha256=digest, authorized=True)
        return None

    if workers == 1:
        for chunk, items in chunks:
            yield chunk, items, request(chunk, items)
        return

    chunks = iter(chunks)
    pending = deque()
    with ThreadPoolExecutor(max_workers=workers) as executor:
        def fill():
            # 已返回但等待原页序合并的批次也占用有界缓冲，避免预先载入整份 PDF。
            while (len(pending) < workers * 2
                   and sum(not future.done() for _, _, future in pending) < workers):
                item = next(chunks, None)
                if item is None:
                    return
                chunk, items = item
                # 每个线程独立继承本次作业的授权、预算和审计上下文。
                pending.append((chunk, items, executor.submit(copy_context().run, request, chunk, items)))

        fill()
        while pending:
            # 任一网络请求完成就可递补下一批，业务回执按输入顺序交付。
            while not pending[0][2].done():
                active = [future for _, _, future in pending if not future.done()]
                if active:
                    wait(active, return_when=FIRST_COMPLETED)
                fill()
            chunk, items, future = pending.popleft()
            receipt = future.result()
            fill()
            yield chunk, items, receipt


def _headers(grid):
    if any(cell.header for cell in grid.cells):
        return grid
    first = [cell for cell in grid.cells if cell.row == 0 and _HEADER.search(cell.text)]
    if len(first) < 2:
        return grid
    depth = max(cell.rowspan for cell in first)
    return replace(grid, cells=tuple(replace(cell, header=True) if cell.row < depth else cell for cell in grid.cells))


def _plain_text(text):
    text = re.sub(r"^<div\s+align=[\"'](?:left|right|center)[\"']>\s*(.*?)\s*</div>$", r"\1", text,
                  flags=re.S | re.I).strip()
    return text.lstrip("# ").strip() if text.startswith("#") else text


_PAGE_LABEL = re.compile(r"(?:第\s*(\d+)\s*页(?:\s*共\s*(\d+)\s*页)?|page\s*(\d+)(?:\s*of\s*(\d+))?)\s*$", re.I)


def _literal_key(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _suppress_duplicate_margins(page_blocks, chat_pages=()):
    """仅省略已知页面编号及可精确确认的重复边缘原文；未知内容继续输出。"""
    seen = set()
    removed = []
    for page, blocks in page_blocks.items():
        if page in chat_pages:
            continue
        body = [_literal_key(_plain_text(block.text)) for block in blocks
                if block.kind == "text" and block.bbox[3] > .13 and block.bbox[1] < .88]
        retained = []
        for block in blocks:
            if block.kind != "text" or (block.bbox[3] > .13 and block.bbox[1] < .88):
                retained.append(block)
                continue
            text = unicodedata.normalize("NFKC", _plain_text(block.text))
            label = _PAGE_LABEL.search(text)
            if label:
                printed, total = label.groups()[:2] if label.group(1) else label.groups()[2:]
                if int(printed) == page and (not total or int(total) == len(page_blocks)):
                    text = text[:label.start()].strip()
            key = _literal_key(text)
            region = "top" if block.bbox[3] <= .13 else "bottom"
            identity = (region, key)
            reason = ("物理页码已有明确定位" if not key and label else
                      "与当前页正文完全重复" if key and key in body else
                      "与此前页边原文完全重复" if key and identity in seen else None)
            if reason and len(blocks) > 1:
                removed.append({"page": page, "bbox": list(block.bbox), "text": block.text, "reason": reason})
            else:
                retained.append(block)
                if key:
                    seen.add(identity)
        if retained:
            page_blocks[page] = retained
    return removed


def _native_text(pdf, page_number, blocks):
    """可见且有空间对应的 PDF 原生文字优先保留，扫描隐藏文字层不用于覆盖云结果。"""
    from pypdfium2 import raw

    page = pdf[page_number - 1]
    try:
        if page.get_rotation() != 0:
            return blocks, False
        modes = [raw.FPDFTextObj_GetTextRenderMode(obj) for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT])]
        if not modes or any(mode in (raw.FPDF_TEXTRENDERMODE_INVISIBLE, raw.FPDF_TEXTRENDERMODE_CLIP,
                                     raw.FPDF_TEXTRENDERMODE_UNKNOWN) for mode in modes):
            return blocks, False
        textpage = page.get_textpage()
        try:
            full = normalized(textpage.get_text_bounded())
            if len(full) < 10:
                return blocks, False
            left, bottom, right, top = page.get_bbox()
            width, height = right - left, top - bottom
            projected = []
            for block in blocks:
                if block.kind != "text":
                    projected.append(block)
                    continue
                x1, y1, x2, y2 = block.bbox
                literal = textpage.get_text_bounded(left + x1 * width, top - y2 * height,
                                                     left + x2 * width, top - y1 * height).strip()
                cloud_text, local_text = normalized(_plain_text(block.text)), normalized(literal)
                if (local_text and cloud_text and max(len(local_text), len(cloud_text)) <= 8000
                        and SequenceMatcher(None, cloud_text, local_text, autojunk=False).ratio() >= .92):
                    projected.append(replace(block, text=literal, source="native-pdf-text"))
                else:
                    projected.append(block)
            present = Counter(normalized("".join(block.text for block in projected)))
            absent = sum((Counter(full) - present).values())
            return projected, absent > max(2, len(full) * .02)
        finally:
            textpage.close()
    finally:
        page.close()


def _append_page(document, page, size, blocks, chat_regions=()):
    from docling_core.types.doc import BoundingBox, CoordOrigin, DocItemLabel, ProvenanceItem, TableCell, TableData
    from docling_core.types.doc.common.meta import BaseMeta

    chat_regions = sorted(chat_regions, key=lambda region: region.message_top)

    for block in blocks:
        l, t, r, b = block.bbox
        provenance = ProvenanceItem(page_no=page, charspan=(0, len(block.text)),
                                    bbox=BoundingBox(l=l * size[0], t=t * size[1], r=r * size[0], b=b * size[1],
                                                     coord_origin=CoordOrigin.TOPLEFT))
        if block.grid:
            grid = block.grid
            cells = [TableCell(row_span=cell.rowspan, col_span=cell.colspan, start_row_offset_idx=cell.row,
                               end_row_offset_idx=cell.row + cell.rowspan, start_col_offset_idx=cell.col,
                               end_col_offset_idx=cell.col + cell.colspan, text=cell.text, column_header=cell.header)
                     for cell in grid.cells]
            document.add_table(TableData(num_rows=grid.rows, num_cols=grid.cols, table_cells=cells), prov=provenance)
        else:
            text = block.text
            if not text:
                continue
            provenance.charspan = (0, len(text))
            matches = [(i, region) for i, region in enumerate(chat_regions, 1) if coverage(block.bbox, region.bbox) >= .85]
            meta = None
            if matches and not (re.search(r"\b\d{1,2}:\d{2}\b", text) and .25 < (block.bbox[0]+block.bbox[2])/2 < .75):
                i, region = min(matches, key=lambda row: abs(row[1].message_top-block.bbox[1]))
                identity = block.source == "chat-avatar"
                meta = BaseMeta(lawverify__chat_side=region.chat_side, lawverify__chat_group=i,
                                lawverify__identity_candidate=identity)
            item = document.add_text(DocItemLabel.FORMULA if block.kind == "formula" else DocItemLabel.TEXT, text,
                                     prov=provenance)
            if meta is not None:
                item.meta = meta


def parse_document(path: Path, digest, client, *, max_pages=500, supplement=False, progress=None):
    """按序提交原件或有界 PDF 分段，使用回执中的实际页框构建结构。"""
    from docling_core.types.doc import DoclingDocument, Size
    from docling.datamodel.base_models import ConversionStatus
    from docling.datamodel.document import ConversionAssets

    started = perf_counter()
    pending, receipts, raw_blocks, edge_regions, chat_regions = [], [], [], [], []
    page_blocks = {}
    document = DoclingDocument(name=path.stem)

    def add_pending(page, bounds, reason):
        value = {"page": page, "bbox": list(bounds), "reason": reason}
        if value not in pending:
            pending.append(value)

    def parse_chunks(sizes, chunks, pdf=None, source_image=None, *, parallel=False):
        if not 1 <= len(sizes) <= max_pages:
            raise ValueError("原件物理页数超限")
        for number, (width, height) in enumerate(sizes, 1):
            if not 0 < width < 1e7 or not 0 < height < 1e7:
                raise ValueError("原件页面尺寸无效")
            document.add_page(number, Size(width=width, height=height))
            page_blocks[number] = []
        if progress:
            progress(0, len(sizes), "regions")
        workers = 1
        if parallel:
            # 以实际分段为准。小文件也可能因字节上限拆批，单批无需查询并发容量。
            chunks = iter(chunks)
            first = next(chunks)
            chunks = chain((first,), chunks)
            if len(first[1]) < len(sizes):
                workers = min(SCAN_PARALLEL_REQUESTS, getattr(client, "scan_workers", SCAN_PARALLEL_REQUESTS))
        # PDFium 只在调用线程使用。扫描件的独立像素检查与下一页渲染重叠。
        if parallel:
            with ThreadPoolExecutor(max_workers=1) as pixels:
                parse_pages(sizes, chunks, pdf, source_image, workers, pixels)
        else:
            parse_pages(sizes, chunks, pdf, source_image, 1, None)

    def parse_pages(sizes, chunks, pdf, source_image, workers, pixels):
        checks = deque()

        def inspect(image, number, blocks):
            return _edge_regions(image, number, blocks), _chat_regions(image, number, blocks)

        def collect():
            number, future = checks.popleft()
            try:
                edges, chats = future.result()
                edge_regions.extend(edges)
                chat_regions.extend(chats)
            except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError):
                add_pending(number, FULL_PAGE, "云端页面布局或坐标无法核验")

        for chunk, part_sizes, receipt in _request_chunks(chunks, client, digest, workers=workers):
            count = len(part_sizes)
            status = receipt["status"]
            request_id = receipt.get("request_id")
            receipts.append({"page": chunk.page, "page_count": count, "request_id": request_id, "status": status})
            response = receipt.get("response") or {}
            details = response.get("layout_details")
            info = response.get("data_info") or {}
            dimensions = info.get("pages")
            complete = (status == "success" and info.get("num_pages") == count and isinstance(details, list)
                        and len(details) == count and isinstance(dimensions, list) and len(dimensions) == count)
            for offset, size in enumerate(part_sizes):
                number = chunk.page + offset
                if len(checks) == 2:
                    collect()
                if not complete:
                    add_pending(number, FULL_PAGE, _recognition_failure(receipt))
                    continue
                invalid = []
                try:
                    page_response = {"data_info": {"num_pages": 1, "pages": [dimensions[offset]]}, "layout_details": [details[offset]]}
                    blocks = response_blocks(page_response, Crop(number, FULL_PAGE, b"", chunk.mime, *size), request_id,
                                             invalid_blocks=invalid)
                    raw_blocks.extend(asdict(block) for block in blocks)
                    if pdf is not None:
                        blocks, missing_native = _native_text(pdf, number, blocks)
                        if missing_native:
                            add_pending(number, FULL_PAGE, "PDF 可见原生文字层与识别结果存在未覆盖内容")
                    page_blocks[number] = blocks
                    for block in invalid:
                        add_pending(number, block["bbox"], block["reason"])
                    if not blocks:
                        add_pending(number, FULL_PAGE, "本页未返回可检索文字")
                    elif pdf is not None or source_image is not None:
                        image = _render_for_check(pdf, number) if pdf is not None else source_image
                        if pixels is not None:
                            checks.append((number, pixels.submit(inspect, image, number, blocks)))
                        else:
                            edge_regions.extend(_edge_regions(image, number, blocks))
                            chat_regions.extend(_chat_regions(image, number, blocks))
                except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError):
                    add_pending(number, FULL_PAGE, "云端页面布局或坐标无法核验")
            while checks:
                collect()
            if progress:
                progress(chunk.page + count - 1, len(sizes), "regions")

    parallel_scan = False
    if path.suffix.lower() == ".pdf":
        with pdfium.PdfDocument(path) as pdf:
            if not 1 <= len(pdf) <= max_pages:
                raise ValueError("原件物理页数超限")
            sizes = [pdf.get_page_size(i) for i in range(len(pdf))]
            scanned = _is_scan_pdf(pdf)
            # 网关每账号最多六个分析任务，普通扫描主识别预留两个名额。
            parallel_scan = scanned and not supplement
            if scanned:
                chunks = _scan_chunks(pdf, sizes, 1 if supplement else SCAN_CHUNK_PAGES)
            elif not supplement and len(sizes) <= MAX_CHUNK_PAGES and path.stat().st_size <= MAX_PDF_BYTES:
                chunks = [(Crop(1, FULL_PAGE, path.read_bytes(), "application/pdf", *sizes[0]), sizes)]
            else:
                limit = 1 if supplement else MAX_CHUNK_PAGES
                chunks = (chunk for start in range(0, len(sizes), limit)
                          for chunk in _pdf_chunk(pdf, sizes, start, min(len(sizes), start + limit)))
            parse_chunks(sizes, chunks, pdf=pdf, parallel=parallel_scan)
    else:
        chunk, source_image = _prepare_image(path)
        sizes = [(chunk.width, chunk.height)]
        parse_chunks(sizes, [(chunk, sizes)], source_image=source_image)
    chat_pages = {region.page for region in chat_regions}
    if edge_regions:
        if progress:
            progress(0, 0, "regions")
        _append_edges(client, digest, edge_regions, page_blocks, receipts, raw_blocks, add_pending,
                      workers=EDGE_PARALLEL_REQUESTS if parallel_scan else 1)
        if progress:
            progress(len(sizes), len(sizes), "regions")
    avatar_replacements = []
    for i, region in enumerate(chat_regions, 1):
        blocks = page_blocks[region.page]
        # 仅替换确实落在头像内部的识别片段；相邻姓名和正文全部保留。
        original = [block for block in blocks if block.kind == "text" and coverage(block.bbox, region.avatar_bbox) >= .85]
        blocks[:] = [block for block in blocks if block not in original]
        blocks.append(Block(region.page, region.avatar_bbox, f"chat/avatar/{i}", "text", "[头像]", -1, source="chat-avatar"))
        avatar_replacements.append({"page": region.page, "bbox": region.avatar_bbox, "side": region.chat_side,
                                    "raw_text": [block.text for block in original]})
    for page in chat_pages:
        page_blocks[page].sort(key=lambda block: (block.bbox[1], block.bbox[0]))
    suppressed = _suppress_duplicate_margins(page_blocks, chat_pages)
    final_blocks = []
    for number, size in enumerate(sizes, 1):
        blocks = [replace(block, grid=_headers(block.grid)) if block.grid else
                  replace(block, text=_plain_text(block.text)) for block in page_blocks[number]]
        final_blocks.extend(block for block in blocks if block.text or block.grid)
        _append_page(document, number, size, blocks,
                     [region for region in chat_regions if region.page == number])
    status = "needs_review" if pending else "success"
    regions = {"policy_version": POLICY_VERSION, "sha256": digest, "pages": [{"number": i} for i in range(1, len(sizes) + 1)],
               "requests": receipts, "status": "completed", "seconds": perf_counter() - started}
    result = {"policy_version": POLICY_VERSION, "sha256": digest, "status": status, "page_count": len(sizes),
              "markdown": "\n\n".join(block.markdown() for block in final_blocks),
              "blocks": [asdict(block) for block in final_blocks], "raw_blocks": raw_blocks,
              "suppressed_margins": suppressed, "avatar_replacements": avatar_replacements, "local_seconds": 0,
              "region_seconds": regions["seconds"], "seconds": 0}
    conversion = ConversionAssets(status=ConversionStatus.PARTIAL_SUCCESS if pending else ConversionStatus.SUCCESS, document=document)
    return conversion, pending, regions, result
