"""常驻解析子进程，复用原生格式解析器与 GLM-OCR 缓存。"""

import sys
from contextlib import redirect_stdout
from pathlib import Path

from .files import MAX_MESSAGE, STAGED, encode, is_digest, read_object


# 只允许解析器中固定的业务提示进入案卷。第三方异常可能带有原件内容、路径或账号信息。
_PUBLIC_ERRORS = {
    "当前解析器不支持此文件格式。", "材料为空或超过 100 MiB。", "DOCX 原件已变化。",
    "解析文本超过 20,000 个分段，请分段导入。", "解析文本超过 20,000 个分段或 500,000 字符，请分段导入。",
    "无法读取 DOCX 正文，文书可能已损坏或加密", "DOCX 主文档格式不受支持", "DOCX 缺少正文部件",
    "DOCX 正文含不支持的 XML 文档类型声明", "DOCX 正文超过 16 MiB 读取上限",
    "原件页面尺寸无效", "原件图像格式或像素超限", "图像编码超过云端文件大小限制",
    "原件在解析期间发生变化", "原件格式、大小或哈希无效", "同一原件的 OCR 解析仍在运行，请稍后重试",
    "OCR 缓存回执损坏，无法确认既往请求状态", "缓存请求回执缺失",
    "没有可复用的解析结果，请授权整份材料进行在线解析。", "请登录 LawVerify 后使用 GLM-OCR 解析。",
}


def parse_error_message(error):
    if isinstance(error, UnicodeDecodeError):
        return "无法按 UTF-8 读取文本，请将文件另存为 UTF-8 后重新导入。"
    if isinstance(error, ValueError):
        message = str(error)
        if message in _PUBLIC_ERRORS:
            return message
        if message in ("原件物理页数超限", "缓存原件页数超限"):
            return "原件页数不在 1 至 500 页范围内，请核对页数或拆分文件。"
        if message == "Docling 无法读取材料":
            return "本机解析器无法读取文档结构，请检查原件能否正常打开。"
    if type(error).__name__ == "PdfiumError":
        from pypdfium2 import raw
        return {
            raw.FPDF_ERR_PASSWORD: "PDF 需要密码，请提供可直接打开的副本。",
            raw.FPDF_ERR_FORMAT: "PDF 格式无效或文件已损坏，请重新导出后导入。",
            raw.FPDF_ERR_SECURITY: "当前解析器不支持此 PDF 的加密方式。",
        }.get(error.err_code, "无法读取 PDF，请检查原件能否正常打开。")
    if type(error).__name__ == "UnidentifiedImageError":
        return "无法识别图片格式，请检查图片能否打开及扩展名是否正确。"
    if isinstance(error, ImportError):
        return "无法加载本机解析组件，请检查桌面端安装是否完整。"
    if isinstance(error, PermissionError):
        return "解析时访问被拒绝，请检查文件读写权限和解析授权。"
    return f"本机解析任务失败（{type(error).__name__}），请核对运行环境或原件。"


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
                write({"error": parse_error_message(error)})
                # 解析异常后退出，下一份材料使用新的进程与模型状态。
                return


if __name__ == "__main__":
    main()
