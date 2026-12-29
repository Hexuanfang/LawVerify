import json
import os
from http.client import HTTPException, HTTPSConnection
from functools import partial
import socket
import ssl
from queue import Empty, Queue
from threading import Thread
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from evidence_harness.core.contracts import HarnessError, get_object, require
from evidence_harness.runtime.plugins import metered


MAX_RESPONSE_BYTES = 4_000_000
MAX_STREAM_BYTES = 16 * 1024 * 1024
CONNECT_ATTEMPT_SECONDS = 8


def gateway_rejection(error, request_id):
    """只有网关明确在计费前拒绝的并发请求可以再次提交。"""
    if error.code != 429:
        return None
    from desktop_backend.gateway import GatewayHTTPError

    rejection = GatewayHTTPError.from_response(error, request_id)
    if rejection.code != "AI_CONCURRENCY_LIMIT":
        return None
    failure = HarnessError(rejection.code)
    failure.before_send = True
    return failure


def gateway_admission(send, deadline):
    """同一请求编号、原截止时间内有限等待，不重试结果未知的请求。"""
    for delay in (0.25, 0.75, 1.5, None):
        remaining = deadline - monotonic()
        require(remaining > 0, "AI_CONCURRENCY_LIMIT")
        try:
            return send(remaining)
        except HarnessError as error:
            if (error.code != "AI_CONCURRENCY_LIMIT" or not getattr(error, "before_send", False)
                    or delay is None or monotonic() + delay >= deadline):
                raise
            sleep(delay)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def transient_connect_error(error):
    return (isinstance(error, (ssl.SSLEOFError, ConnectionResetError, ConnectionAbortedError,
                               ConnectionRefusedError, TimeoutError))
            or isinstance(error, socket.gaierror) and error.errno == socket.EAI_AGAIN)


class PreSendHTTPSConnection(HTTPSConnection):
    """仅在 connect 阶段允许一次恢复，HTTP POST 尚未送入该连接。"""
    def __init__(self, *args, diagnostics=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.diagnostics = diagnostics

    def connect(self):
        try:
            self._connect()
        except OSError as error:
            # HTTPSConnection 仅在 connect 返回后才开始发送请求头和正文。
            error.before_send = True
            raise

    def _connect(self):
        started = monotonic()
        budget = self.timeout if isinstance(self.timeout, (int, float)) else None
        if budget is not None:
            self.timeout = min(budget, CONNECT_ATTEMPT_SECONDS)
        try:
            super().connect()
        except OSError as error:
            if self.diagnostics is not None:
                self.diagnostics.setdefault("connect_errors", []).append(type(error).__name__)
            if not transient_connect_error(error):
                raise
            if self.sock is not None:
                self.sock.close()
                self.sock = None
            if budget is not None:
                remaining = budget - (monotonic() - started)
                if remaining <= 0:
                    raise
                self.timeout = min(remaining, CONNECT_ATTEMPT_SECONDS)
            if self.diagnostics is not None:
                self.diagnostics["pre_send_reconnects"] = 1
            try:
                super().connect()
            except OSError as second:
                if self.diagnostics is not None:
                    self.diagnostics.setdefault("connect_errors", []).append(type(second).__name__)
                raise
        if budget is not None:
            # 首次建连超时不能耗尽整个模型调用预算，握手完成后恢复到剩余推理预算。
            self.timeout = budget - (monotonic() - started)
            if self.timeout <= 0:
                if self.sock is not None:
                    self.sock.close()
                    self.sock = None
                raise TimeoutError("connection deadline")
            if self.sock is not None:
                self.sock.settimeout(self.timeout)
        if self.diagnostics is not None:
            self.diagnostics["connected"] = True


class PreSendHTTPSHandler(HTTPSHandler):
    def __init__(self, diagnostics=None):
        super().__init__()
        self.diagnostics = diagnostics

    def https_open(self, request):
        return self.do_open(partial(PreSendHTTPSConnection, diagnostics=self.diagnostics),
                            request, context=self._context)


def read_model_stream(response, on_output):
    content, pending, data = [], "", []
    size, content_size, finish_reason, last_emit, done = 0, 0, None, 0.0, False

    def flush():
        nonlocal pending, last_emit
        for start in range(0, len(pending), 512):
            on_output(pending[start:start + 512])
        pending = ""
        last_emit = monotonic()

    try:
        while line := response.readline(MAX_RESPONSE_BYTES + 1):
            size += len(line)
            require(len(line) <= MAX_RESPONSE_BYTES and size <= MAX_STREAM_BYTES, "RESPONSE_TOO_LARGE")
            line = line.rstrip(b"\r\n")
            if line.startswith(b"data:"):
                data.append(line[5:].removeprefix(b" "))
            elif not line and data:
                frame = b"\n".join(data)
                data.clear()
                if frame == b"[DONE]":
                    require(finish_reason is not None, "MODEL_OUTPUT_INCOMPLETE")
                    done = True
                    flush()
                    continue
                require(not done, "INVALID_HTTP_RESPONSE")
                value = get_object(json.loads(frame.decode("utf-8")), "INVALID_HTTP_RESPONSE")
                choices = value.get("choices")
                require(isinstance(choices, list), "INVALID_HTTP_RESPONSE")
                if not choices:
                    continue
                choice = get_object(choices[0], "INVALID_HTTP_RESPONSE")
                delta = get_object(choice.get("delta", {}), "INVALID_HTTP_RESPONSE").get("content")
                if delta is not None:
                    require(isinstance(delta, str), "INVALID_HTTP_RESPONSE")
                    content_size += len(delta.encode("utf-8"))
                    require(content_size <= MAX_RESPONSE_BYTES, "RESPONSE_TOO_LARGE")
                    content.append(delta)
                    pending += delta
                    if len(pending) >= 512 or monotonic() - last_emit >= 0.05:
                        flush()
                if choice.get("finish_reason") is not None:
                    finish_reason = choice["finish_reason"]
        require(done, "MODEL_OUTPUT_INCOMPLETE")
        return {"choices": [{"finish_reason": finish_reason, "message": {"content": "".join(content)}}]}
    finally:
        flush()


def post_json(endpoint, payload, timeout, *, local=False, on_output=None, reconnect=False, diagnostics=None):
    url, key = endpoint.url, endpoint.key()
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json; charset=utf-8"}
    gateway = (not local and os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") == "1"
               and endpoint.key_env == "LAWVERIFY_CLOUD_TOKEN")
    if gateway:
        headers["X-Ai-Request-Id"] = str(uuid4())
        payload = dict(payload)
        if "max_completion_tokens" in payload:
            payload["max_tokens"] = payload.pop("max_completion_tokens")
        if payload.get("response_format", {}).get("type") == "json_schema":
            payload.setdefault("max_tokens", 12000)
    if on_output is not None:
        headers["Accept"] = "text/event-stream"
    request = Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    handlers = [NoRedirect(), ProxyHandler({})] if local else [NoRedirect()]
    if reconnect and url.startswith("https://"):
        handlers.append(PreSendHTTPSHandler(diagnostics))
    if diagnostics is not None:
        diagnostics["gateway"] = gateway
        if gateway:
            diagnostics["request_id"] = headers["X-Ai-Request-Id"]
    result = Queue(maxsize=1)

    def exchange():
        try:
            with build_opener(*handlers).open(request, timeout=timeout) as response:
                if diagnostics is not None:
                    diagnostics["response_started"] = True
                if on_output is not None:
                    require(response.headers.get_content_type() == "text/event-stream", "INVALID_HTTP_RESPONSE")
                    value = read_model_stream(response, on_output)
                else:
                    data = response.read(MAX_RESPONSE_BYTES + 1)
                    require(len(data) <= MAX_RESPONSE_BYTES, "RESPONSE_TOO_LARGE")
                    value = get_object(json.loads(data.decode("utf-8")), "INVALID_HTTP_RESPONSE")
            result.put((value, None))
        except HTTPError as exc:
            if diagnostics is not None:
                diagnostics["http_status"] = exc.code
            with exc:
                rejection = gateway_rejection(exc, headers["X-Ai-Request-Id"]) if gateway else None
            result.put((None, rejection or HarnessError(
                f"HTTP_{exc.code}", retryable=not gateway and (exc.code == 429 or 500 <= exc.code < 600))))
        except TimeoutError as exc:
            if diagnostics is not None:
                diagnostics["network_exception"] = type(exc).__name__
            error = HarnessError("TIMEOUT", retryable=not gateway)
            error.before_send = gateway and getattr(exc, "before_send", False)
            result.put((None, error))
        except (URLError, OSError, HTTPException) as exc:
            cause = exc.reason if isinstance(exc, URLError) else exc
            if diagnostics is not None:
                diagnostics["network_exception"] = type(cause).__name__
            error = HarnessError("NETWORK_ERROR", retryable=not gateway)
            # 只认连接阶段的明确失败。发送后的断连、读取超时和迟到响应仍按未知处理。
            error.before_send = gateway and (getattr(cause, "before_send", False) or
                                             isinstance(exc, URLError) and isinstance(cause, ConnectionRefusedError))
            result.put((None, error))
        except (ValueError, RecursionError):
            result.put((None, HarnessError("INVALID_HTTP_RESPONSE")))
        except HarnessError as error:
            result.put((None, error))

    # 给调用方设置完整响应的等待上限；底层迟到的结果不再参与核验。
    def send(remaining):
        nonlocal timeout
        timeout = remaining
        Thread(target=exchange, daemon=True).start()
        try:
            response, error = result.get(timeout=timeout)
        except Empty:
            raise HarnessError("TIMEOUT", retryable=not gateway) from None
        if error:
            raise error
        return response

    if not gateway:
        return send(timeout)

    def admit(remaining):
        try:
            with metered("evidence_summary", headers["X-Ai-Request-Id"]) as review_id:
                if review_id:
                    request.add_header("X-Ai-Review-Run-Id", review_id)
                return send(remaining)
        except ValueError as error:
            blocked = HarnessError(getattr(error, "reason", "MODEL_REQUEST_UNCONFIRMED"))
            blocked.before_send = getattr(error, "before_send", False)
            raise blocked from error

    return gateway_admission(admit, monotonic() + timeout)
