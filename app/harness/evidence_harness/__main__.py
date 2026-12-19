import argparse
import json
import os
import sys
from pathlib import Path

from .adapters.qwen import Qwen
from .adapters.retrieval import LocalSearch
from evidence_harness.runtime.config import Settings
from evidence_harness.core.contracts import HarnessError, read_json
from .service import serve
from .verify import Verification


def write_result(result):
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))


def main(argv=None):
    os.environ["LAWVERIFY_DESKTOP_GATEWAY"] = "1"
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    parser = argparse.ArgumentParser(description="律师文书证据核验")
    commands = parser.add_subparsers(dest="command", required=True)
    verify = commands.add_parser("verify", help="核验一个 JSON 请求")
    verify.add_argument("--config", default="config.toml", help="操作方控制的 TOML 配置")
    verify.add_argument("--input", required=True, help="UTF-8 JSON 请求路径")
    service = commands.add_parser("serve", help="启动本机 HTTP 核验服务")
    service.add_argument("--config", default="config.toml", help="操作方控制的 TOML 配置")
    args = parser.parse_args(argv)
    if args.command == "serve":
        try:
            return serve(args.config)
        except HarnessError as error:
            print(error.code, file=sys.stderr)
            return 2
    try:
        settings = Settings.load(args.config)
        value = read_json(args.input, "INVALID_INPUT")
        if settings.allow_model_transfer:
            settings.model.key()
    except HarnessError as error:
        result = {
            "schema_version": 1, "run_id": None, "model_id": None, "run_status": "INVALID_INPUT",
            "summary": {"status": "INVALID_INPUT", "counts": {}, "incomplete": 0},
            "claims": [], "excluded_spans": [], "unprocessed_spans": [],
            "issues": [{"code": error.code, "stage": "startup"}],
        }
        write_result(result)
        return 2
    result = Verification(settings, Qwen(settings), LocalSearch(settings)).verify(value)
    write_result(result)
    return {"COMPLETE": 0, "INCOMPLETE": 1, "INVALID_INPUT": 2}[result["run_status"]]


if __name__ == "__main__":
    sys.exit(main())
