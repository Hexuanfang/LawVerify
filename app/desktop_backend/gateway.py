"""桌面进程只使用已登录帐号绑定的云网关。"""

import os

from .account import server_origin
from .files import RequestError


def desktop_gateway():
    return os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") == "1"


def gateway_origin():
    return server_origin(os.environ.get("LAWVERIFY_CLOUD_URL", ""), localhost=True)


def gateway_token():
    token = os.environ.get("LAWVERIFY_CLOUD_TOKEN", "")
    if not token or not all(33 <= ord(char) <= 126 for char in token):
        raise RequestError("请登录 LawVerify 账号后使用在线核验。")
    return token
