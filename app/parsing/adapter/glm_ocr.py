"""GLM-OCR 区域请求及可逆坐标映射，固定使用已验证的 SDK 0.2.3。"""

import base64
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4
from urllib.error import HTTPError
from urllib.request import Request, build_opener


from .hybrid_regions import Block, Box, box, parse_table

ENDPOINT = "https://api.z.ai/api/paas/v4/"
MODEL = "glm-ocr"
PRICE_PER_TOKEN = .03 / 1_000_000
MAX_IMAGE_PIXELS = 24_000_000
_BEFORE_SEND_REASONS = {
    "CASE_QUOTE_UNAVAILABLE": "无法获取本次识别的积分报价",
    "CASE_BALANCE_INSUFFICIENT": "账户积分不足",
    "CASE_BUDGET_EXCEEDED": "本次识别将超出案卷积分预算",
    "CASE_BUDGET_ACCOUNT_MISMATCH": "当前账号与案卷预算绑定的账号不一致",
    "CASE_BUDGET_CHANGED": "案卷积分预算已变更",
    "CASE_RUN_CLOSED": "当前案卷任务已结束",
    "MODEL_REQUEST_UNCONFIRMED": "先前请求的扣费状态尚未确认",
}


@dataclass(frozen=True)
class Crop:
    page: int
    bbox: Box
    data: bytes
    mime: str
    width: int
    height: int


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

    def _gateway_request(self, file, request_id, expected_pages, *, before_send):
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
        from desktop_backend.task_cost import paid_request
        with paid_request("document_parse", str(request_id), before_send=before_send, settle_interrupted=True) as review_id:
            if review_id:
                request.add_header("X-Ai-Review-Run-Id", review_id)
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
            submitted = False

            def mark_submitted():
                nonlocal submitted
                write_json(target, record)
                submitted = True

            start = time.perf_counter()
            try:
                file = f"data:{crop.mime};base64,{encoded}"
                if self.gateway:
                    record["gateway_request_id"] = str(nonce)
                    response = self._gateway_request(file, nonce, expected_pages, before_send=mark_submitted)
                else:
                    mark_submitted()
                    with self.client_type(api_key=self.api_key, base_url=ENDPOINT, timeout=self.timeout, max_retries=0) as client:
                        response = client.layout_parsing.create(model=MODEL, file=file, request_id=request_id,
                                                                return_crop_images=False, need_layout_visualization=False)
                    response = response.model_dump(mode="json")
                record.update(status="success", http_status=200, response=response)
            except Exception as exc:
                if not submitted:
                    # 预算、权限或报价检查失败时，尚未进入 OCR 传输层。
                    reason = getattr(exc, "reason", None)
                    detail = _BEFORE_SEND_REASONS.get(reason) if isinstance(reason, str) else None
                    return {"request_id": None, "status": "not_sent", "error": type(exc).__name__,
                            "failure_reason": detail,
                            "seconds": time.perf_counter() - start, "cost_usd": None}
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
                    try:
                        if self.gateway:
                            from desktop_backend.gateway import GatewayHTTPError
                            # 仅提取网关已知错误的固定提示，不向材料传递原始响应。
                            record["failure_reason"] = GatewayHTTPError.from_response(exc, nonce).detail
                    finally:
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
