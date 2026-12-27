import json
import os
import subprocess
import sys
from contextlib import ExitStack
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


def python_module(python, cwd, module, *args, timeout, cancelled, on_progress=None, renew_on_progress=False,
                  model_host=None, ready=None, stopped=None, audit=None, prepared=None):
    from retrieval.doclingrag.model_channel import CHANNEL
    from .task_audit import ENV

    env = os.environ.copy()
    env.pop(CHANNEL, None)
    env.pop(ENV, None)
    if audit is not None and module == "document_review.desktop" and args[0] in ("index", "associate", "finish"):
        env[ENV] = audit.env(prepared)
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
    with ExitStack() as resources:
        if model_host is not None:
            env[CHANNEL] = resources.enter_context(model_host.channel())
        output, errors = resources.enter_context(TemporaryFile()), resources.enter_context(TemporaryFile())
        process = resources.enter_context(subprocess.Popen(
            [str(python), "-I", "-B", "-X", "utf8", "-u", "-c", *entry, module, *map(str, args)], cwd=cwd, env=env,
            stdin=subprocess.PIPE if ready is not None else subprocess.DEVNULL,
            stdout=output, stderr=errors if module == "document_review.desktop" else subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)))
        deadline = monotonic() + timeout
        try:
            if ready is not None:
                while not ready.wait(0.05):
                    if stopped is not None and stopped.is_set():
                        return
                    if cancelled.is_set() or process.poll() is not None:
                        raise AssociationInterrupted("文书预读已停止。")
                if cancelled.is_set():
                    raise RequestError("本机任务已取消。")
                process.stdin.write(b"1")
                process.stdin.close()
                deadline = monotonic() + timeout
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
                # 进程退出时立即收取结果，取消及进度仍按原间隔检查。
                try:
                    process.wait(timeout=min(0.1, max(0, deadline - monotonic())))
                except subprocess.TimeoutExpired:
                    pass
            if on_progress is not None:
                on_progress()
            if process.returncode:
                if association and process.returncode == 2:
                    from .association_errors import reported_association_error
                    from .gateway import reported_gateway_http_error
                    errors.seek(0, os.SEEK_END)
                    errors.seek(max(0, errors.tell() - 8192))
                    stderr = errors.read()
                    error = reported_gateway_http_error(stderr)
                    if error is not None:
                        raise RequestError(str(error))
                    message = reported_association_error(stderr)
                    if message is not None:
                        raise RequestError(message)
                if association:
                    message = f"本机文书关联任务异常退出（退出码 {process.returncode}）。"
                    if process.returncode != 2:
                        raise AssociationInterrupted(message)
                    raise RequestError(message)
                if module == "document_review.desktop" and args and args[0] in ("index", "finish"):
                    stage = "建库" if args[0] == "index" else "核验"
                    errors.seek(0, os.SEEK_END)
                    errors.seek(max(0, errors.tell() - 8192))
                    stderr = errors.read()
                    from .association_errors import UNCONFIRMED_REQUEST, VISUAL_CACHE_MISS, reported_association_error

                    message = reported_association_error(stderr)
                    if (args[0] == "finish" and message == UNCONFIRMED_REQUEST
                            or args[0] == "index" and message == VISUAL_CACHE_MISS):
                        raise RequestError(message)
                    lines = stderr.splitlines()
                    for kind in ("ValueError", "ImportError", "ModuleNotFoundError", "OSError", "OperationalError",
                                 "TypeError", "KeyError", "RuntimeError", "PermissionError", "FileNotFoundError"):
                        if any(line.startswith((kind + ":").encode()) or
                               line == f"桌面核验失败（{kind}）。".encode() for line in lines):
                            raise RequestError(f"本机{stage}失败（{kind}），请核对运行环境或原件。")
                    raise RequestError(f"本机{stage}失败（退出码 {process.returncode}），请核对运行环境或原件。")
                raise RequestError("本机 Python 任务失败，请核对运行环境或原件。")
            output.seek(0)
            payload = output.read(MAX_MESSAGE + 1)
            if len(payload) > MAX_MESSAGE:
                raise RequestError("本机任务回执超过大小限制。")
            return payload
        finally:
            if process.poll() is None:
                process.kill()
