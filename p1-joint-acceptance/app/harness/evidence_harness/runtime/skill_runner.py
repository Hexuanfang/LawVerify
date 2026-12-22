import argparse
from contextlib import nullcontext
from pathlib import Path
from shutil import copyfileobj
import sys
import unittest
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from evidence_harness.adapters.http import NoRedirect
from evidence_harness.runtime.config import checked_url, env_name, read_config, read_env_key, timeout
from evidence_harness.core.contracts import HarnessError, get_object, require
from evidence_harness.service import DEFAULT_PORT, HOST, MAX_BODY, VERIFY_PATH
from evidence_harness.core.service_contracts import bounded_int


def service_request(config_path, url, data, *, stream):
    config, _ = read_config(config_path)
    code = "INVALID_SERVICE_CONFIG"
    service = get_object(config.get("service", {}), code)
    run = get_object(config.get("run", {}), "INVALID_CONFIG")
    port = bounded_int(service.get("port", DEFAULT_PORT), code, 1, 65_535)
    if url is None:
        url = f"http://{HOST}:{port}{VERIFY_PATH}"
    url = checked_url(url, local=url.startswith("http://"), required=True)
    require(urlsplit(url).path.endswith(VERIFY_PATH), "INVALID_ENDPOINT_URL")
    token = read_env_key(env_name(service.get("api_key_env", "HARNESS_SERVICE_TOKEN")))
    return Request(url, data=data, method="POST", headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if stream else "application/json",
    }), timeout(run.get("timeout_seconds", 90)) + 15


def forward_events(response):
    event = terminal = None
    for line in response:
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
        if line.startswith(b"event:"):
            event = line.partition(b":")[2].strip()
        elif not line.strip():
            if event in {b"result", b"error"}:
                terminal = event
            event = None
    if terminal == b"result":
        return 0
    print("VERIFY_STREAM_ERROR" if terminal == b"error" else "VERIFY_STREAM_INCOMPLETE", file=sys.stderr)
    return 1 if terminal == b"error" else 2


def evaluate(skill_dir, project):
    sys.path.insert(0, str(project / "tests"))
    from test_harness_skills import HarnessSkillTests

    case = HarnessSkillTests("test_each_skill_runs_through_verify")
    case.selected_skill = skill_dir.name
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([case]))
    return 0 if result.wasSuccessful() else 1


def main(skill_dir, argv=None):
    project = skill_dir.parents[2]
    parser = argparse.ArgumentParser(description=f"运行 {skill_dir.name} 的核验请求或独立评测。")
    parser.add_argument("request", nargs="?", help="UTF-8 JSON 文件，或 - 从 stdin 读取。")
    parser.add_argument("--eval", action="store_true", help="使用本包合成场景本地验收。")
    parser.add_argument("--config", type=Path, help="现有 Harness 配置文件。")
    parser.add_argument("--url", help="已授权的完整 /v2/verify URL。默认使用配置的本机端口。")
    parser.add_argument("--stream", action="store_true", help="透传 SSE 进度和终态。")
    args = parser.parse_args(argv)
    if args.eval:
        if args.request is not None or args.config or args.url or args.stream:
            parser.error("--eval 单独使用。")
        return evaluate(skill_dir, project)
    if args.request is None:
        parser.error("提供 JSON 请求，或使用 --eval。")
    try:
        source = nullcontext(sys.stdin.buffer) if args.request == "-" else Path(args.request).open("rb")
        with source as handler:
            data = handler.read(MAX_BODY + 1)
        require(len(data) <= MAX_BODY, "REQUEST_TOO_LARGE")
        req, budget = service_request(args.config or project / "config.toml", args.url, data, stream=args.stream)
    except OSError:
        print("REQUEST_FILE_UNAVAILABLE", file=sys.stderr)
        return 2
    except HarnessError as error:
        print(error.code, file=sys.stderr)
        return 2

    direct = urlsplit(req.full_url).hostname in {"127.0.0.1", "::1", "localhost"}
    handlers = (NoRedirect(), ProxyHandler({})) if direct else (NoRedirect(),)
    try:
        try:
            response = build_opener(*handlers).open(req, timeout=budget)
        except HTTPError as error:
            response = error
        with response:
            if (response.code == 200 and args.stream
                    and response.headers.get_content_type() == "text/event-stream"):
                return forward_events(response)
            copyfileobj(response, sys.stdout.buffer)
            if response.code != 200:
                print(f"HTTP_{response.code}", file=sys.stderr)
                return 1
    except (URLError, OSError):
        print("VERIFY_CONNECTION_FAILED", file=sys.stderr)
        return 2
    return 0
