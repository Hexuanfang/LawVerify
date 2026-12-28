import json
import re
from contextlib import suppress
from copy import deepcopy
from errno import ETIMEDOUT
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from .http import NoRedirect, PreSendHTTPSHandler, gateway_rejection
from evidence_harness.core.contracts import HarnessError, get_object, require


MAX_BODY = 2_000_000
INITIALIZE_MAX_SECONDS = 8
INITIALIZED_MAX_SECONDS = 5
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
QUOTA_EXHAUSTED = "MCP_QUOTA_EXHAUSTED"
_QUOTA = re.compile(
    r"(?:积分|余额|额度|配额).{0,14}(?:不足|耗尽|用完|用尽|超出|为\s*0)|"
    r"(?:超出|耗尽|用完)[^，。；]{0,14}(?:积分|余额|额度|配额)|"
    r"(?:insufficient|out of)[ _-]+(?:api |account )?(?:credits?|quota|balance)|"
    r"(?:credits?|quota|balance)[ _-]+(?:is )?(?:exhausted|exceeded|insufficient|depleted)",
    re.IGNORECASE,
)


def _quota_message(value):
    if isinstance(value, str):
        return _QUOTA.search(value) is not None
    if not isinstance(value, dict):
        return False
    for key in ("message", "msg", "error", "detail", "reason", "description", "data"):
        nested = value.get(key)
        if isinstance(nested, str) and _QUOTA.search(nested):
            return True
        if isinstance(nested, dict) and any(isinstance(nested.get(field), str) and _QUOTA.search(nested[field])
                                             for field in ("message", "msg", "reason", "detail")):
            return True
    return False


def _sse(response, message_id, deadline):
    block, length = [], 0
    while monotonic() < deadline:
        line = response.readline(MAX_BODY + 1)
        if not line:
            break
        length += len(line)
        require(length <= MAX_BODY, "MCP_RESPONSE_TOO_LARGE")
        line = line.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            payload = line[5:]
            block.append(payload[1:] if payload.startswith(b" ") else payload)
        elif not line and block:
            if b"".join(block).strip():
                event = json.loads(b"\n".join(block).decode("utf-8"))
                if isinstance(event, dict) and event.get("id") == message_id:
                    return event
            block.clear()
    raise HarnessError("MCP_TIMEOUT" if monotonic() >= deadline else "MCP_INCOMPLETE_RESPONSE")


def exchange(url, headers, payload, deadline, method="POST"):
    timeout = deadline - monotonic()
    if timeout <= 0:
        failure = HarnessError("MCP_TIMEOUT")
        failure.before_send = True
        raise failure
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = Request(url, data=data, headers=headers, method=method)
    gateway = "X-Ai-Request-Id" in headers
    handlers = [NoRedirect()]
    if gateway and url.startswith("https://"):
        handlers.append(PreSendHTTPSHandler())
    try:
        with build_opener(*handlers).open(request, timeout=timeout) as response:
            session = response.headers.get("Mcp-Session-Id")
            if payload is None or "id" not in payload:
                require(monotonic() < deadline, "MCP_TIMEOUT")
                return None, session
            content_type = response.headers.get_content_type()
            if content_type == "text/event-stream":
                body = _sse(response, payload["id"], deadline)
            else:
                require(content_type == "application/json", "MCP_INVALID_RESPONSE")
                raw = response.read(MAX_BODY + 1)
                require(len(raw) <= MAX_BODY, "MCP_RESPONSE_TOO_LARGE")
                body = json.loads(raw.decode("utf-8"))
            require(monotonic() < deadline, "MCP_TIMEOUT")
            return body, session
    except HTTPError as error:
        status = error.code
        with error:
            if "X-Ai-Request-Id" in headers:
                rejection = gateway_rejection(error, headers["X-Ai-Request-Id"])
                if rejection is not None:
                    raise rejection from None
        names = {401: "MCP_ACCESS_DENIED", 403: "MCP_ACCESS_DENIED", 408: "MCP_TIMEOUT",
                 429: "MCP_RATE_LIMITED", 404: "MCP_ENDPOINT_OR_SESSION_UNAVAILABLE"}
        raise HarnessError(names.get(status, "MCP_HTTP_ERROR")) from None
    except TimeoutError as error:
        failure = HarnessError("MCP_TIMEOUT")
        failure.before_send = gateway and getattr(error, "before_send", False)
        raise failure from None
    except URLError as error:
        reason = error.reason
        timed_out = (isinstance(reason, TimeoutError) or getattr(reason, "errno", None) == ETIMEDOUT
                     or getattr(reason, "winerror", None) == 10060)
        failure = HarnessError("MCP_TIMEOUT" if timed_out else "MCP_UNAVAILABLE")
        failure.before_send = gateway and (getattr(reason, "before_send", False) or
                                           isinstance(reason, ConnectionRefusedError))
        raise failure from None
    except OSError as error:
        failure = HarnessError("MCP_UNAVAILABLE")
        failure.before_send = gateway and getattr(error, "before_send", False)
        raise failure from None
    except (ValueError, RecursionError):
        raise HarnessError("MCP_INVALID_RESPONSE") from None


class MCPConnection:
    def __init__(self, url, token, deadline, transport=exchange):
        self.url, self.deadline, self.transport = url, deadline, transport
        self.headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream"}
        self.request_id = 0
        self._stable_tools = False
        self._tool_directory = None

    def __enter__(self):
        initialize_deadline = min(self.deadline, monotonic() + INITIALIZE_MAX_SECONDS)
        params = {"protocolVersion": PROTOCOLS[0], "capabilities": {},
                  "clientInfo": {"name": "evidence-harness", "version": "1"}}
        try:
            result, session = self._request("initialize", params, deadline=initialize_deadline)
        except HarnessError as error:
            if error.code not in {"MCP_TIMEOUT", "MCP_UNAVAILABLE"} or monotonic() >= initialize_deadline:
                raise
            result, session = self._request("initialize", params, deadline=initialize_deadline)
        protocol = result.get("protocolVersion")
        require(protocol in PROTOCOLS, "MCP_UNSUPPORTED_PROTOCOL")
        capabilities = result.get("capabilities")
        tools = capabilities.get("tools") if isinstance(capabilities, dict) else None
        # 仅在供应商明确声明工具能力且未声明目录变化通知时复用完整目录。
        self._stable_tools = isinstance(tools, dict) and tools.get("listChanged", False) is False
        self._tool_directory = None
        self.headers["MCP-Protocol-Version"] = protocol
        if session is not None:
            require(isinstance(session, str) and 0 < len(session) <= 4096
                    and all(33 <= ord(char) <= 126 for char in session), "MCP_INVALID_SESSION")
            self.headers["MCP-Session-Id"] = session
        try:
            self.transport(self.url, self.headers.copy(), {"jsonrpc": "2.0", "method": "notifications/initialized"},
                           min(self.deadline, monotonic() + INITIALIZED_MAX_SECONDS))
        except HarnessError:
            self._close_session()
            raise
        return self

    def __exit__(self, exc_type, exc, traceback):
        self._close_session()

    def _close_session(self):
        if "MCP-Session-Id" in self.headers and self.deadline > monotonic():
            with suppress(HarnessError):
                self.transport(self.url, self.headers.copy(), None, min(self.deadline, monotonic() + 0.5),
                               method="DELETE")

    def _request(self, method, params, *, deadline=None):
        self.request_id += 1
        message = {"jsonrpc": "2.0", "id": self.request_id, "method": method, "params": params}
        body, session = self.transport(self.url, self.headers.copy(), message,
                                       self.deadline if deadline is None else deadline)
        body = get_object(body, "MCP_INVALID_RESPONSE")
        require(body.get("jsonrpc") == "2.0" and type(body.get("id")) is int and body["id"] == self.request_id,
                "MCP_INVALID_RESPONSE")
        if "error" in body:
            raise HarnessError(QUOTA_EXHAUSTED if _quota_message(body["error"]) else "MCP_RPC_ERROR")
        return get_object(body.get("result"), "MCP_INVALID_RESPONSE"), session

    def tool(self, name, arguments):
        result, _ = self._request("tools/call", {"name": name, "arguments": arguments})
        structured = result.get("structuredContent")
        content = result.get("content", [])
        if result.get("isError") is True:
            quota = _quota_message(structured) or (isinstance(content, list) and any(
                isinstance(item, dict) and item.get("type") == "text" and _quota_message(item.get("text"))
                for item in content))
            raise HarnessError(QUOTA_EXHAUSTED if quota else "MCP_TOOL_ERROR")
        if isinstance(structured, dict):
            require(not (structured.get("success") is False and _quota_message(structured)), QUOTA_EXHAUSTED)
            return structured
        require(isinstance(content, list), "MCP_INVALID_TOOL_CONTENT")
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                try:
                    body = json.loads(item["text"])
                except (ValueError, RecursionError):
                    continue
                if isinstance(body, dict):
                    require(not (body.get("success") is False and _quota_message(body)), QUOTA_EXHAUSTED)
                    return body
        raise HarnessError("MCP_INVALID_TOOL_CONTENT")

    def tools(self):
        if self._tool_directory is not None:
            return deepcopy(self._tool_directory)
        result, _ = self._request("tools/list", {})
        tools = result.get("tools")
        require(isinstance(tools, list), "MCP_INVALID_TOOL_CONTENT")
        directory = {item["name"]: item for item in tools
                     if isinstance(item, dict) and isinstance(item.get("name"), str)}
        if (self._stable_tools and directory and not result.get("nextCursor") and len(directory) == len(tools)
                and all(isinstance(item.get("inputSchema"), dict) for item in directory.values())):
            self._tool_directory = deepcopy(directory)
        return directory
