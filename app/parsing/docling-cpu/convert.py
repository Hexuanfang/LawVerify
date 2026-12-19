"""使用默认 SDK 把单份本地文档输出为 Markdown。"""

import argparse
import sys
from pathlib import Path

from docling.document_converter import DocumentConverter


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    args = parser.parse_args()
    if not args.input.is_file():
        parser.error("找不到输入文件")
    if args.output and args.output.exists():
        parser.error("输出文件已存在")
    result = DocumentConverter().convert(args.input)
    text = result.document.export_to_markdown(traverse_pictures=True)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(text)
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(text)


if __name__ == "__main__":
    main()
