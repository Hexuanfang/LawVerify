import argparse
import math
import os
import sqlite3
import sys
from datetime import date
from pathlib import Path

from .association import associate, build, json_bytes
from .docx import read_document
from .paragraph_marker import QwenParagraphMarker
from .review import finish


def screen_document(path, marker):
    document = read_document(path.resolve(strict=True))
    result = marker.mark(document)
    selection = result["paragraph_selection"]
    paragraphs = []
    for block in result["blocks"]:
        location = block["segments"][0]
        position = {key: location[key] for key in ("part", "body_index", "start", "end")}
        paragraphs.append({"id": block["id"], "text": block["text"], "position": position})
    return {
        "schema_version": 1,
        "document": {"name": document["file"], "sha256": document["sha256"]},
        "model": selection["model"],
        "summary": {
            "parsed_blocks": len(document["blocks"]),
            "examined_paragraphs": selection["examined"],
            "marked_paragraphs": selection["marked"],
            "skipped_paragraphs": selection["examined"] - selection["marked"],
        },
        "paragraphs": paragraphs,
        "limitations": [
            {"reason": item["reason"], "part": item["part"], "body_index": item.get("body_index"),
             "row": item.get("row"), "cell": item.get("cell"), "cell_paragraph": item.get("paragraph")}
            for item in document["limitations"]
        ],
    }


def main():
    os.environ["LAWVERIFY_DESKTOP_GATEWAY"] = "1"
    parser = argparse.ArgumentParser(description="解析原材料、智能分块、证据关联与二次核验")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("build", help="Docling 解析、输出并建库")
    ingest.add_argument("--corpus", type=Path, required=True)
    ingest.add_argument("--manifest", type=Path, required=True)
    ingest.add_argument("--threads", type=int, choices=range(1, 17), default=4)
    screening = commands.add_parser("screen", help="标记需要核验的 DOCX 段落")
    screening.add_argument("document", type=Path)
    link = commands.add_parser("associate", help="智能分块、检索与生成 Harness 证据关联")
    link.add_argument("document", type=Path)
    link.add_argument("--track", choices=("litigation", "arbitration"), required=True)
    link.add_argument("--stage", choices=("first_instance", "second_instance", "final_award"), required=True)
    link.add_argument("--event-date", type=date.fromisoformat)
    link.add_argument("--authority", type=Path, help="同案已确认的 Harness 快照")
    link.add_argument("--workers", type=int, choices=range(1, 17), default=4)
    link.add_argument("--top-k", type=int, choices=range(1, 21), default=5)
    verify = commands.add_parser("verify", help="调用 Harness 批量二次核验")
    verify.add_argument("--port", type=int, default=8766)
    verify.add_argument("--timeout", type=float, default=120.0)
    verify.add_argument("--result", type=Path)
    for item in (ingest, link, verify):
        item.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    exit_code = 0
    try:
        if args.command == "build":
            result = build(args.corpus, args.manifest, args.work, args.threads)
        elif args.command == "verify":
            if not 1 <= args.port <= 65535 or not math.isfinite(args.timeout) or args.timeout <= 0:
                raise ValueError("端口须为 1–65535，超时须为有限正数。")
            summary, output, incomplete = finish(args.work, args.port, os.environ.get("HARNESS_SERVICE_TOKEN", ""),
                                                  args.timeout, output=args.result)
            result = {"output": str(output), "summary": summary}
            exit_code = int(incomplete)
        else:
            marker = QwenParagraphMarker(os.environ.get("DOCUMENT_REVIEW_MODEL_BASE_URL", ""),
                                         os.environ.get("DOCUMENT_REVIEW_MODEL_TOKEN", ""))
            if args.command == "screen":
                result = screen_document(args.document, marker)
            else:
                if (args.track == "arbitration") != (args.stage == "final_award"):
                    raise ValueError("案件轨道和程序阶段不匹配。")
                result = associate(args.work, args.document, marker, {"track": args.track, "stage": args.stage},
                                   approved=args.authority, event_date=args.event_date.isoformat() if args.event_date else None,
                                   workers=args.workers, top_k=args.top_k,
                                   decomposition_context={"model_transfer_allowed": True})
    except (KeyError, TypeError, ImportError, OSError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f"操作失败。{error}\n")
    sys.stdout.buffer.write(json_bytes(result))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
