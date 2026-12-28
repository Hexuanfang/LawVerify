import json
import os
import re
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile


MAX_MESSAGE = 16 * 1024**2
MAX_FILE = 100 * 1024**2
IDENTIFIER = re.compile(r"[a-zA-Z0-9-]{1,80}\Z")
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
STAGED = re.compile(r"input-[0-9]+\.[a-z0-9]{1,12}\Z")


class RequestError(ValueError):
    pass


def is_id(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def is_digest(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def read_object(data):
    """协议消息及持久化回执必须是有限、可重新编码的 JSON 对象。"""
    try:
        value = json.loads(data)
        if not isinstance(value, dict):
            raise ValueError("expected JSON object")
        encode(value)
        return value
    except (ValueError, RecursionError, OverflowError) as error:
        raise ValueError("invalid JSON object") from error


def directory(path, *, create=False):
    path = Path(path)
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    if not stat.S_ISDIR(path.lstat().st_mode) or path.is_junction():
        raise ValueError("invalid directory")
    return path


def extended_path(path):
    """在 Windows 上保留完整路径，供带多级摘要文件名的批次检查点使用。"""
    if os.name != "nt":
        return Path(path)
    absolute = os.path.abspath(path)
    if absolute.startswith(("\\\\?\\", "\\\\.\\")):
        return Path(absolute)
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


def read_file(path, limit):
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
        raise ValueError("invalid file")
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)), "rb") as stream:
        current = os.fstat(stream.fileno())
        if not os.path.samestat(before, current):
            raise ValueError("file changed before reading")
        data = stream.read(limit + 1)
    if len(data) != before.st_size:
        raise ValueError("file changed while reading")
    return data


def sync_directory(path):
    if os.name == "nt":
        return
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        pass


def publish(path, data):
    directory(path.parent)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".draft-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "nt":
            temporary.rename(path)
        else:
            os.link(temporary, path)
        sync_directory(path.parent)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
