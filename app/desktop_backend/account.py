import ipaddress
import os
import socket
import ssl
import sys
from http.client import HTTPSConnection
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from .files import RequestError, encode, read_object


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HandshakeRetryHTTPSConnection(HTTPSConnection):
    def connect(self):
        started = monotonic()
        try:
            super().connect()
        except ssl.SSLEOFError as error:
            # 此时 HTTP 请求尚未发送，可在兼容握手模式下重新建立连接。
            if self.sock is not None:
                self.sock.close()
                self.sock = None
            if isinstance(self.timeout, (int, float)):
                remaining = self.timeout - (monotonic() - started)
                if remaining <= 0:
                    raise
                self.timeout = remaining
            context = ssl.create_default_context()
            try:
                context.set_ecdh_curve("X25519")
            except (ValueError, ssl.SSLError):
                raise error from None
            context.set_alpn_protocols(["http/1.1"])
            self._context = context
            super().connect()


class HandshakeRetryHTTPSHandler(HTTPSHandler):
    def https_open(self, request):
        return self.do_open(HandshakeRetryHTTPSConnection, request, context=self._context)


def server_origin(address, *, localhost=False):
    try:
        url = urlsplit(address.strip())
        host = url.hostname
        _ = url.port
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = localhost and host == "localhost"
        if (not host or url.username is not None or url.password is not None or url.path not in ("", "/")
                or url.query or url.fragment or "?" in address or "#" in address or "\\" in address
                or not (url.scheme == "https" or url.scheme == "http" and loopback)):
            raise ValueError
        return f"{url.scheme}://{url.netloc}"
    except ValueError:
        raise RequestError("平台服务地址无效，须使用 HTTPS 或本机回环地址。") from None


def run_account(stream):
    payload = stream.read(16385)
    try:
        if len(payload) > 16384:
            raise ValueError
        value = read_object(payload)
        action = value["action"]
        if action not in ("profile", "entitlements", "login", "register", "sms/send", "phone/login", "phone/register", "logout"):
            raise RequestError("不支持的平台账号操作。")
        token = value.get("token", "")
        if not isinstance(token, str) or any(not 33 <= ord(char) < 127 for char in token):
            raise ValueError
    except (TypeError, KeyError, ValueError) as error:
        if isinstance(error, RequestError):
            raise
        raise RequestError("无效的平台账号请求。") from None
    origin = server_origin(os.environ.get("LAWVERIFY_ACCOUNT_URL", "").strip() or "https://lawverify.zhijing.fun", localhost=True)
    body = encode(value["body"]) if "body" in value else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(f"{origin}/api/account/{action}", body, headers,
                      method="GET" if action in ("profile", "entitlements") else "POST")
    try:
        try:
            handlers = [NoRedirect()]
            if sys.platform == "darwin" and origin.startswith("https://"):
                handlers.append(HandshakeRetryHTTPSHandler())
            response = build_opener(*handlers).open(request, timeout=12)
        except HTTPError as error:
            response = error
        with response:
            raw = response.read(262145)
            status = response.code
    except (URLError, OSError, ValueError) as error:
        cause = error.reason if isinstance(error, URLError) else error
        if isinstance(cause, ssl.SSLCertVerificationError):
            message = "平台账号服务证书校验失败，请检查本机日期和证书信任配置。"
        elif isinstance(cause, ssl.SSLEOFError):
            message = "平台账号服务安全连接被提前关闭，请检查网络和代理设置。"
        elif isinstance(cause, ssl.SSLError):
            message = "平台账号服务安全连接失败，请检查本机网络和代理设置。"
        elif isinstance(cause, socket.gaierror):
            message = "平台账号服务域名解析失败，请检查本机网络和 DNS 设置。"
        elif isinstance(cause, TimeoutError):
            message = "平台账号服务连接超时，请检查网络后重试。"
        else:
            message = "暂时无法连接平台账号服务，请稍后重试。"
        raise RequestError(message) from None
    try:
        if len(raw) > 262144:
            raise ValueError
        envelope = read_object(raw)
        if type(envelope.get("success")) is not bool:
            raise ValueError
        return {"status": status, "envelope": envelope}
    except ValueError:
        raise RequestError("平台账号服务返回了无效回执，请稍后重试。") from None
