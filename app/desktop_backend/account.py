import ipaddress
import json
import os
import socket
import ssl
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from .files import RequestError, encode


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def account_opener(origin):
    # macOS 随包 Python 的 OpenSSL 根证书文件可能与系统钥匙串不同。
    if (sys.platform == "darwin" and origin.startswith("https://")
            and not any(key in os.environ for key in ("SSL_CERT_FILE", "SSL_CERT_DIR"))):
        try:
            from truststore import SSLContext
        except ImportError:
            pass  # 兼容未安装随包依赖的外置开发解释器。
        else:
            return build_opener(NoRedirect(), HTTPSHandler(context=SSLContext(ssl.PROTOCOL_TLS_CLIENT)))
    return build_opener(NoRedirect())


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
        value = json.loads(payload)
        action = value["action"]
        if action not in ("profile", "login", "register", "sms/send", "phone/login", "phone/register", "logout"):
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
    request = Request(f"{origin}/api/account/{action}", body, headers, method="GET" if action == "profile" else "POST")
    try:
        try:
            response = account_opener(origin).open(request, timeout=12)
        except HTTPError as error:
            response = error
        with response:
            raw = response.read(262145)
            status = response.code
    except (URLError, OSError, ValueError) as error:
        cause = error.reason if isinstance(error, URLError) else error
        if isinstance(cause, ssl.SSLCertVerificationError):
            message = "平台账号服务证书校验失败，请检查本机日期和证书信任配置。"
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
        return {"status": status, "envelope": json.loads(raw)}
    except ValueError:
        raise RequestError("平台账号服务返回了无效回执，请稍后重试。") from None
