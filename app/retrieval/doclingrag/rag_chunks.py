"""文书原文检索的切片、检索视角及同页回填窗口。"""

from bisect import bisect_right
from collections import defaultdict
from itertools import groupby
from pathlib import PurePosixPath
import re

from .index import _tokens


WIDTH = 180
CONTEXT_WIDTH = 360
CONTEXT_ROWS = 48
CONTEXT_OVERLAP = 108
VISUAL_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
PAIR = dict(zip('（(【[《〈“‘「『', '）)】]》〉”’」』', strict=True))
STATEMENT_PAIR = {**PAIR, '"': '"'}
WORD = re.compile(r"[A-Za-z0-9]+(?:[-_./,:][A-Za-z0-9]+)*")
SPACES = re.compile(r"\s+")
NUMBER_PUNCTUATION = re.compile(r"(?<=\d)\s*([，,:：])\s*(?=\d)")
NEXT_EVENT = re.compile(r"\s*(?:尚欠|仍欠|剩余(?:货款|款项|本金)|另(?:行|于|又)?(?:付款|支付|转账))")


def sentence_boundaries(text):
    expected = []
    for pos, char in enumerate(text):
        if expected and char == expected[-1]:
            expected.pop()
        elif char in PAIR:
            expected.append(PAIR[char])
        elif not expected and char in "。！？；!?;":
            yield pos + 1
        elif not expected and char == "." and text[pos + 1:pos + 2].isspace():
            if not (text[pos - 1:pos].isdigit() and text[pos + 1:].lstrip()[:1].isdigit()):
                yield pos + 1


def _spans(text):
    cuts = list(sentence_boundaries(text))
    protected = {offset for token in WORD.finditer(text) if token.end() - token.start() <= WIDTH // 2
                 for offset in range(token.start() + 1, token.end())}
    start = 0
    while start < len(text):
        end = min(start + WIDTH, len(text))
        if end < len(text):
            boundary = bisect_right(cuts, end)
            if boundary and cuts[boundary - 1] > start:
                end = cuts[boundary - 1]
            else:
                lower = start + WIDTH // 2
                newline = text.rfind("\n", lower, end)
                spaces = [match.end() for match in SPACES.finditer(text, lower, end)]
                end = newline + 1 if newline >= 0 else (spaces[-1] if spaces else end)
                while end in protected:
                    end -= 1
        left = start
        while left < end and text[left].isspace():
            left += 1
        right = end
        while right > left and text[right - 1].isspace():
            right -= 1
        if left < right:
            yield left, right
        start = end


def _searchable(text):
    return bool(_tokens(text, index_single_han=True))


def _repair_pair(text, left, split, right, punctuation_at_end):
    if right - left <= WIDTH:
        return [(left, right)]
    lo, hi = right - WIDTH, left + WIDTH
    boundaries = (range(min(hi, split - 1), max(lo, left + 1) - 1, -1) if punctuation_at_end
                  else range(max(lo, split + 1), min(hi, right - 1) + 1))
    for middle in boundaries:
        if _searchable(text[left:middle]) and _searchable(text[middle:right]):
            return [(left, middle), (middle, right)]
    return None


def spans(text):
    """保留原文字符，避免在可修复的切分边界留下纯标点块。"""
    result = []
    for left, right in _spans(text):
        if result:
            prior = result[-1]
            has_left = _searchable(text[slice(*prior)])
            has_right = _searchable(text[left:right])
            if has_left != has_right:
                repaired = _repair_pair(text, prior[0], left, right, has_left)
                if repaired is not None:
                    result[-1:] = repaired
                    continue
        result.append((left, right))
    return result


def _statement_ranges(text):
    expected = []
    left = 0
    for pos, char in enumerate(text):
        if expected and char == expected[-1]:
            expected.pop()
        elif char in STATEMENT_PAIR:
            expected.append(STATEMENT_PAIR[char])
        elif not expected and (char in "。；;！？" or (char in "，," and NEXT_EVENT.match(text, pos + 1))):
            if text[left:pos].strip():
                yield left, pos + 1
            left = pos + 1
    if text[left:].strip():
        yield left, len(text)


def raw_views(text):
    """整块、句子、分句均直接取自原文，不生成检索线索。"""
    ends = sorted({0, *sentence_boundaries(text), len(text)})
    views = [text[left:right].strip() for left, right in zip(ends, ends[1:]) if text[left:right].strip()]
    reserved = {mark.start(1) for mark in NUMBER_PUNCTUATION.finditer(text)}
    for left, right in _statement_ranges(text):
        expected = []
        for offset in range(left, right):
            char = text[offset]
            if expected and char == expected[-1]:
                expected.pop()
            elif char in STATEMENT_PAIR:
                expected.append(STATEMENT_PAIR[char])
            elif not expected and char in "，,:：" and offset not in reserved and text[left:offset].strip():
                views.append(text[left:offset + 1].strip())
                left = offset + 1
        if text[left:right].strip():
            views.append(text[left:right].strip())
    if "、" in text or "\t" in text:
        views.extend(piece.strip() for piece in re.split(r"[、\t\n]", text) if piece.strip())
    return list(dict.fromkeys([text, *[view for view in views if len(view) > 1 and _tokens(view)]]))


def boundary(row):
    suffix = PurePosixPath(row["source"]).suffix.lower()
    if row["kind"] != "prose":
        return row["id"],
    if suffix == ".docx":
        return row["source"], row["pages"], row["record_key"], row["title"], row["position"]
    if len(row["pages"]) == 1:
        return row["source"], row["pages"], row["record_key"], row["title"]
    return row["id"],


def restore_text(rows):
    text = ""
    references = []
    previous = None
    for row in rows:
        body = row["body"]
        overlap = 0
        if previous is not None and row["position"] == previous["position"]:
            # 原解析片段保留48字重叠，首尾空白剔除时可减少重叠字符。
            overlap = next((n for n in range(min(48, len(body), len(text)), 0, -1)
                            if n >= 46 and body[:n] == text[-n:]), 0)
        if overlap:
            start = len(text) - overlap
            text += body[overlap:]
        else:
            text += "\n" if references else ""
            start = len(text)
            text += body
        references.append((row["id"], start, start + len(body)))
        previous = row
    return text, references


def material_fragments(rows):
    """以原解析证据ID及字符区间给每个新检索块保留可核对出处。"""
    for _, grouped in groupby(rows, key=boundary):
        originals = list(grouped)
        first = originals[0]
        if first["kind"] != "prose":
            yield first, [(first["id"], 0, len(first["body"]))]
            continue
        text, references = restore_text(originals)
        cursor = 0
        for left, right in spans(text):
            if not _searchable(text[left:right]):
                continue
            while references[cursor][2] <= left:
                cursor += 1
            offsets = []
            for key, start, end in references[cursor:]:
                if start >= right:
                    break
                offsets.append((key, max(left, start) - start, min(right, end) - start))
            related = originals[cursor:cursor + len(offsets)]
            if len(offsets) == 1 and offsets[0][1:] == (0, len(related[0]["body"])):
                yield related[0], offsets
            else:
                begin, end = related[0]["position"], related[-1]["position"]
                yield {**first, "id": None, "body": text[left:right],
                       "position": begin if begin == end else f"{begin} 至 {end}"}, offsets


def _visual_page(row):
    return (row["source"], row["pages"]) if len(row["pages"]) == 1 and PurePosixPath(row["source"]).suffix.lower() in VISUAL_SUFFIXES else None


def _windows(rows):
    left = 0
    while left + 1 < len(rows):
        length = len(rows[left]["body"])
        end = left + 1
        while end < min(left + CONTEXT_ROWS, len(rows)):
            incoming = 1 + len(rows[end]["body"])
            if length + incoming > CONTEXT_WIDTH:
                break
            length += incoming
            end += 1
        if end > left + 1:
            yield rows[left:end]
        if end == len(rows):
            return
        tail = 0
        next_left = end
        while next_left > left + 1 and tail < CONTEXT_OVERLAP:
            next_left -= 1
            tail += 1 + len(rows[next_left]["body"])
        left = next_left


def context_views(rows):
    """同来源、同页连续原始记录回填。各表格行之间保留换行。"""
    choices = defaultdict(list)
    for where, grouped in groupby(rows, key=_visual_page):
        if where is None:
            continue
        source, pages = where
        for related in _windows(list(grouped)):
            ids = [r["id"] for r in related]
            if ids != list(range(ids[0], ids[-1]+1)):
                continue
            first, last = related[0], related[-1]
            # 保留表格编号及行号，避免同页不同表格的行号在回查时发生歧义。
            start_position = first["position"].split(" · ", 1)[-1]
            end_position = last["position"].split(" · ", 1)[-1]
            position = f"第 {pages[0]} 页 · {start_position} 至 {end_position} · 相邻原文"
            quote = {"body": "\n".join(row["body"] for row in related), "position": position, "ids": ids}
            for key in ids:
                choices[key].append((abs(2*key-ids[0]-ids[-1]), ids[0], quote))
    views = {row["id"]: {"body": row["body"], "position": row["position"], "ids": [row["id"]]} for row in rows}
    for key, candidates in choices.items():
        views[key] = min(candidates, key=lambda value: value[:2])[2]
    paragraphs = {}
    for _, grouped in groupby(rows, key=boundary):
        original = list(grouped)
        if original[0]["kind"] != "prose" or PurePosixPath(original[0]["source"]).suffix.lower() != ".docx":
            continue
        text, _ = restore_text(original)
        quote = {"body": text, "position": original[0]["position"], "ids": [r["id"] for r in original]}
        for row in original:
            paragraphs[row["id"]] = quote
    return views, paragraphs


def visible_context(fragment, offsets, views, paragraphs):
    fallback = {"body": fragment["body"], "position": fragment["position"], "ids": [key for key, _, _ in offsets]}
    paragraph = paragraphs.get(offsets[0][0])
    if paragraph is not None:
        return paragraph
    if fragment["id"] is not None:
        return views[fragment["id"]]
    if len(fragment["pages"]) == 1:
        compact = SPACES.sub("", fragment["body"])
        for quote in sorted((views[key] for key, _, _ in offsets), key=lambda row: -len(row["body"])):
            if compact in SPACES.sub("", quote["body"]):
                return quote
    return fallback
