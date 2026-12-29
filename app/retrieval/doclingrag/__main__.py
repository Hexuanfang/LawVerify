import argparse
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

from .index import (
    DEFAULT_LIMIT,
    STRUCTURED_INDEX_VERSION,
    open_index,
    search,
)

_TERMINAL_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def json_evidence(result):
    return json.dumps(
        [
            {
                "source": row.source,
                "position": row.position,
                "pages": row.pages,
                "text": row.text,
            }
            for row in result.matches
        ],
        ensure_ascii=False,
    )


def _query_models(db):
    from .neural import bundled_models

    structured = db.execute("PRAGMA user_version").fetchone()[0] == STRUCTURED_INDEX_VERSION
    # 交互式结构化检索的短查询以小线程预算降低争用，文书批量关联另有明确线程预算。
    models = bundled_models(direct_query=True) if structured else bundled_models()
    if structured:
        # 结构化索引直接核验混合召回的候选，重排不会补回缺失的事实或出处。
        models["reranker"] = None
    return models


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="python -m doclingrag", description="离线原文检索"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="从本地文档建库")
    build.add_argument("--corpus", type=Path, required=True)
    build.add_argument("--manifest", type=Path, help="授权案卷的材料与版本清单")
    build.add_argument(
        "--threads", type=int, default=4, help="CPU 推理和 PDF 解码线程数，默认 4"
    )
    query = commands.add_parser("query", help="返回原文和出处")
    query.add_argument("text", nargs="?", help="省略时逐行读取问题，返回 JSONL")
    query.add_argument("--json", action="store_true", help="输出证据数组")
    query.add_argument("--source", help="与建库目录相对的文件路径")
    evaluation = commands.add_parser("evaluate", help="用人工标注评测检索精确率")
    evaluation.add_argument("--dataset", type=Path, required=True)
    serve = commands.add_parser("serve", help="启动本机版本化证据检索")
    serve.add_argument("--port", type=int, default=8765)
    for command in (build, query, evaluation, serve):
        command.add_argument("--index", type=Path, required=True)
    for command in (query, evaluation):
        command.add_argument(
            "--limit", type=int, choices=range(1, 21), default=DEFAULT_LIMIT
        )
    args = parser.parse_args()

    try:
        if args.command == "build":
            os.environ["LAWVERIFY_DESKTOP_GATEWAY"] = "1"
            from .build import build_index

            files, fragments = build_index(
                args.corpus,
                args.index,
                args.threads,
                version=STRUCTURED_INDEX_VERSION,
                manifest=args.manifest,
            )
            if args.manifest is not None:
                from .provenance import index_scope

                with open_index(args.index) as db:
                    print(json.dumps({"files": files, "fragments": fragments, "scope": index_scope(db)},
                                     ensure_ascii=False))
            else:
                print(f"已建库，{files} 份文件，{fragments} 个片段。")
            return 0

        if args.command == "serve":
            from .http_search import create_server

            if not 1 <= args.port <= 65535:
                raise ValueError("端口须为 1–65535。")
            with create_server(args.index, os.environ.get("LOCAL_SEARCH_TOKEN", ""), args.port) as server:
                print(f"证据检索服务监听 http://127.0.0.1:{args.port}/search", file=sys.stderr, flush=True)
                server.serve_forever()
            return 0

        with open_index(args.index) as db:
            models = _query_models(db)
            if args.command == "query":
                if args.text is None:
                    for line in sys.stdin:
                        if line.strip():
                            result = search(
                                db, line.strip(), args.limit, args.source, **models
                            )
                            print(json_evidence(result), flush=True)
                    return 0
                result = search(db, args.text, args.limit, args.source, **models)
                if args.json:
                    print(json_evidence(result))
                    return 0
                for i, item in enumerate(result.matches):
                    if i:
                        print()
                    print(_TERMINAL_CONTROL.sub("", item.text))
                    citation = _TERMINAL_CONTROL.sub(
                        "", item.citation.replace("\n", "\\n").replace("\t", "\\t")
                    )
                    print(f"出处　{citation}")
                return 0

            from .evaluate import evaluate

            report = evaluate(db, args.dataset, args.limit, **models)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["passed"] else 1
    except (ImportError, OSError, ValueError, sqlite3.Error) as exc:
        print(f"操作失败。{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已取消。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
