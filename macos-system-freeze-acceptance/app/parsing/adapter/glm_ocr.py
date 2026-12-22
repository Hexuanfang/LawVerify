"""GLM-OCR 区域请求及可逆坐标映射，固定使用已验证的 SDK 0.2.3。"""

import base64
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import os
from math import ceil, floor
from pathlib import Path
import sys
import time
from uuid import uuid4
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from PIL import Image, ImageOps
import pypdfium2 as pdfium

from .hybrid_regions import Block, Box, Region, box, parse_table

ENDPOINT = "https://api.z.ai/api/paas/v4/"
MODEL = "glm-ocr"
PRICE_PER_TOKEN = .03 / 1_000_000
MAX_IMAGE_PIXELS = 24_000_000


@dataclass(frozen=True)
class Crop:
    page: int
    bbox: Box
    data: bytes
    mime: str
    width: int
    height: int


class VisualSource:
    def __init__(self, path: Path, expected_sha256: str):
        if sha256(path.read_bytes()).hexdigest() != expected_sha256:
            raise ValueError("原件哈希不一致")
        self.path = path
        self.sha256 = expected_sha256
        self.pdf = None
        if path.suffix.lower() == ".pdf":
            self.pdf = pdfium.PdfDocument(path)
            self.page_count = len(self.pdf)
        else:
            self.page_count = 1

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.pdf is not None:
            self.pdf.close()

    def media(self, page_number: int, lines) -> str:
        if self.pdf is None:
            return "raster_unknown"
        page = self.pdf[page_number - 1]
        try:
            textpage = page.get_textpage()
            try:
                chars = textpage.count_chars()
            finally:
                textpage.close()
        finally:
            page.close()
        if chars < 10 or (lines and sum(line.from_ocr for line in lines) / len(lines) >= .85):
            return "scan"
        return "native_text"

    def render(self, page_number: int) -> Image.Image:
        if not 1 <= page_number <= self.page_count:
            raise ValueError("物理页越界")
        if self.pdf is not None:
            page = self.pdf[page_number - 1]
            try:
                w, h = page.get_size()
                scale = min(3.0, (MAX_IMAGE_PIXELS / (w * h)) ** .5)
                bitmap = page.render(scale=scale)
                try:
                    return bitmap.to_pil().convert("RGB")
                finally:
                    bitmap.close()
            finally:
                page.close()
        with Image.open(self.path) as source:
            if source.format not in ("JPEG", "PNG", "WEBP") or source.width * source.height > MAX_IMAGE_PIXELS:
                raise ValueError("原件图像格式或像素超限")
            return ImageOps.exif_transpose(source).convert("RGB")


def nonblank(image: Image.Image) -> bool:
    thumb = image.convert("L")
    thumb.thumbnail((512, 512))
    histogram = thumb.histogram()
    # 保守阈值，浅色内容或版面不明仍需由文字层检查。
    return sum(histogram[:245]) >= max(3, thumb.width * thumb.height * .0002)


def crop_image(image: Image.Image, region: Region) -> Crop:
    w, h = image.size
    l, t, r, b = region.bbox
    pixels = (max(0, floor(l * w)), max(0, floor(t * h)), min(w, ceil(r * w)), min(h, ceil(b * h)))
    clipped = image.crop(pixels)
    # 真实的小区域可能小于云端可接收图像尺寸（实测 66×68 PNG 返回 1214）。
    # 仅重采样授权区域，保持其原件坐标和内容范围。
    if min(clipped.size) < 128:
        scale = min(256 / min(clipped.size), (MAX_IMAGE_PIXELS / (clipped.width * clipped.height)) ** .5)
        clipped = clipped.resize((max(1, round(clipped.width * scale)), max(1, round(clipped.height * scale))),
                                 Image.Resampling.BICUBIC)
    output = BytesIO()
    clipped.save(output, format="PNG")
    mime = "image/png"
    # 含扫描噪声的 PNG 可能比相同尺寸的高质量 JPEG 大数倍，拉长上传时间。
    # 不降采样，保留细字、原始裁剪范围与所有坐标变换。
    if output.tell() > 550_000:
        output = BytesIO()
        try:
            clipped.save(output, format="JPEG", quality=96, subsampling=0, optimize=True)
        except OSError:
            # 高噪声图像可能耗尽 JPEG 优化编码器的输出缓冲区。
            output = BytesIO()
            clipped.save(output, format="JPEG", quality=96, subsampling=0)
        mime = "image/jpeg"
    if output.tell() > 9_900_000:
        raise ValueError("裁剪图超过服务文件大小限制")
    bounds = (pixels[0] / w, pixels[1] / h, pixels[2] / w, pixels[3] / h)
    return Crop(region.page, bounds, output.getvalue(), mime, clipped.width, clipped.height)


def response_blocks(response: dict, crop: Crop, request_id: str, *, coordinate_mode: str = "pixel",
                    invalid_blocks: list[dict] | None = None, image_regions: list[dict] | None = None) -> list[Block]:
    info = response.get("data_info") or {}
    details = response.get("layout_details")
    if info.get("num_pages") != 1 or len(info.get("pages", [])) != 1 or not isinstance(details, list) or len(details) != 1:
        raise ValueError("响应页数与单区域请求不一致")
    size = info["pages"][0]
    w, h = size["width"], size["height"]
    if not isinstance(w, (int, float)) or not isinstance(h, (int, float)) or w <= 0 or h <= 0:
        raise ValueError("无效的响应图像尺寸")
    if abs(w / h - crop.width / crop.height) / (crop.width / crop.height) > .02:
        raise ValueError("响应图像比例发生不可解释的变化")
    if coordinate_mode not in ("pixel", "normalized"):
        raise ValueError("未校准的坐标模式")
    if coordinate_mode == "pixel" and details[0] and not any(max(item["bbox_2d"]) > 1 for item in details[0]):
        raise ValueError("响应坐标与已校准的像素模式不符")
    result, seen = [], set()
    for item in details[0]:
        index = item["index"]
        if not isinstance(index, int) or index in seen or index < 0:
            raise ValueError("布局块编号不唯一")
        seen.add(index)
        if item.get("width") != w or item.get("height") != h:
            raise ValueError("布局块尺寸与响应页不一致")
        coords = item["bbox_2d"]
        b = box(tuple(value / (w if i % 2 == 0 else h) for i, value in enumerate(coords)) if coordinate_mode == "pixel" else coords)
        l, t, r, bottom = crop.bbox
        bounds = box((l + b[0] * (r - l), t + b[1] * (bottom - t),
                      l + b[2] * (r - l), t + b[3] * (bottom - t)))
        label, content = item["label"], item.get("content") or ""
        if not isinstance(content, str) or len(content) > 2_000_000:
            raise ValueError("布局块内容超限或无效")
        if label == "image":
            if image_regions is not None:image_regions.append({"page":crop.page,"bbox":bounds,"index":index})
            continue
        if not content.strip():
            continue
        try:
            grid = parse_table(content) if label == "table" else None
        except ValueError as exc:
            if invalid_blocks is None:raise
            invalid_blocks.append({"page":crop.page,"bbox":bounds,"index":index,"label":label,"reason":str(exc)})
            continue
        if label not in ("table", "text", "formula"):
            raise ValueError("未知布局类型")
        if label == "text":
            # 标题的 Markdown 语法不属于原件文字。
            content = content.lstrip("# ").strip() if content.startswith("#") else content.strip()
        result.append(Block(crop.page, bounds, f"glm/{request_id}/{index}", label,
                            grid.text() if grid else content, index, grid, "glm"))
    return sorted(result, key=lambda block: block.order)


def write_json(path: Path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


class GlmOcr:
    def __init__(self, api_key: str, output: Path, *, timeout: int = 90):
        self.gateway = os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") == "1"
        if not self.gateway:
            sdk = Path(__file__).resolve().parent / "_glm_sdk"
            if not sdk.is_dir():
                raise ImportError("固定的 GLM-OCR SDK 不存在")
            if str(sdk) not in sys.path:
                sys.path.insert(0, str(sdk))
            import zai
            from zai import ZaiClient
            if zai.__version__ != "0.2.3" or not Path(zai.__file__).resolve().is_relative_to(sdk):
                raise ValueError("GLM-OCR SDK 版本与固定的 V3 不一致")
            self.client_type = ZaiClient
        self.api_key = api_key
        self.output = output
        self.timeout = timeout
        output.mkdir(parents=True, exist_ok=True)

    def _gateway_request(self, file, request_id, expected_pages=None):
        from desktop_backend.account import NoRedirect
        from desktop_backend.gateway import gateway_origin

        endpoint = "document-parsing" if expected_pages is not None else "layout-parsing"
        payload = {"file": file}
        if expected_pages is not None:
            payload["expectedPages"] = expected_pages
        request = Request(gateway_origin() + "/api/ai/ocr/" + endpoint,
                          json.dumps(payload).encode("utf-8"),
                          {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json",
                           "X-Ai-Request-Id": str(request_id)}, method="POST")
        with build_opener(NoRedirect()).open(request, timeout=self.timeout) as response:
            data = response.read(8_000_001)
        if len(data) > 8_000_000:
            raise ValueError("云端区域识别响应过大")
        return json.loads(data)

    def request(self, crop: Crop, *, source_sha256: str, authorized: bool) -> dict:
        return self._submit(crop, source_sha256=source_sha256, authorized=authorized)

    def request_document(self, crop: Crop, *, expected_pages: int, source_sha256: str, authorized: bool) -> dict:
        if not 1 <= expected_pages <= 30:
            raise ValueError("云端识别分段页数无效")
        return self._submit(crop, source_sha256=source_sha256, authorized=authorized, expected_pages=expected_pages)

    def _submit(self, crop: Crop, *, source_sha256: str, authorized: bool, expected_pages=None) -> dict:
        if not authorized:
            raise PermissionError("当前原件未授权云解析")
        encoded = base64.b64encode(crop.data).decode("ascii")
        for attempt in range(3):
            nonce = uuid4()
            request_id = "hybrid-" + nonce.hex
            target = self.output / f"{request_id}.json"
            record = {"request_id": request_id, "status": "submitted", "source_sha256": source_sha256,
                      "page": crop.page, "bbox": crop.bbox, "width": crop.width, "height": crop.height,
                      "crop_sha256": sha256(crop.data).hexdigest(), "bytes": len(crop.data), "mime": crop.mime}
            if expected_pages is not None:
                record["page_count"] = expected_pages
            write_json(target, record)
            start = time.perf_counter()
            try:
                file = f"data:{crop.mime};base64,{encoded}"
                if self.gateway:
                    record["gateway_request_id"] = str(nonce)
                    response = self._gateway_request(file, nonce, expected_pages)
                else:
                    with self.client_type(api_key=self.api_key, base_url=ENDPOINT, timeout=self.timeout, max_retries=0) as client:
                        response = client.layout_parsing.create(model=MODEL, file=file, request_id=request_id,
                                                                return_crop_images=False, need_layout_visualization=False)
                    response = response.model_dump(mode="json")
                record.update(status="success", http_status=200, response=response)
            except Exception as exc:
                # SDK 的明确 HTTP 拒绝可以记录；网络状态不明时避免重复收费请求。
                status = exc.code if isinstance(exc, HTTPError) else getattr(exc, "status_code", None)
                response = getattr(exc, "response", None)
                record.update(status="rejected" if status else "unknown", http_status=status, error=type(exc).__name__)
                if response is not None:
                    try:
                        record["response"] = response.json()
                    except ValueError:
                        pass
                if isinstance(exc, HTTPError):
                    exc.close()
            record["seconds"] = time.perf_counter() - start
            usage = record.get("response", {}).get("usage") or {}
            counts = [usage.get(key) for key in ("prompt_tokens", "completion_tokens")]
            record["cost_usd"] = sum(counts) * PRICE_PER_TOKEN if all(isinstance(v, int) and v >= 0 for v in counts) else None
            write_json(target, record)
            code = str((record.get("response", {}).get("error") or {}).get("code", ""))
            if self.gateway or code != "1302" or attempt == 2:
                return record
            time.sleep(2 ** (attempt + 1))
        raise AssertionError("unreachable")
