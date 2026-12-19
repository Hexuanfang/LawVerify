import json
import os
from http.client import HTTPException
from queue import Empty, Queue
from threading import Thread
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from evidence_harness.core.contracts import HarnessError, get_object, require


MAX_RESPONSE_BYTES = 4_000_000
MAX_STREAM_BYTES = 16 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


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


def post_json(endpoint, payload, timeout, *, local=False, on_output=None):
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
    result = Queue(maxsize=1)

    def exchange():
        try:
            with build_opener(*handlers).open(request, timeout=timeout) as response:
                if on_output is not None:
                    require(response.headers.get_content_type() == "text/event-stream", "INVALID_HTTP_RESPONSE")
                    value = read_model_stream(response, on_output)
                else:
                    data = response.read(MAX_RESPONSE_BYTES + 1)
                    require(len(data) <= MAX_RESPONSE_BYTES, "RESPONSE_TOO_LARGE")
                    value = get_object(json.loads(data.decode("utf-8")), "INVALID_HTTP_RESPONSE")
            result.put((value, None))
        except HTTPError as exc:
            exc.close()
            result.put((None, HarnessError(f"HTTP_{exc.code}", retryable=not gateway and (exc.code == 429 or 500 <= exc.code < 600))))
        except TimeoutError:
            result.put((None, HarnessError("TIMEOUT", retryable=not gateway)))
        except (URLError, OSError, HTTPException):
            result.put((None, HarnessError("NETWORK_ERROR", retryable=not gateway)))
        except (ValueError, RecursionError):
            result.put((None, HarnessError("INVALID_HTTP_RESPONSE")))
        except HarnessError as error:
            result.put((None, error))

    # 给调用方设置完整响应的等待上限；底层迟到的结果不再参与核验。
    Thread(target=exchange, daemon=True).start()
    try:
        response, error = result.get(timeout=timeout)
    except Empty:
        raise HarnessError("TIMEOUT", retryable=not gateway) from None
    if error:
        raise error
    return response
