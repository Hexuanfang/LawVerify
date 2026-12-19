"""单文件默认解析入口，自动执行已固定的混合 V3。"""

import argparse
import json
import os
from pathlib import Path
import sys
from uuid import uuid4


def main():
    os.environ["LAWVERIFY_DESKTOP_GATEWAY"] = "1"
    parser = argparse.ArgumentParser(description="Docling + GLM-OCR 混合 V3 解析")
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, help="新的解析记录目录")
    parser.add_argument("--local-only", action="store_true", help="本次不调用 GLM-OCR")
    parser.add_argument("--threads", type=int, choices=range(1, 17), default=4)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(root), str(root / "parsing" / "docling-cpu")]
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    from parsing.adapter.pipeline import VISUAL_SUFFIXES, digest_file
    from parsing.adapter.cache import parse_cached_visual

    try:
        path = args.source.resolve(strict=True)
        if not path.is_file() or path.suffix.lower() not in VISUAL_SUFFIXES:
            raise ValueError("V3 单文件入口支持 PDF、PNG、JPEG、WEBP")
        if not 0 < path.stat().st_size <= 100 * 1024**2:
            raise ValueError("文件为空或超过 100 MiB")
        digest = digest_file(path)
        output = (args.output or root.parent / ".work" / "ocr-v3" / f"{digest}-{uuid4().hex}").resolve()
        if output.exists():
            raise ValueError("解析记录目录已存在")
        kind = "PDF" if path.suffix.lower() == ".pdf" else "IMAGE"
        if kind == "IMAGE":
            from PIL import Image
            from docling.utils.image_utils import check_image_pixels

            with Image.open(path) as image:
                check_image_pixels(image.size, 24_000_000)
        def convert():
            from docling.datamodel.base_models import InputFormat
            from parsing.adapter.engine import make_converter

            return make_converter(args.threads, formats=(InputFormat[kind],)).convert(
                path, raises_on_error=False, max_file_size=100 * 1024**2, max_num_pages=500)
        cached = parse_cached_visual(path, digest, convert, output, threads=args.threads, cloud=not args.local_only)
        print(json.dumps({"policy_version": cached.regions["policy_version"], "status": cached.status,
                          "source_sha256": digest, "result": str(output / "result.json")}, ensure_ascii=False))
        return 0 if cached.status in {"success", "needs_review"} else 1
    except (ValueError, OSError, ImportError) as exc:
        print(f"解析失败。{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
