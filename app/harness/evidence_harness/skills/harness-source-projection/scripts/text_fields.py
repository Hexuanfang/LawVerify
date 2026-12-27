"""保留原文坐标的数值、日期和句界规则。"""
import re
from unicodedata import normalize


SENTENCE = re.compile(r"[。！？；!?;\r\n]")
DATE = re.compile(r"(?<!\d)(?:(\d{4})[年/-])?(\d{1,2})(?:月(?:([0-3]?\d)日?)?|[/-]([0-3]?\d))(?!\d)")
QUANTITY = re.compile(r"(?<![\d.])([0-9]+(?:\.\d+)?)(万|亿)?(港元|港币|人民币|美元|元|天|%)")


def containing_sentence(text, start, end):
    left = max((hit.end() for hit in SENTENCE.finditer(text, 0, start)), default=0)
    right = SENTENCE.search(text, max(start, end - 1))
    return text[left:right.start() if right else len(text)]


def compact_numbers(text):
    text = normalize("NFKC", text)
    # OCR 将小数点、日期分隔符及三位分组拆开时，只恢复有明确格式的数值。
    text = re.sub(r"(?<=\d)[ \t]*([,./])[ \t]*(?=\d)", r"\1", text)
    text = re.sub(r"(?<!\d)([12])[ \t]+(\d{3})(?=[年/-])", r"\1\2", text)
    text = re.sub(r"(?<=\d),(\d[ \t]*\d[ \t]*\d)(?![ \t]*\d)",
                  lambda match: "," + re.sub(r"[ \t]", "", match[1]), text)
    text = re.sub(r"(?<=\d)\s+(?=[年月日天%元])", "", text)
    text = re.sub(r"(?<=[年月日])\s+(?=\d)", "", text)
    return re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)
