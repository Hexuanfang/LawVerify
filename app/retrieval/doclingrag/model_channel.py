"""桌面工作进程共用本地推理会话。每个子进程仅在其运行期内持有一次授权。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
import secrets
from threading import Lock, Thread


CHANNEL = "LAWVERIFY_LOCAL_MODEL_CHANNEL"
MAX_INPUT = 8 * 1024 * 1024
MAX_OUTPUT = 64 * 1024 * 1024


class ModelHost:
    """仅持有模型与会话。请求不包含文件路径、索引权限或账户凭据。"""

    def __init__(self):
        self.lock = Lock()
        self.tokens = set()
        self.models = None
        self.server = None
        self.thread = None

    def _start(self):
        from .neural import bundled_models

        self.models = bundled_models(threads=2, local_only=True)
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="local-model")
        def load(model):
            # 会话与模型指纹在宿主内绑定，所有子进程共用这一轮加载结果。
            model.load()
            return model.fingerprint

        self.loading = {key: self.pool.submit(load, model) for key, model in self.models.items()}
        host = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10

            def log_message(self, *args):
                pass

            def authorized(self):
                token = self.headers.get("Authorization", "")
                with host.lock:
                    return token in host.tokens

            def do_GET(self):
                if not self.authorized():
                    self.send_error(403)
                    return
                name = {"/fingerprint/encoder": "encoder", "/fingerprint/reranker": "reranker"}.get(self.path)
                if name is None:
                    self.send_error(404)
                    return
                try:
                    value = host.loading[name].result().encode("ascii")
                except (ValueError, RuntimeError, OSError):
                    self.send_error(400)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(value)))
                self.end_headers()
                self.wfile.write(value)

            def do_POST(self):
                if not self.authorized():
                    self.send_error(403)
                    # Windows 关闭仍有未读请求体的连接时可能重置已发送的 403。
                    # 只丢弃有界字节，禁止解析请求或调用模型。
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        if 0 < length <= MAX_INPUT:
                            self.rfile.read(length)
                    except (ValueError, OSError):
                        pass
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_INPUT:
                        raise ValueError("invalid length")
                    data = json.loads(self.rfile.read(length))
                    output = host.infer(self.path, data)
                    if output.nbytes > MAX_OUTPUT or output.dtype.str != "<f4":
                        raise ValueError("invalid result size")
                except (ValueError, TypeError, KeyError, RuntimeError, OSError, RecursionError):
                    self.send_error(400)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(output.nbytes))
                self.send_header("X-Shape", json.dumps(output.shape))
                self.end_headers()
                self.wfile.write(output.tobytes())

        class Server(HTTPServer):
            def process_request(self, request, address):
                host.pool.submit(self.process_one, request, address)

            def process_one(self, request, address):
                try:
                    self.finish_request(request, address)
                finally:
                    self.shutdown_request(request)

        self.server = Server(("127.0.0.1", 0), Handler)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def infer(self, path, data):
        if path == "/passages":
            import numpy as np

            if (not isinstance(data, list) or not 1 <= len(data) <= 16
                    or any(not isinstance(batch, list) or not 1 <= len(batch) <= 4
                           or not all(isinstance(t, str) for t in batch) for batch in data)):
                raise ValueError("invalid passage batches")
            self.loading["encoder"].result()
            return np.concatenate([self.models["encoder"].encode(batch) for batch in data])
        if not isinstance(data, list) or not 1 <= len(data) <= 32:
            raise ValueError("invalid batch")
        if path == "/rank":
            if any(not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(t, str) for t in pair)
                   for pair in data):
                raise ValueError("invalid pairs")
            self.loading["reranker"].result()
            return self.models["reranker"].run([tuple(pair) for pair in data])[0]
        if path not in ("/passage", "/query", "/tokens", "/query-spans", "/passage-spans") or not all(isinstance(t, str) for t in data):
            raise ValueError("invalid texts")
        self.loading["encoder"].result()
        encoder = self.models["encoder"]
        if path.endswith("-spans"):
            import numpy as np
            from .rag_semantic_support import encode_spans

            pooled, vectors, ids = encode_spans(encoder, data, path == "/query-spans")
            # 每行首项记录词元数及池化向量，其余项保存词元编号及对应向量。
            packed = np.zeros((len(data), 1 + max(map(len, ids)), 1 + pooled.shape[1]), dtype="<f4")
            packed[:, 0, 1:] = pooled
            for i, (values, tokens) in enumerate(zip(vectors, ids, strict=True)):
                packed[i, 0, 0] = len(tokens)
                packed[i, 1:1 + len(tokens), 0] = tokens
                packed[i, 1:1 + len(tokens), 1:] = values
            return packed
        if path == "/tokens":
            return encoder.run(data)[0]
        return encoder.encode(data, query=path == "/query")

    def _ensure_started(self):
        if self.server is None:
            self._start()

    def preload(self):
        """在材料暂存期间加载本地模型，子进程启动时才签发通道令牌。"""
        with self.lock:
            self._ensure_started()

    @contextmanager
    def channel(self):
        with self.lock:
            self._ensure_started()
            token = secrets.token_urlsafe(32)
            self.tokens.add(token)
        try:
            yield f"{self.server.server_port}:{token}"
        finally:
            with self.lock:
                self.tokens.discard(token)

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.thread.join()
            self.server.server_close()
            self.pool.shutdown()
            self.server = self.models = None
            self.loading.clear()


def fingerprint(name):
    """只读取当前本机会话的模型摘要，不向宿主传入磁盘路径。"""
    if name not in {"encoder", "reranker"}:
        raise ValueError("未知模型。")
    port, token = os.environ[CHANNEL].split(":", 1)
    connection = HTTPConnection("127.0.0.1", int(port), timeout=90)
    try:
        connection.request("GET", "/fingerprint/" + name, headers={"Authorization": token})
        response = connection.getresponse()
        value = response.read(65)
        if response.status != 200 or not re.fullmatch(rb"[a-f0-9]{64}", value):
            raise ValueError("本地模型指纹不可用。")
        return value.decode("ascii")
    except HTTPException as error:
        raise OSError("本地推理服务不可用。") from error
    finally:
        connection.close()


def invoke(path, data):
    import numpy as np

    port, token = os.environ[CHANNEL].split(":", 1)
    connection = HTTPConnection("127.0.0.1", int(port), timeout=90)
    try:
        payload = json.dumps(data, ensure_ascii=False).encode("utf8")
        connection.request("POST", path, payload, {"Authorization": token, "Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("本地推理服务拒绝请求。")
        shape = json.loads(response.getheader("X-Shape"))
        count = sum(map(len, data)) if path == "/passages" else len(data)
        if (not isinstance(shape, list) or len(shape) not in (1, 2, 3)
                or any(type(n) is not int or n < 1 for n in shape) or shape[0] != count):
            raise ValueError("本地推理结果尺寸异常。")
        raw = response.read(MAX_OUTPUT + 1)
        if len(raw) > MAX_OUTPUT:
            raise ValueError("本地推理结果超限。")
        return np.frombuffer(raw, dtype="<f4").reshape(shape)
    except HTTPException as error:
        raise OSError("本地推理服务不可用。") from error
    finally:
        connection.close()
