"""GLM-OCR 原件级解析缓存。桌面、建库及单文件入口复用同一私有缓存。"""

from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import errno
import json
import os
from pathlib import Path
from threading import Lock
from time import monotonic, perf_counter, sleep

from .glm_ocr import GlmOcr, write_json
from .document_ocr import POLICY_VERSION, VISUAL_SUFFIXES, digest_file, parse_document


CACHE_VERSION = 2


def cache_root():
    configured = os.environ.get("LOCAL_EVIDENCE_OCR_CACHE_DIR")
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise ValueError("OCR 缓存目录必须为绝对路径")
        return path
    local = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_CACHE_HOME")
    base = Path(local) if local else Path.home() / ".cache"
    return base / "LawVerify" / "ocr-v3-cache"


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


@lru_cache(maxsize=1)
def _parser_fingerprint():
    adapter = Path(__file__).resolve().parent
    modules = sorted(path for path in adapter.iterdir() if path.is_file() and path.suffix in {".py", ".pyc"})
    datamodel = adapter.parent / "docling-cpu" / "docling" / "datamodel"
    files = [*modules, adapter / "_glm_sdk" / "requirements.lock",
             datamodel / "base_models.py", datamodel / "document.py"]
    return sha256(_encoded([(path.name, digest_file(path)) for path in files])).hexdigest()


def cache_profile(path, digest, *, threads, cloud, supplement):
    return {"format": CACHE_VERSION, "policy": POLICY_VERSION, "parser": _parser_fingerprint(),
            "source_sha256": digest, "suffix": path.suffix.lower(), "full_page_ocr": supplement,
            "platform": os.name}


def _private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or path.is_junction() or not path.is_dir():
        raise ValueError("OCR 缓存目录必须是普通目录")
    return path


@contextmanager
def _entry_lock(directory):
    lock = directory / "lock"
    if lock.is_symlink() or lock.is_junction():
        raise ValueError("OCR 缓存锁无效")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(lock, flags, 0o600), "r+b", buffering=0) as stream:
        if os.name == "nt":
            from msvcrt import LK_NBLCK, LK_UNLCK, locking

            def acquire():
                stream.seek(0)
                locking(stream.fileno(), LK_NBLCK, 1)

            def release():
                stream.seek(0)
                locking(stream.fileno(), LK_UNLCK, 1)
        else:
            from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock

            def acquire():
                flock(stream.fileno(), LOCK_EX | LOCK_NB)

            def release():
                flock(stream.fileno(), LOCK_UN)

        deadline = monotonic() + 720
        while True:
            try:
                acquire()
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if monotonic() >= deadline:
                    raise TimeoutError("同一原件的 OCR 解析仍在运行，请稍后重试") from exc
                sleep(.1)
        try:
            yield
        finally:
            release()


def _read_receipt(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError("OCR 缓存回执路径无效")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if (receipt.get("request_id") != path.stem
                or receipt.get("status") not in ("submitted", "success", "unknown", "rejected")
                or not isinstance(receipt.get("page"), int) or not isinstance(receipt.get("crop_sha256"), str)
                or not 1 <= receipt.get("page_count", 0) <= 30
                or not isinstance(receipt.get("bbox"), list) or len(receipt["bbox"]) != 4):
        raise ValueError("OCR 缓存回执损坏，无法确认既往请求状态")
    return receipt


def _receipts(directory, digest):
    records = []
    for path in sorted(directory.glob("*.json"), key=lambda item: (item.stat().st_mtime_ns, item.name)):
        receipt = _read_receipt(path)
        if receipt.get("source_sha256") != digest:
            raise ValueError("OCR 缓存回执损坏，无法确认既往请求状态")
        records.append(receipt)
    return records


class _DocumentClient:
    """中断恢复时先核对同原件、同分段的持久回执。"""

    def __init__(self, directory, digest, records, key):
        self.directory = directory
        self.digest = digest
        self.records = records
        self.key = key
        self.client = None
        self.reused = 0
        self.lock = Lock()
        self.inflight = {}

    @property
    def scan_workers(self):
        # 旧网关没有容量声明，按历史三个槽位保守调度。
        if not self.key or os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") != "1":
            return 4
        from desktop_backend.gateway import gateway_origin
        from desktop_backend.account import NoRedirect
        from urllib.request import Request, build_opener

        try:
            request = Request(gateway_origin() + "/api/ai/status",
                              headers={"Authorization": "Bearer " + self.key})
            with build_opener(NoRedirect()).open(request, timeout=3) as response:
                capacity = json.loads(response.read(65537)).get("maxConcurrentRequestsPerActor")
        except (OSError, ValueError, TypeError, AttributeError):
            return 3
        return min(capacity, 4) if type(capacity) is int and capacity > 0 else 3

    def request_document(self, crop, *, expected_pages, source_sha256, authorized):
        if not authorized or source_sha256 != self.digest:
            raise PermissionError("当前原件区域未授权云解析")
        crop_hash = sha256(crop.data).hexdigest()
        identity = (crop.page, expected_pages, crop.bbox, crop_hash)
        with self.lock:
            matches = [record for record in self.records if record["page"] == crop.page and record["page_count"] == expected_pages
                       and tuple(record["bbox"]) == crop.bbox and record["crop_sha256"] == crop_hash]
            if matches:
                receipt = next((record for record in reversed(matches) if record["status"] == "success"), matches[-1])
                self.reused += 1
                if receipt["status"] == "submitted":
                    return {**receipt, "status": "unknown", "seconds": 0, "cost_usd": None}
                return receipt
            if not self.key:
                return {"request_id": None, "status": "missing_api_key", "seconds": 0, "cost_usd": None}
            future = self.inflight.get(identity)
            owner = future is None
            if owner:
                if self.client is None:
                    self.client = GlmOcr(self.key, self.directory, timeout=180)
                future = self.inflight[identity] = Future()
            else:
                self.reused += 1
            client = self.client
        # 不同分段可并行；同一分段（包括重复的边缘补识）等待已有回执，防止重复收费。
        if not owner:
            return future.result()
        try:
            receipt = client.request_document(crop, source_sha256=source_sha256, authorized=True,
                                              expected_pages=expected_pages)
            with self.lock:
                if receipt["status"] != "not_sent":
                    self.records.append(receipt)
            future.set_result(receipt)
            return receipt
        except BaseException as error:
            future.set_exception(error)
            raise
        finally:
            with self.lock:
                del self.inflight[identity]


def _conversion_payload(conversion):
    # 下游仅依赖文档结构、转换状态及逐页原始文字框。保留实际文字行供表格子行核验，
    # 不保存阶段预测张量或页面位图等运行期对象。
    return {"status": conversion.status.value, "errors": [error.model_dump(mode="json") for error in conversion.errors],
            "document": conversion.document.export_to_dict(),
            "pages": [{"page_no": page.page_no, "size": page.size.model_dump(mode="json") if page.size else None,
                       "parsed_page": ({**page.parsed_page.model_dump(mode="json", include={"dimension", "textline_cells"}),
                                        "char_cells": [], "word_cells": []} if page.parsed_page else None)}
                      for page in conversion.pages]}


def _restore_conversion(payload, path):
    from docling.datamodel.document import ConversionAssets

    conversion = ConversionAssets.model_validate(payload)
    document = conversion.document
    if document.origin is not None and document.origin.filename != path.name:
        previous = document.origin.filename
        if document.name == Path(previous).stem:
            document.name = path.stem
        document.origin.filename = path.name
        document.origin.uri = None
    if document.origin is None:
        document.name = path.stem
    return conversion


def _load_entry(path, profile):
    if path.is_symlink() or path.is_junction():
        raise ValueError("OCR 缓存结果路径无效")
    if not path.exists():
        return None
    try:
        wrapper = json.loads(path.read_text(encoding="utf-8"))
        payload = wrapper["payload"]
        if payload["profile"] == profile and wrapper["sha256"] == sha256(_encoded(payload)).hexdigest():
            return payload
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def _commit(path, payload):
    data = _encoded({"payload": payload, "sha256": sha256(_encoded(payload)).hexdigest()})
    temporary = path.with_suffix(".tmp")
    with temporary.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def _usage(records):
    return {"sdk_attempts": len(records), "known_cost_usd": sum(row.get("cost_usd") or 0 for row in records),
            "missing_usage": sum(row.get("cost_usd") is None for row in records),
            "request_ids": [row["request_id"] for row in records]}


@dataclass
class CachedVisual:
    conversion: object
    status: str
    pending: list[dict]
    regions: dict
    audit: dict


def _gateway_charges():
    from document_review.task_flow import current
    from desktop_backend.task_cost import ocr_charges

    flow = current()
    if flow is None or flow.audit is None:
        return {}
    return ocr_charges(flow.audit.path)


def _refunded_regions(records, charges):
    return {row["request_id"] for row in records
            if row["status"] != "success" and charges.get(row.get("gateway_request_id")) == "refunded"
            and row["request_id"] == "hybrid-" + row["gateway_request_id"].replace("-", "")}


def _recover_receipts(root, requests, digest, records, charges):
    """升级后只找本案已派发的原始回执，当前解析器重新校验分段并生成转换结果。"""
    from uuid import UUID
    from desktop_backend.files import directory, is_digest

    missing = {"hybrid-" + UUID(rid).hex: rid for rid, state in charges.items() if state != "refunded"}
    for row in records:
        missing.pop(row["request_id"], None)
    if not missing:
        return
    for prefix in root.iterdir():
        if len(prefix.name) != 2 or not is_digest(prefix.name + "0" * 62):
            continue
        for profile in directory(prefix).iterdir():
            if not is_digest(profile.name) or not profile.name.startswith(prefix.name):
                continue
            prior = directory(profile) / "requests"
            if prior == requests or not prior.is_dir():
                continue
            for path in directory(prior).glob("hybrid-*.json"):
                if path.stem not in missing:
                    continue
                row = _read_receipt(path)
                if row.get("gateway_request_id") != missing[path.stem]:
                    raise ValueError("OCR 缓存回执与账务请求不符")
                if row.get("source_sha256") == digest:
                    write_json(requests / path.name, row)
                    records.append(row)
                del missing[path.stem]
            if not missing:
                return


def parse_cached_visual(path: Path, digest: str, audit: Path, *, threads=4,
                        cloud=True, supplement=False, max_file_size=100 * 1024**2, max_pages=500, progress=None):
    """缓存读取不要求联网；未命中时仅在获准且有凭据的情况下提交。"""
    started = perf_counter()
    gateway = os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") == "1"
    credential = os.environ.get("LAWVERIFY_CLOUD_TOKEN" if gateway else "ZAI_API_KEY")
    if (path.suffix.lower() not in VISUAL_SUFFIXES or not 0 < path.stat().st_size <= max_file_size
            or digest_file(path) != digest):
        raise ValueError("原件格式、大小或哈希无效")
    profile = cache_profile(path, digest, threads=threads, cloud=cloud, supplement=supplement)
    key = sha256(_encoded(profile)).hexdigest()
    root = _private_directory(cache_root())
    directory = _private_directory(_private_directory(root / key[:2]) / key)
    with _entry_lock(directory):
        requests = _private_directory(directory / "requests")
        before = _receipts(requests, digest)
        prior_ids = {row["request_id"] for row in before}
        charges = _gateway_charges() if gateway and cloud and credential else {}
        refunded = _refunded_regions(before, charges)
        entry = directory / "entry.json"
        payload = _load_entry(entry, profile)
        hit = payload is not None
        if hit:
            if not 1 <= payload["result"]["page_count"] <= max_pages:
                raise ValueError("缓存原件页数超限")
            # 缺失回执意味着无法安全确定既往计费状态，禁止盲目重新发送。
            if not {row["request_id"] for row in payload["regions"]["requests"] if row.get("request_id")} <= prior_ids:
                raise ValueError("缓存请求回执缺失")
            if cloud and credential and any(row["status"] == "not_sent" or row.get("request_id") in refunded
                                            for row in payload["regions"]["requests"]):
                # 仅重新处理未派发或已确认退款的分段，保留其他回执。
                hit = False
            try:
                conversion = _restore_conversion(payload["conversion"], path)
                pending = payload["pending"]
            except (ValueError, KeyError, TypeError):
                hit = False
        client = None
        if hit:
            audit.mkdir(parents=True, exist_ok=False)
            write_json(audit / "regions.json", payload["regions"])
            write_json(audit / "result.json", payload["result"])
        else:
            if not cloud:
                raise ValueError("没有可复用的解析结果，请授权整份材料进行在线解析。")
            if not credential:
                raise ValueError("请登录 LawVerify 后使用 GLM-OCR 解析。")
            if charges:
                _recover_receipts(root, requests, digest, before, charges)
                prior_ids.update(row["request_id"] for row in before)
            reusable = [row for row in before if row["request_id"] not in refunded]
            client = _DocumentClient(requests, digest, reusable, credential)
            conversion, pending, regions, result = parse_document(path, digest, client, max_pages=max_pages,
                                                                    supplement=supplement, progress=progress)
            audit.mkdir(parents=True, exist_ok=False)
            write_json(audit / "regions.json", regions)
            write_json(audit / "result.json", result)
            pending = json.loads(_encoded(pending))
            payload = {"profile": profile, "conversion": _conversion_payload(conversion), "pending": pending,
                       "result": result, "regions": regions}
            if not 1 <= payload["result"]["page_count"] <= max_pages:
                raise ValueError("原件物理页数超限")
            conversion = _restore_conversion(payload["conversion"], path)
            _commit(entry, payload)
        if digest_file(path) != digest:
            raise ValueError("原件在解析期间发生变化")
        write_json(audit / "pending-regions.json", pending)
        after = _receipts(requests, digest)
        new = [row for row in after if row["request_id"] not in prior_ids]
        audit_record = {"cache_hit": hit, "cache_key": key, "policy_version": POLICY_VERSION,
                        "source_sha256": digest, "elapsed_seconds": perf_counter() - started,
                        "receipt_directory": str(requests), "new_usage": _usage(new), "all_usage": _usage(after),
                        "reused_regions": len([row for row in payload["regions"]["requests"] if row.get("request_id")]) if hit
                        else client.reused if client else 0}
        write_json(audit / "cache.json", audit_record)
        return CachedVisual(conversion, payload["result"]["status"], pending, payload["regions"], audit_record)
