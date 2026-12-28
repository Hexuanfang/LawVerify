import os
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from .account import NoRedirect, server_origin
from .files import RequestError, read_object

RELEASE_QUERY_TIMEOUT_SECONDS = 300


def latest_release_version(platform, arch):
    if (platform, arch) not in {("win32", "x64"), ("darwin", "x64"), ("darwin", "arm64")}:
        return None
    origin = server_origin(os.environ.get("LAWVERIFY_ACCOUNT_URL", "").strip() or "https://lawverify.zhijing.fun", localhost=True)
    query = urlencode({"platform": platform, "arch": arch, "channel": "stable"})
    request = Request(f"{origin}/api/web/releases/latest?{query}", headers={"Accept": "application/json"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=RELEASE_QUERY_TIMEOUT_SECONDS) as response:
            raw = response.read(262145)
        if len(raw) > 262144:
            raise ValueError
        envelope = read_object(raw)
        if envelope.get("success") is not True or "data" not in envelope:
            raise ValueError
        release = envelope["data"]
        if release is None:
            return None
        if (release.get("platform"), release.get("arch"), release.get("channel")) != (platform, arch, "stable"):
            return None
        version = release.get("version")
        if not isinstance(version, str) or len(version) > 64:
            raise ValueError
        return version
    except (URLError, OSError, ValueError, AttributeError):
        raise RequestError("暂时无法查询系统更新。") from None
