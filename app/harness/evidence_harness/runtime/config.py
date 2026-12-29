import math
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from ..core.contracts import Catalog, HarnessError, get_object, get_text, require


MODEL_CALL_MAX_SECONDS = 30
DESKTOP_MODEL_MAX_SECONDS = 75


def model_call_limit(endpoint):
    # 桌面网关可能在上游已完成计费后才送达完整响应。保留整批截止时间和更短的显式配置。
    if os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") == "1" and getattr(endpoint, "key_env", None) == "LAWVERIFY_CLOUD_TOKEN":
        return DESKTOP_MODEL_MAX_SECONDS
    return MODEL_CALL_MAX_SECONDS


@dataclass(frozen=True)
class Endpoint:
    url: str
    key_env: str
    timeout: float

    def key(self):
        return read_env_key(self.key_env)


@dataclass(frozen=True)
class Settings:
    model: Endpoint
    model_id: str
    retrieval: Endpoint
    catalog: Catalog
    allow_model_transfer: bool
    timeout: float

    @classmethod
    def load(cls, path):
        data, directory = read_config(path)
        return cls._from_config(data, directory)

    @classmethod
    def _from_config(cls, data, directory):
        code = "INVALID_CONFIG"
        require(set(data) <= {"model", "retrieval", "case", "run", "service", "legal_mcp"}, code)
        model = get_object(data.get("model"), code)
        retrieval = get_object(data.get("retrieval"), code)
        case = get_object(data.get("case"), code)
        run = get_object(data.get("run", {}), code)
        require(set(model) <= {"base_url", "name", "api_key_env", "timeout_seconds"}, code)
        require(set(retrieval) <= {"url", "api_key_env", "timeout_seconds"}, code)
        require(set(case) <= {"catalog", "allow_model_transfer"} and set(run) <= {"timeout_seconds"}, code)
        out = case.get("allow_model_transfer", False)
        require(type(out) is bool, code)
        model_id = get_text(model.get("name", "qwen3.8-flash"), code, 160)
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*", model_id) is not None, code)
        gateway = os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") == "1"
        if gateway:
            out = out and bool(os.environ.get("LAWVERIFY_CLOUD_TOKEN"))
            base = ""
            if out:
                from desktop_backend.gateway import gateway_origin
                from desktop_backend.files import RequestError
                try:
                    base = gateway_origin() + "/api/ai"
                except RequestError:
                    raise HarnessError("INVALID_GATEWAY_URL") from None
            key_env = "LAWVERIFY_CLOUD_TOKEN"
        else:
            base = checked_url(model.get("base_url"), local=False, required=out).rstrip("/")
            key_env = env_name(model.get("api_key_env", "DASHSCOPE_API_KEY"))
        model_url = base if not base or base.endswith("/chat/completions") else base + "/chat/completions"
        model_endpoint = Endpoint(
            model_url,
            key_env,
            timeout(model.get("timeout_seconds", 30)),
        )
        retrieval_endpoint = Endpoint(
            checked_url(retrieval.get("url"), local=True, required=True),
            env_name(retrieval.get("api_key_env", "LOCAL_SEARCH_TOKEN")),
            timeout(retrieval.get("timeout_seconds", 5)),
        )
        catalog = Catalog.load(directory / get_text(case.get("catalog"), code, 1024))
        return cls(model_endpoint, model_id, retrieval_endpoint, catalog, out,
                   timeout(run.get("timeout_seconds", 90)))


def read_config(path):
    try:
        path = Path(path).resolve()
        with path.open("rb") as stream:
            return tomllib.load(stream), path.parent
    except (OSError, ValueError):
        raise HarnessError("INVALID_CONFIG") from None


def checked_url(value, *, local, required):
    code = "INVALID_ENDPOINT_URL"
    if not required and value == "":
        return ""
    raw = get_text(value, code, 2048)
    require(raw.isascii() and all(33 <= ord(char) <= 126 for char in raw) and "\\" not in raw, code)
    try:
        url = urlsplit(raw)
        _ = url.port
        require(url.hostname and url.username is None and url.password is None
                and not (url.query or url.fragment), code)
    except ValueError:
        raise HarnessError(code) from None
    if local:
        require(url.scheme in {"https", "http"} and url.hostname in {"127.0.0.1", "::1", "localhost"}, code)
    else:
        require(url.scheme == "https", code)
    return raw


def env_name(value):
    value = get_text(value, "INVALID_API_KEY_ENV", 128)
    require(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value) is not None, "INVALID_API_KEY_ENV")
    return value


def read_env_key(name):
    key = os.environ.get(name, "")
    require(bool(key) and len(key) <= 4096 and key.isascii() and all(
        33 <= ord(char) <= 126 for char in key
    ), "MISSING_OR_INVALID_API_KEY")
    return key


def timeout(value):
    require(type(value) in {int, float} and 0 < value <= 300 and math.isfinite(value), "INVALID_TIMEOUT")
    return float(value)
