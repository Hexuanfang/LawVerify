import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryFile
from time import monotonic

from .files import MAX_MESSAGE, RequestError


ROOT = Path(__file__).resolve().parents[1]
ENTRY = "import os, runpy, sys; sys.path.insert(0, os.getcwd()); runpy.run_module(sys.argv.pop(1), run_name='__main__')"


def collect_progress(stream, consume):
    # 子进程可能正在追加一行，完整行写入后才交付。
    while True:
        start = stream.tell()
        line = stream.readline(8193)
        if len(line) > 8192:
            raise RequestError("本机任务进度回执超过大小限制。")
        if not line.endswith(b"\n"):
            stream.seek(start)
            return
        consume(json.loads(line))


def python_module(python, cwd, module, *args, timeout, cancelled, on_progress=None):
    env = os.environ.copy()
    if os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") != "1" or module != "document_review.desktop":
        env.pop("LAWVERIFY_CLOUD_TOKEN", None)
    env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", LOCAL_EVIDENCE_RETRIEVAL_PYTHON=sys.executable)
    with TemporaryFile() as output, subprocess.Popen(
            [str(python), "-I", "-B", "-u", "-c", ENTRY, module, *map(str, args)], cwd=cwd, env=env,
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        deadline = monotonic() + timeout
        try:
            while process.poll() is None:
                if on_progress is not None:
                    on_progress()
                if cancelled.wait(0.1) or monotonic() >= deadline:
                    raise RequestError("本机任务已取消或超时。")
            if on_progress is not None:
                on_progress()
            if process.returncode:
                raise RequestError("本机 Python 任务失败，请核对运行环境或原件。")
            output.seek(0)
            payload = output.read(MAX_MESSAGE + 1)
            if len(payload) > MAX_MESSAGE:
                raise RequestError("本机任务回执超过大小限制。")
            return payload
        finally:
            if process.poll() is None:
                process.kill()
