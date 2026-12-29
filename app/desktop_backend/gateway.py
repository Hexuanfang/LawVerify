"""桌面进程只使用已登录帐号绑定的云网关。"""

import json
import os
import re
from base64 import urlsafe_b64decode
from hashlib import sha256
from http.client import HTTPException

from .account import server_origin
from .files import RequestError


_HTTP_ERROR_PREFIX = "LAWVERIFY_AI_HTTP_ERROR"
_HTTP_ERROR_RECORD = re.compile(
    rb"LAWVERIFY_AI_HTTP_ERROR ([0-9]{3}) ([A-Z_]+|-) "
    rb"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
)
_HTTP_ERROR_MESSAGES = {
    "POINTS_INSUFFICIENT": "当前积分不足，请先充值后重试。",
    "UNAUTHORIZED": "请重新登录 LawVerify 后重试。",
    "INVALID_TOKEN": "登录已失效，请重新登录 LawVerify 后重试。",
    "FORBIDDEN": "当前账号没有在线核验权限，请核对账号权限。",
    "AI_CONCURRENCY_LIMIT": "当前分析任务较多，请稍后重试。",
    "AI_MODEL_NOT_ALLOWED": "所选核验模型不可用，请联系平台管理员。",
    "AI_GATEWAY_DISABLED": "云端智能分析服务尚未启用，请联系平台管理员。",
    "AI_NOT_CONFIGURED": "云端智能分析服务尚未配置，请联系平台管理员。",
    "AI_CONFIG_INVALID": "云端智能分析服务配置异常，请联系平台管理员。",
    "AI_DATABASE_REQUIRED": "云端账务服务尚未配置，请联系平台管理员。",
    "AI_UPSTREAM_FAILED": "云端模型服务暂不可用，请稍后重试。",
    "AI_EMPTY_RESPONSE": "云端模型未返回有效内容，请稍后重试。",
    "AI_REQUEST_ID_REQUIRED": "云端分析请求编号无效，请联系平台管理员。",
    "AI_REQUEST_DUPLICATE": "云端分析请求已处理，请重新发起核验。",
    "VALIDATION_ERROR": "云端分析请求参数无效，请联系平台管理员。",
    "INTERNAL_ERROR": "云端智能分析服务异常，请稍后重试。",
}


class GatewayHTTPError(ValueError):
    """仅传递已知的网关错误类别及本次请求编号。"""

    def __init__(self, status, request_id, code=None):
        self.status = status
        self.request_id = request_id
        self.code = code if isinstance(code, str) and code in _HTTP_ERROR_MESSAGES else None
        detail = _HTTP_ERROR_MESSAGES.get(self.code)
        if detail is None:
            if status == 401:
                detail = _HTTP_ERROR_MESSAGES["UNAUTHORIZED"]
            elif status == 403:
                detail = _HTTP_ERROR_MESSAGES["FORBIDDEN"]
            elif status == 429 or status >= 500:
                detail = "云端智能分析服务暂不可用，请稍后重试。"
            else:
                detail = "云端智能分析请求失败，请联系平台管理员。"
        self.detail = detail
        category = f"（{self.code}）" if self.code else ""
        super().__init__(f"Qwen 模型网关返回 HTTP {status}{category}。{detail}请求编号 {request_id}。")

    @classmethod
    def from_response(cls, response, request_id):
        try:
            raw = response.read(8193)
            code = json.loads(raw).get("error", {}).get("code") if len(raw) <= 8192 else None
        except (OSError, HTTPException, ValueError, AttributeError, RecursionError):
            code = None
        return cls(response.status, request_id, code)

    def record(self):
        return f"{_HTTP_ERROR_PREFIX} {self.status} {self.code or '-'} {self.request_id}"


def reported_gateway_http_error(stderr):
    for line in reversed(stderr.splitlines()):
        match = _HTTP_ERROR_RECORD.fullmatch(line)
        if match:
            status, code, request_id = match.groups()
            return GatewayHTTPError(int(status), request_id.decode("ascii"), code.decode("ascii"))
    return None


def desktop_gateway():
    return os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") == "1"


def authorization_identity(token):
    """已登录桌面账号的复用边界包含用户、组织、成员身份及角色。"""
    try:
        part = token.split(".")[1]
        claims = json.loads(urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        scope = [claims[key] for key in ("sub", "organizationId", "membershipId", "role")]
        if all(isinstance(value, str) and value for value in scope):
            return sha256(json.dumps(scope, separators=(",", ":")).encode()).hexdigest()
    except (IndexError, KeyError, TypeError, ValueError, UnicodeError):
        pass
    return sha256(token.encode()).hexdigest()


def gateway_origin():
    return server_origin(os.environ.get("LAWVERIFY_CLOUD_URL", ""), localhost=True)


def gateway_token():
    token = os.environ.get("LAWVERIFY_CLOUD_TOKEN", "")
    if not token or not all(33 <= ord(char) <= 126 for char in token):
        raise RequestError("请登录 LawVerify 账号后使用在线核验。")
    return token
