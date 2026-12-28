"""桌面核验子进程只报告稳定的异常类别，避免泄露案卷内容和网关回执。"""

import re
import sqlite3
import ssl


_PREFIX = "LAWVERIFY_ASSOCIATION_ERROR"
_RECORD = re.compile(rb"LAWVERIFY_ASSOCIATION_ERROR ([A-Z_]+)")
UNCONFIRMED_REQUEST = "上次模型请求状态待确认。请核对网关请求及账务记录后再继续核验。"
VISUAL_CACHE_MISS = "本机缺少可复用的视觉材料解析结果。请在材料整理中核对原件及解析状态，确认授权后再进行在线解析。"
_MESSAGES = {
    "VISUAL_CACHE_MISS": VISUAL_CACHE_MISS,
    "CASE_BUDGET_EXCEEDED": "本次请求将超过案卷积分预算，已停止发送。",
    "CASE_BUDGET_ACCOUNT_MISMATCH": "案卷预算绑定的账号与当前账号不同，已停止发送。",
    "CASE_BALANCE_INSUFFICIENT": "当前积分余额不足，已停止发送。",
    "CASE_QUOTE_UNAVAILABLE": "无法取得有效积分报价，已停止发送。",
    "MODEL_REQUEST_UNCONFIRMED": UNCONFIRMED_REQUEST,
    "RETRY_RECEIPT_MISSING": "原核验回执不可用，请在历次核验中核对当前文书与轮次。",
    "RETRY_RUNTIME_CHANGED": "本机核验版本与原回执不匹配，请核对桌面版本及配套后端后重试。",
    "RETRY_DEPENDENCIES_CHANGED": "原回执无法完整复用，请核对文书、证据范围及专项配置。",
    "MODEL_TIMEOUT": "云端段落筛选请求超时，请继续核验重试未完成批次。",
    "MODEL_TLS_ERROR": "云端段落筛选 HTTPS 证书校验失败，请检查网络与本机证书配置。",
    "MODEL_CONNECTION_ERROR": "云端段落筛选连接中断，已保留完成的批次。请在网络恢复后继续核验。",
    "MODEL_RESPONSE_INVALID": "云端模型未完整标记本批待核段落，请继续核验重试未完成批次。",
    "MODEL_RESPONSE_LIMIT": "云端模型响应超过大小上限，请联系平台管理员。",
    "DEPENDENCY_MISSING": "本机文书关联缺少运行依赖，请检查桌面运行时或重新构建。",
    "LOCAL_FILE_ERROR": "本机文书关联资料读写失败，请检查磁盘、权限及案卷状态。",
    "LOCAL_INPUT_ERROR": "本机文书关联输入或产物校验失败，请核对当前案卷及文书版本后重试。",
}


RETRY_ERRORS = {"RETRY_RECEIPT_MISSING", "RETRY_RUNTIME_CHANGED", "RETRY_DEPENDENCIES_CHANGED"}


def association_error_code(error):
    if isinstance(error, ValueError) and str(error) == "没有可复用的解析结果，请授权整份材料进行在线解析。":
        return "VISUAL_CACHE_MISS"
    if getattr(error, "reason", None) in _MESSAGES:
        return error.reason
    if str(error) == "无法从本机 Qwen 模型网关读取响应":
        cause = error.__cause__
        if isinstance(cause, ssl.SSLCertVerificationError):
            return "MODEL_TLS_ERROR"
        if isinstance(cause, TimeoutError):
            return "MODEL_TIMEOUT"
        return "MODEL_CONNECTION_ERROR"
    if str(error) == "Qwen 回复须完整且唯一地标记本批段落":
        return "MODEL_RESPONSE_INVALID"
    if str(error) == "Qwen 模型网关响应过大":
        return "MODEL_RESPONSE_LIMIT"
    if isinstance(error, ImportError):
        return "DEPENDENCY_MISSING"
    if isinstance(error, (OSError, sqlite3.Error)):
        return "LOCAL_FILE_ERROR"
    return "LOCAL_INPUT_ERROR"


def association_error_record(error):
    return f"{_PREFIX} {association_error_code(error)}"


def reported_association_error(stderr, allowed=None):
    for line in reversed(stderr.splitlines()):
        match = _RECORD.fullmatch(line)
        if match:
            code = match.group(1).decode("ascii")
            if allowed is not None and code not in allowed:
                continue
            message = _MESSAGES.get(code)
            if message:
                return message
    return None
