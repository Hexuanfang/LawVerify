"""按原始片段投影字段，保留原文及 UTF-16 坐标，禁止跨行或跨单元格拼接。"""
from hashlib import sha256
import re
from unicodedata import normalize

from .text_fields import DATE, QUANTITY, compact_numbers


def anchor(block, left, right):
    text = block["text"]
    if not 0 <= left < right <= len(text):
        raise ValueError("原文锚点超出当前片段。")
    start = block["snapshot_anchor"]["start"] + len(text[:left].encode("utf-16-le")) // 2
    value = {"origin": block["origin"], "block_id": block["block_id"], "start": start,
             "end": start + len(text[left:right].encode("utf-16-le")) // 2, "quote": text[left:right]}
    if block["origin"] == "ATTACHMENT":
        value.update(attachment_id=block["attachment_id"], document_version=block["document_version"],
                     attachment_region_id=block["attachment_region_id"], location=block["location"])
    return value


def block_offsets(block, start):
    points = {0, len(block["text"]), block["content_start"]}
    points.update(value for segment in block["segments"] for value in (segment["start"], segment["end"]))
    offsets, previous, end = {}, 0, start
    for point in sorted(points):
        end += len(block["text"][previous:point].encode("utf-16-le")) // 2
        offsets[point], previous = end, point
    return offsets


def project(text, *, segments=None, revision=None, limitations=()):
    """每个规范字段都保留原文区间。数字分隔符只在同一物理片段内归一。"""
    if not isinstance(text, str):
        raise ValueError("原件文本无效。")
    regions = [{"start": 0, "end": len(text)}] if segments is None else segments
    fields, layout = [], []
    cursor = 0
    utf16 = [0]
    for char in text:
        utf16.append(utf16[-1] + (2 if ord(char) > 65535 else 1))
    for region in regions:
        start, end = region["start"], region["end"]
        if type(start) is not int or type(end) is not int or not cursor <= start <= end <= len(text):
            raise ValueError("原文位置重叠或越界。")
        if cursor < start:
            layout.append({"start": cursor, "end": start, "status": "UNMAPPED"})
        layout.append({**region, "status": "LIMITED" if limitations else "READABLE"})
        cursor = end
        for line in re.finditer(r"[^\r\n\t]+", text[start:end]):
            offset = start + line.start()
            normalized, positions = [], []
            for i, raw in enumerate(line.group(), offset):
                converted = normalize("NFKC", raw)
                normalized.extend(converted)
                positions.extend([i] * len(converted))
            value = "".join(normalized)
            for hit in re.finditer(r"[0-9][0-9,./ \u3000年月日]*(?:[万亿]?(?:元|天|%|港元|港币|人民币|美元))?", value):
                token = hit.group().rstrip()
                compact = compact_numbers(token)
                if re.fullmatch(r"\d(?:[ ]\d)+元", compact):
                    compact = compact.replace(" ", "")
                for kind, pattern in (("date", DATE), ("quantity", QUANTITY)):
                    if not pattern.fullmatch(compact):
                        continue
                    left = positions[hit.start()]
                    right = positions[hit.start() + len(token) - 1] + 1
                    source_offsets = []
                    position = 0
                    for char in compact:
                        position = token.index(char, position)
                        source_offsets.append(positions[hit.start() + position])
                        position += 1
                    fields.append({"kind": kind, "value": compact, "quote": text[left:right],
                                   "start": left, "end": right, "utf16": [utf16[left], utf16[right]],
                                   "location": dict(region), "source_offsets": source_offsets})
    if cursor < len(text):
        layout.append({"start": cursor, "end": len(text), "status": "UNMAPPED"})
    return {"revision": revision, "text_sha256": sha256(text.encode("utf8")).hexdigest(),
            "layout": layout, "fields": fields, "limitations": list(limitations),
            "complete": not limitations and all(row["status"] == "READABLE" for row in layout)}
