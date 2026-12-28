"""常驻解析子进程，复用原生格式解析器与 GLM-OCR 缓存。"""

import sys
from contextlib import redirect_stdout
from pathlib import Path

from .files import MAX_MESSAGE, STAGED, encode, is_digest, read_object


def main():
    from document_review.desktop_parse import parse_material

    staging = Path(sys.argv[1]).resolve(strict=True)
    output = sys.stdout.buffer

    def write(value):
        raw = encode(value)
        if len(raw) >= MAX_MESSAGE:
            raw = encode({"error": "本机解析回执超过大小限制。"})
        output.write(raw + b"\n")
        output.flush()

    with redirect_stdout(sys.stderr):
        for line in sys.stdin.buffer:
            try:
                request = read_object(line)
                name, digest = request["file"], request["sha256"]
                if (not STAGED.fullmatch(name) or not is_digest(digest)
                        or type(request.get("supplement", False)) is not bool
                        or type(request.get("cloud", False)) is not bool):
                    raise ValueError("invalid material")
                path = staging / name
                result = parse_material(path, digest, supplement=request.get("supplement", False), cloud=request.get("cloud") is True,
                                        progress=lambda done, total, phase: write({"progress": [done, total, phase]}))
                write({"result": result})
            except (OSError, ValueError, TypeError, KeyError, ImportError, RuntimeError) as error:
                # 只报告异常类别，避免将原件、用户目录或运行环境信息写入案卷。
                write({"error": f"本机解析任务失败（{type(error).__name__}），请核对运行环境或原件。"})
                # 解析异常后退出，下一份材料使用新的进程与模型状态。
                return


if __name__ == "__main__":
    main()
