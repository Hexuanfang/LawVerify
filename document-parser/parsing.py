"""Textualization 本地解析及 LawVerify 文件格式适配。"""
import html
import io
import json
import os
from pathlib import Path
import re
import tempfile

import numpy as np
from PIL import Image, ImageOps

from chat import analyze_chat, ocr_lines
from legacy_word import extract_legacy_word
from textualization.core import Engine, VERSION, decode_text
from word_blocks import parse_word
from worker_limits import is_memory_limit_error


class Parser:
    def __init__(self, model_dir, threads, timeout=900):
        self.engine = Engine({
            "ocr_backend": "onnxruntime",
            "threads": threads,
            "max_pages": 1000,
            "timeout": timeout,
        }, model_dir=Path(model_dir))
        self.version = f"textualization-{VERSION}"
        self.device = "cpu"
        self.providers = ["CPUExecutionProvider"]
        self.ocr = self.recognize_tile

    def release_models(self):
        self.engine._direction = None

    def recognize_tile(self, image):
        array = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()
        detected = self.engine.get_ocr()(array)
        if detected.boxes is None:
            return []
        return zip(detected.boxes, zip(detected.txts, detected.scores))

    def decode_text(self, data, result):
        text, encoding, inferred = decode_text(data)
        if inferred:
            result["warnings"].append(f"文本编码推断为 {encoding}，请核对原件")
        return text

    def parse_visual_document(self, path, mode, result, file_name=None, page_offset=0):
        if self.parse_chat_image(path, mode, result, file_name):
            return result

        try:
            document = self.engine.extract(path, {"include_search_metadata": False})
        finally:
            # 大文件分段完成后不让常驻进程持有上一段结果。
            self.engine.doc = None
        warnings = document["warnings"]
        for warning in warnings:
            if warning["code"] == "TIMEOUT":
                raise TimeoutError("本机解析超时，请拆分材料后重试")
            if warning["code"] in {"EXTRACTION_FAILED", "PAGE_FAILED", "ORIENTATION_FAILED"} and is_memory_limit_error(warning["message"]):
                raise MemoryError(warning["message"])
        if document["status"] not in {"completed", "completed_with_warnings", "partial"}:
            raise ValueError(warnings[-1]["message"] if warnings else "材料解析失败")

        result["text"] = document["text"].replace("\n\f\n", "\n\n").strip()
        if len(result["text"]) > 8_000_000:
            raise ValueError("解析正文超过安全处理上限，请拆分材料")
        result["pages"] = len(document["pages"])
        for block in document["blocks"]:
            locator = block["locator"]
            result["blocks"].append({
                "page": locator.get("page", 0),
                "bbox": locator.get("source_bbox", locator.get("bbox", [])),
                "coordinateSpace": "normalized",
                "text": block["text"],
            })
        for warning in warnings:
            page = warning.get("page")
            message = warning["message"]
            result["warnings"].append(f"第 {page + page_offset} 页 · {message}" if page else message)
        result["reviewRequired"] = document["status"] == "partial" or not result["text"] or any(
            warning["code"] == "PAGE_EMPTY_UNVERIFIED" for warning in warnings)
        if not result["text"]:
            result["warnings"].append("原件未提取到可读文字，请人工审核")
        return result

    def recognize_image(self, image):
        if image.width * image.height > 100_000_000:
            raise ValueError("图片像素过大")
        image = ImageOps.exif_transpose(image).convert("RGB")
        lines, _ = ocr_lines(self.ocr, image, [], image.height > 1500)
        return "\n".join(line["text"] for line in lines)

    def parse_word(self, path, result):
        def recognize(data):
            with Image.open(io.BytesIO(data)) as source:
                return self.recognize_image(source)

        blocks, warnings = parse_word(path, recognize)
        result["blocks"] = [dict(block, page=0, bbox=[], coordinateSpace="document") for block in blocks]
        result["warnings"].extend(warnings)
        result["text"] = "\n\n".join(f"【来源：{block['locator']}】\n{block['text']}" for block in blocks)
        result["html"] = word_html(blocks)

    def parse_legacy_word(self, path, result):
        if path.stat().st_size > 64 * 1024 ** 2:
            raise ValueError("旧版 Word 文件超过安全处理上限")
        result["text"] = extract_legacy_word(path.read_bytes())

    def parse(self, input_path, mode="auto", file_name=None, mime_type="", *, page_offset=0):
        path = Path(input_path)
        suffix = Path(file_name or path.name).suffix.lower()
        result = {"schemaVersion": 1, "engineVersion": self.version, "text": "", "pages": 0,
                  "blocks": [], "warnings": [], "reviewRequired": False}
        if suffix == ".docx":
            self.parse_word(path, result)
        elif suffix == ".doc":
            self.parse_legacy_word(path, result)
        elif suffix in {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".rtf"} or mime_type.startswith("text/") or mime_type == "application/rtf":
            with path.open("rb") as stream:
                data = stream.read(32 * 1024 ** 2 + 1)
            if len(data) > 32 * 1024 ** 2:
                raise ValueError("文本文件超过安全处理上限")
            content = self.decode_text(data, result).strip()
            result["text"] = rtf_text(content) if suffix == ".rtf" or "rtf" in mime_type else content
        elif suffix == ".gif":
            with Image.open(path) as source:
                result["text"] = self.recognize_image(source)
            result["pages"] = 1
            result["warnings"].append("GIF 仅识别首帧")
        else:
            return self.parse_visual_document(path, mode, result, file_name, page_offset)
        if len(result["text"]) + len(result.get("html", "")) > 8_000_000:
            raise ValueError("解析正文超过安全处理上限，请拆分材料")
        if not result["text"].strip():
            result["warnings"].append("原件未提取到可读文字，请人工审核")
            result["reviewRequired"] = True
        return result


    def parse_chat_image(self, path, mode, result, file_name):
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}:
            with Image.open(path) as source:
                if source.width * source.height > 100_000_000:
                    raise ValueError("图片像素过大，请拆分后解析")
                image = ImageOps.exif_transpose(source).convert("RGB")
                chat = analyze_chat(image, file_name or path.name, self.ocr, mode) if mode != "document" else None
            if chat is not None:
                result["chat"] = chat
                result["pages"] = 1
                texts = [f"聊天标题 {chat['title']}，身份未经核实。"]
                for message in chat["messages"]:
                    sender = "本人侧" if message["side"] == "right" else message["display_name"] or "对方侧"
                    timestamp = message["time_context"] or "时间未显示"
                    texts.append(f"[{timestamp}，时间分隔上下文] {sender}\n{message['text']}")
                    result["blocks"].append({"page": 1, "bbox": message["bbox"], "coordinateSpace": "pixel",
                                             "text": texts[-1]})
                    result["warnings"].extend(message["warnings"])
                result["text"] = "\n\n".join(texts)
                result["warnings"].extend(chat["warnings"])
                result["reviewRequired"] = chat["status"] == "manual_review"
                return True
        return False


def rtf_text(content):
    content = re.sub(r"\\par(?:d)?\b ?", "\n", content)
    content = re.sub(r"\\'[0-9a-fA-F]{2}", " ", content)
    content = re.sub(r"\\[a-z]+-?\d* ?|[{}]", " ", content)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[^\S\n]+\n", "\n", content)).strip()


def word_html(blocks):
    result = []
    rows = {}
    table = None

    def flush():
        if rows:
            result.append("<table>" + "".join("<tr>" + "".join(
                f'<td colspan="{span}">{"<br>".join(values)}</td>'
                for span, values in cells.values()) + "</tr>" for cells in rows.values()) + "</table>")
            rows.clear()

    for block in blocks:
        if block.get("table") != table:
            flush()
            table = block.get("table")
        text = html.escape(block["text"]).replace("\n", "<br>")
        if table is None:
            result.append(f"<p>{text}</p>")
        else:
            row = rows.setdefault(block["row"], {})
            row.setdefault(block["column"], (block.get("columnSpan", 1), []))[1].append(text)
    flush()
    return "".join(result)

def save_result(result, output_path):
    path = Path(output_path)
    root = Path(os.environ["LAWVERIFY_PARSER_ROOT"]).resolve()
    path = path.resolve()
    if not path.is_relative_to(root):
        raise ValueError("解析结果目录超出工作区")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".parse-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
