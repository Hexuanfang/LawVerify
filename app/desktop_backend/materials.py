import math
import os
import subprocess
import sys
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from queue import Empty, Queue
from threading import Thread
from time import monotonic

from .files import MAX_FILE, MAX_MESSAGE, STAGED, RequestError, encode, read_file, read_object
from .runtime import ENTRY, ROOT, collect_progress, python_module


class MaterialParser:
    """每个材料服务独占一个可重启的解析进程。"""
    def __init__(self):
        self.process = None
        self.staging = None
        self.messages = None

    def start(self, staging):
        self.close()
        env = os.environ.copy()
        if env.get("LAWVERIFY_DESKTOP_GATEWAY") != "1":
            env.pop("LAWVERIFY_CLOUD_TOKEN", None)
        env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        self.process = subprocess.Popen(
            [sys.executable, "-I", "-B", "-u", "-c", ENTRY, "desktop_backend.parse_worker", str(staging.resolve())],
            cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.staging, self.messages = staging, Queue()
        Thread(target=self.read, args=(self.process.stdout, self.messages), daemon=True).start()

    @staticmethod
    def read(stream, messages):
        try:
            while line := stream.readline(MAX_MESSAGE + 1):
                if len(line) > MAX_MESSAGE or not line.endswith(b"\n"):
                    break
                messages.put(line)
        except (OSError, ValueError):
            pass
        finally:
            messages.put(None)

    def parse(self, staging, name, digest, supplement, cancelled, progress, *, cloud=False):
        if cancelled.is_set():
            raise RequestError("本机任务已取消。")
        if self.process is None or self.process.poll() is not None or self.staging != staging:
            self.start(staging)
        try:
            self.process.stdin.write(encode({"file": name, "sha256": digest, "supplement": supplement, "cloud": cloud}) + b"\n")
            self.process.stdin.flush()
            deadline = monotonic() + 720
            while not cancelled.is_set() and monotonic() < deadline:
                try:
                    line = self.messages.get(timeout=0.1)
                except Empty:
                    continue
                if line is None:
                    raise RequestError("本机解析进程已退出，请重试。")
                value = read_object(line)
                if "progress" in value:
                    event = value["progress"]
                    if (not isinstance(event, list) or len(event) != 3
                            or any(type(n) is not int for n in event[:2])
                            or not 0 <= event[0] <= event[1] <= 500
                            or event[2] not in ("local", "regions", "cache", "finalize")):
                        raise RequestError("本机解析进度无效，请重试。")
                    progress(*event)
                elif isinstance(value.get("result"), dict):
                    return value["result"]
                else:
                    raise RequestError(value["error"] if isinstance(value.get("error"), str) else "本机解析回执无效。")
            raise RequestError("本机任务已取消或超时。")
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.close()
            if isinstance(error, RequestError):
                raise
            raise RequestError("本机解析回执无效或进程已退出，请重试。") from error

    def close(self):
        process, self.process = self.process, None
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdin.close()
            process.stdout.close()


def render_pdf(data, page):
    import pypdfium2 as pdfium

    if type(page) is not int or page < 1 or not data.startswith(b"%PDF-"):
        raise RequestError("PDF 页码或格式无效。")
    try:
        with pdfium.PdfDocument(data) as document:
            count = len(document)
            if page > count:
                raise RequestError("PDF 页码超出范围。")
            with closing(document[page - 1]) as source:
                width, height = source.get_size()
                if min(width, height) <= 0 or not math.isfinite(width * height):
                    raise ValueError("invalid page bounds")
                scale = min(2.0, 1920 / max(width, height))
                with closing(source.render(scale=scale)) as bitmap, BytesIO() as output:
                    bitmap.to_pil().convert("RGB").save(output, format="JPEG", quality=90)
                    return {"count": count, "image": b64encode(output.getvalue()).decode("ascii")}
    except pdfium.PdfiumError:
        raise RequestError("无法预览此 PDF，可下载原件查看。") from None


def valid_location(location, count, *, require_page=False):
    if not isinstance(location, dict):
        return False
    page, paragraph = location.get("page", 0), location.get("paragraph", 0)
    if (type(page) is not int or not int(require_page) <= page <= (count or 500)
            or type(paragraph) is not int or paragraph < 0):
        return False
    boxes = location.get("boxes", [])
    if not isinstance(boxes, list):
        return False
    if "box" in location:
        boxes = [*boxes, location["box"]]
    return all(page >= 1 and isinstance(box, list) and len(box) == 4
               and all(type(value) in (int, float) for value in box)
               and 0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1 for box in boxes)


def valid_artifact(artifact, metadata):
    if (not isinstance(artifact, dict) or type(artifact.get("schemaVersion")) is not int
            or artifact["schemaVersion"] != 1 or any(type(artifact.get(key)) is not type(value)
            or artifact.get(key) != value for key, value in metadata.items())):
        return False
    segments = artifact.get("segments")
    if (not isinstance(segments, list) or len(segments) > 20_000
            or artifact.get("status") != ("ready" if segments else "needs_input")):
        return False
    coverage = artifact.get("coverage")
    if not isinstance(coverage, dict):
        return False
    count = coverage.get("pageCount")
    readable, gaps = coverage.get("readablePages", []), coverage.get("gaps", [])
    if (not isinstance(readable, list) or not isinstance(gaps, list)
            or any(type(page) is not int for page in readable)
            or any(not isinstance(gap, dict) or type(gap.get("page")) is not int
                   or not isinstance(gap.get("reason"), str) or not gap["reason"].strip() for gap in gaps)):
        return False
    if count is not None:
        if type(count) is not int or not 1 <= count <= 500 or len(readable) + len(gaps) != count:
            return False
        pages = readable + [gap["page"] for gap in gaps]
        if sorted(pages) != list(range(1, count + 1)):
            return False
    seen = set()
    actual_pages = set()
    text_size = 0
    for index, segment in enumerate(segments, 1):
        if not isinstance(segment, dict):
            return False
        identity, location = segment.get("id"), segment.get("locator")
        if (type(segment.get("sequence")) is not int or segment["sequence"] != index
                or not isinstance(identity, str) or not identity.strip() or identity in seen
                or not isinstance(segment.get("text"), str) or not segment["text"].strip()
                or not valid_location(location, count)):
            return False
        seen.add(identity)
        text_size += len(segment["text"])
        if "page" in location:
            actual_pages.add(location["page"])
    if text_size > 500_000 or sorted(actual_pages) != readable:
        return False
    unparsed = artifact.get("unparsedRegions", [])
    if not isinstance(unparsed, list) or ("requiresManualInput" in artifact and
            artifact["requiresManualInput"] is not bool(unparsed or not segments)):
        return False
    if unparsed and artifact.get("requiresManualInput") is not True:
        return False
    for region in unparsed:
        if not isinstance(region, dict):
            return False
        identity, location = region.get("id"), region.get("locator")
        if (not isinstance(identity, str) or not identity or identity in seen or not isinstance(location, dict)
                or region.get("status") != "unable_to_parse" or region.get("requiresManualInput") is not True
                or "text" not in region or region["text"] is not None
                or not isinstance(region.get("reason"), str) or not region["reason"].strip()):
            return False
        seen.add(identity)
        if not valid_location(location, count, require_page=True):
            return False
    return True


def process_material(staging, request, identifier, cancelled, progress, *, parser=None):
    op, name = request["op"], request["file"]
    if not STAGED.fullmatch(name):
        raise RequestError("无效的本机文件授权。")
    source = staging / name
    data = read_file(source, MAX_FILE)
    if not data:
        raise RequestError("文件不可用或为空。")
    if op == "render" and source.suffix == ".pdf":
        return render_pdf(data, request.get("page"))
    if op != "parse" or not isinstance(request.get("materialId"), str) or not 1 <= len(request["materialId"]) <= 128:
        raise RequestError("本机解析操作或材料编号无效。")
    revision = request.get("parseRevision")
    if type(revision) is not int or revision < 1:
        raise RequestError("材料解析修订无效。")
    if type(request.get("supplement", False)) is not bool:
        raise RequestError("材料补充识别参数无效。")
    digest = sha256(data).hexdigest()
    if parser is not None:
        artifact = parser.parse(staging, name, digest, request.get("supplement", False), cancelled, progress,
                                cloud=request.get("allowVisualOcr") is True)
    else:
        options = ["--supplement"] if request.get("supplement") else []
        if request.get("allowVisualOcr") is True:
            options.append("--allow-visual-ocr")
        progress_file = source.with_name(source.name + ".progress.jsonl")
        progress_file.touch(exist_ok=False)
        try:
            with progress_file.open("rb") as stream:
                output = python_module(sys.executable, ROOT, "document_review.desktop", "parse", source,
                                       "--sha256", digest, "--progress-file", progress_file, *options,
                                       timeout=720, cancelled=cancelled,
                                       on_progress=lambda: collect_progress(stream, lambda event: progress(*event)))
        finally:
            progress_file.unlink(missing_ok=True)
        artifact = read_object(output)
    if not isinstance(artifact, dict):
        raise RequestError("分段产物与当前材料任务不匹配。")
    metadata = {"jobId": identifier, "materialId": request["materialId"], "parseRevision": revision,
                "sourceSha256": digest}
    artifact.update(jobId=identifier, materialId=request["materialId"], parseRevision=revision)
    if not valid_artifact(artifact, metadata):
        raise RequestError("分段产物与当前材料任务不匹配。")
    return artifact
