import json
import os
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryFile
from time import monotonic

from .files import MAX_MESSAGE, RequestError


ROOT = Path(__file__).resolve().parents[1]
ENTRY = "import os, runpy, sys; sys.path.insert(0, os.getcwd()); runpy.run_module(sys.argv.pop(1), run_name='__main__')"
D7_ENTRY = "import os, runpy, sys; sys.path.insert(0, os.getcwd()); sys.path.append(sys.argv.pop(1)); runpy.run_module(sys.argv.pop(1), run_name='__main__')"


class AssociationInterrupted(RequestError):
    """文书关联子进程失去执行能力，可重新从本机检查点启动。"""


def collect_progress(stream, consume):
    # 子进程可能正在追加一行，完整行写入后才交付。
    count = 0
    while True:
        start = stream.tell()
        line = stream.readline(8193)
        if len(line) > 8192:
            raise RequestError("本机任务进度回执超过大小限制。")
        if not line.endswith(b"\n"):
            stream.seek(start)
            return count
        consume(json.loads(line))
        count += 1


def python_module(python, cwd, module, *args, timeout, cancelled, on_progress=None, renew_on_progress=False):
    env = os.environ.copy()
    if os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") != "1" or module != "document_review.desktop":
        env.pop("LAWVERIFY_CLOUD_TOKEN", None)
    env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", LOCAL_EVIDENCE_RETRIEVAL_PYTHON=sys.executable)
    association = module == "document_review.desktop" and args and args[0] == "associate"
    entry = [ENTRY]
    if module == "document_review.desktop" and args and args[0] == "finish" and Path(python).resolve() != Path(sys.executable).resolve():
        # D7 引用了检索模块的 NumPy 实现。复用本机检索解释器的随包依赖，保持 Harness 锁定依赖的加载优先级。
        numpy = find_spec("numpy")
        if not numpy or not numpy.origin:
            raise RequestError("本机检索运行时缺少 NumPy，请核对桌面运行环境。")
        entry = [D7_ENTRY, str(Path(numpy.origin).resolve().parent.parent)]
    with TemporaryFile() as output, TemporaryFile() as errors, subprocess.Popen(
            [str(python), "-I", "-B", "-u", "-c", *entry, module, *map(str, args)], cwd=cwd, env=env,
            stdin=subprocess.DEVNULL, stdout=output, stderr=errors if association else subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        deadline = monotonic() + timeout
        try:
            while process.poll() is None:
                if on_progress is not None:
                    received = on_progress()
                    if renew_on_progress and received:
                        deadline = monotonic() + timeout
                if cancelled.is_set():
                    raise RequestError("本机任务已取消。" if renew_on_progress else "本机任务已取消或超时。")
                if monotonic() >= deadline:
                    if renew_on_progress:
                        message = f"本机任务连续 {timeout:g} 秒没有新进度，已停止。"
                        if association:
                            raise AssociationInterrupted(message)
                        raise RequestError(message)
                    raise RequestError("本机任务已取消或超时。")
                cancelled.wait(0.1)
            if on_progress is not None:
                on_progress()
            if process.returncode:
                if association and process.returncode == 2:
                    from .gateway import reported_gateway_http_error
                    errors.seek(0, os.SEEK_END)
                    errors.seek(max(0, errors.tell() - 8192))
                    error = reported_gateway_http_error(errors.read())
                    if error is not None:
                        raise RequestError(str(error))
                if association:
                    message = f"本机文书关联任务异常退出（退出码 {process.returncode}）。"
                    if process.returncode != 2:
                        raise AssociationInterrupted(message)
                    raise RequestError(message)
                raise RequestError("本机 Python 任务失败，请核对运行环境或原件。")
            output.seek(0)
            payload = output.read(MAX_MESSAGE + 1)
            if len(payload) > MAX_MESSAGE:
                raise RequestError("本机任务回执超过大小限制。")
            return payload
        finally:
            if process.poll() is None:
                process.kill()
