"""安装包所需离线模型的下载、完整性检查和跨版本复用。"""

from contextlib import contextmanager
from hashlib import file_digest, sha256
from http.client import HTTPException
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
from time import monotonic, sleep
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, build_opener

from .account import NoRedirect, server_origin
from .files import RequestError, is_digest


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "desktop_backend" / "model-assets.json"
CHUNK = 1024 * 1024
SEGMENT = 8 * CHUNK
MODEL_TREES = ("retrieval/models/",)


def load_manifest():
    if not MANIFEST.is_file():
        return None
    raw = MANIFEST.read_bytes()
    if len(raw) > 128 * 1024:
        raise RequestError("模型清单无效。")
    try:
        manifest = json.loads(raw)
        files = manifest["files"]
        names = set()
        if type(manifest["schemaVersion"]) is not int or manifest["schemaVersion"] != 1 or not isinstance(files, list) or not files:
            raise ValueError
        for entry in files:
            name = entry["path"]
            if (not isinstance(name, str) or not name.startswith(MODEL_TREES)
                    or any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", part)
                           for part in name.split("/"))
                    or name.casefold() in names or not is_digest(entry["sha256"])
                    or type(entry["size"]) is not int or not 0 < entry["size"] <= 2**31):
                raise ValueError
            names.add(name.casefold())
        return sha256(raw).hexdigest(), files
    except (KeyError, TypeError, ValueError, RecursionError) as error:
        raise RequestError("模型清单无效。") from error


def cache_root():
    configured = os.environ.get("LAWVERIFY_MODEL_CACHE_DIR", "")
    path = Path(configured)
    if not path.is_absolute():
        raise RequestError("无法定位本机模型目录。")
    return path


def configure_model_root():
    manifest = load_manifest()
    if manifest is not None:
        os.environ["LAWVERIFY_MODEL_ROOT"] = str(cache_root() / "sets" / manifest[0])

def require_models():
    manifest = load_manifest()
    if manifest is not None and not (cache_root() / "sets" / manifest[0] / ".ready").is_file():
        raise RequestError("本机模型尚未准备完成，请等待下载或重试。")


def _hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _valid(path, entry):
    return (path.is_file() and path.stat().st_size == entry["size"]
            and _hash(path) == entry["sha256"])


@contextmanager
def _lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "download.lock").open("a+b") as stream:
        deadline = monotonic() + 1800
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
        while True:
            try:
                acquire()
                break
            except OSError:
                if monotonic() >= deadline:
                    raise RequestError("另一进程正在准备模型，请稍后重试。") from None
                sleep(.5)
        try:
            yield
        finally:
            release()


def _download(destination, entry, origin, progress):
    partial = destination.with_suffix(".part")
    size = entry["size"]
    previous = partial.stat().st_size if partial.is_file() else 0
    if previous > size:
        partial.unlink()
        previous = 0
    while previous != size or not partial.is_file():
        name = quote(PurePosixPath(entry["path"]).name, safe="")
        url = f'{origin}/api/web/models/{entry["sha256"]}/{name}'
        headers = {"Accept-Encoding": "identity"}
        end = min(previous + SEGMENT - 1, size - 1)
        if size:
            headers.update(Range=f"bytes={previous}-{end}", **{"If-Range": f'"{entry["sha256"]}"'})
        request = Request(url, headers=headers)
        with build_opener(NoRedirect()).open(request, timeout=60) as response:
            if response.status == 206:
                if response.headers.get("Content-Range") != f"bytes {previous}-{end}/{size}":
                    raise RequestError("模型续传回执无效，请重试。")
                mode = "ab" if previous else "wb"
                expected = end + 1
            elif response.status == 200:
                previous = 0
                mode = "wb"
                expected = size
            else:
                raise RequestError("模型下载回执无效。")
            with partial.open(mode, buffering=0) as stream:
                progress(previous)
                last_report = monotonic()
                while block := response.read1(CHUNK):
                    previous += len(block)
                    if previous > expected:
                        raise RequestError("模型文件体积异常。")
                    if stream.write(block) != len(block):
                        raise OSError("模型文件写入不完整")
                    now = monotonic()
                    if now - last_report >= .5 or previous == expected:
                        progress(previous)
                        last_report = now
            if previous != expected:
                raise RequestError("模型下载中断，请重试续传。")
    if not _valid(partial, entry):
        if partial.is_file() and partial.stat().st_size >= size:
            partial.unlink()
        raise RequestError("模型文件未通过完整性检查，请重试。")
    partial.replace(destination)


def _install_file(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".pending")
    if temporary.exists():
        temporary.unlink()
    try:
        os.link(source, temporary)
    except OSError:
        shutil.copyfile(source, temporary)
    temporary.replace(destination)


def prepare_models(emit):
    manifest = load_manifest()
    if manifest is None:
        emit({"state": "ready", "done": 0, "total": 0})
        return
    identity, files = manifest
    cache = cache_root()
    target = cache / "sets" / identity
    objects = cache / "objects"
    total = sum(entry["size"] for entry in files)
    completed = 0
    emit({"state": "preparing", "done": 0, "total": total})
    try:
        with _lock(cache):
            objects.mkdir(parents=True, exist_ok=True)
            origin = None
            for entry in files:
                relative = PurePosixPath(entry["path"])
                destination = target.joinpath(*relative.parts)
                if not _valid(destination, entry):
                    (target / ".ready").unlink(missing_ok=True)
                    obj = objects / entry["sha256"]
                    if not _valid(obj, entry):
                        bundled = ROOT.joinpath(*relative.parts)
                        if _valid(bundled, entry):
                            _install_file(bundled, obj)
                        else:
                            if origin is None:
                                origin = server_origin(os.environ.get("LAWVERIFY_ACCOUNT_URL", "").strip()
                                                       or "https://lawverify.zhijing.fun", localhost=True)
                            _download(obj, entry, origin, lambda received: emit({
                                "state": "preparing", "done": completed + received, "total": total}))
                    _install_file(obj, destination)
                completed += entry["size"]
                emit({"state": "preparing", "done": completed, "total": total})
            target.mkdir(parents=True, exist_ok=True)
            ready = target / ".ready.pending"
            ready.write_text(identity, encoding="ascii")
            ready.replace(target / ".ready")
        emit({"state": "ready", "done": total, "total": total})
    except (OSError, URLError, ValueError, HTTPException) as error:
        message = str(error) if isinstance(error, RequestError) else "模型准备失败，请检查网络、磁盘空间或权限后重试。"
        emit({"state": "error", "done": completed, "total": total, "message": message})
