"""原文事实与候选回填证据的局部支持矩阵。"""

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import math
import re
import unicodedata

from . import index


HAN_DIGITS = dict(zip("零〇一二三四五六七八九壹贰叁肆伍陆柒捌玖两",
                      [0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 1, 2, 3, 4, 5, 6, 7, 8, 9, 2], strict=True))
HAN_SMALL = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000}
HAN_LARGE = {"万": 10000, "萬": 10000, "亿": 100000000, "億": 100000000}
HAN_NUMBER = "".join((*HAN_DIGITS, *HAN_SMALL, *HAN_LARGE))
YEAR = rf"(?:\d{{4}}|[{''.join(HAN_DIGITS)}]{{4}})"
MONTH_DAY = rf"(?:\d{{1,2}}|[{HAN_NUMBER}]{{1,3}})"
DATE = re.compile(rf"(?<!\d)({YEAR})\s*(?:年|[-/.])\s*({MONTH_DAY})\s*(?:月|[-/.])\s*({MONTH_DAY})\s*日?(?!\d)")
PART_DATE = re.compile(rf"(?<!\d)({MONTH_DAY})\s*月\s*({MONTH_DAY})\s*日")
IDENTIFIER = re.compile(r"(?<![a-z0-9])(?=[a-z0-9._/-]*[a-z])(?=[a-z0-9._/-]*\d)[a-z0-9]+(?:[._/-][a-z0-9]+)*(?![a-z0-9])")
NUMBER = re.compile(rf"(?<![a-z0-9])(?:\d+(?:,\d{{3}})*(?:\.\d+)?|[{HAN_NUMBER}]+)(?:[ ]*[万萬亿億])?(?:[ ]*%)?(?![a-z0-9])")
CLAUSE_BREAK = re.compile(r"[。！？；;\r\n]+|(?<!\d)[，,]|[，,](?!\d)")
EVIDENCE_BREAK = re.compile(r"[。！？；;\r\n]+")


def chinese_number(value):
    if all(c in HAN_DIGITS for c in value):
        return int("".join(str(HAN_DIGITS[c]) for c in value))
    total = section = number = 0
    for char in value:
        if char in HAN_DIGITS:
            number = HAN_DIGITS[char]
        elif char in HAN_SMALL:
            section += (number or 1) * HAN_SMALL[char]
            number = 0
        else:
            section += number
            total = (total + section) * HAN_LARGE[char] if HAN_LARGE[char] >= 100000000 else total + section * HAN_LARGE[char]
            section = number = 0
    return total + section + number


def numeric(value):
    value = value.replace(" ", "").replace(",", "")
    if value and all(c in HAN_NUMBER for c in value):
        return Decimal(chinese_number(value))
    multiplier = HAN_LARGE.get(value[-1], 1)
    if multiplier != 1:
        value = value[:-1]
    return Decimal(value) * multiplier


def anchor_values(text):
    """明确数字、日期、比例、标识，日期及编号避免拆成年份或末尾数字重复计分。"""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"(?<=\d)[ ]*([.,])[ ]*(?=\d)", r"\1", text)
    values = set()
    removed = []

    def take(regex, convert):
        for match in regex.finditer(text):
            if any(match.start() < end and match.end() > start for start, end in removed):
                continue
            try:
                result = convert(match)
            except (ValueError, KeyError, InvalidOperation):
                continue
            if result:
                values.update(result)
                removed.append(match.span())

    def dates(match):
        year, month, day = map(lambda value: int(numeric(value)), match.groups())
        if not (1000 <= year <= 9999 and 1 <= month <= 12 and 1 <= day <= 31):
            return ()
        return (f"date:{year:04}-{month:02}-{day:02}", f"md:{month:02}-{day:02}")

    def partial_date(match):
        month, day = map(lambda value: int(numeric(value)), match.groups())
        return (f"md:{month:02}-{day:02}",) if 1 <= month <= 12 and 1 <= day <= 31 else ()

    def numbers(match):
        raw = match[0].strip()
        percent = raw.endswith("%")
        number = numeric(raw.removesuffix("%"))
        if not percent and abs(number) < 10 and "." not in raw:
            return ()
        if raw.isdigit() and raw.startswith("0") and len(raw) > 1:
            return ("id:" + raw,)
        return (("pct:" if percent else "num:") + format(number.normalize(), "f"),)

    take(DATE, dates)
    take(PART_DATE, partial_date)
    take(IDENTIFIER, lambda match: ("id:" + match[0],))
    take(NUMBER, numbers)
    return frozenset(values)


def text_terms(text):
    return frozenset(term for term in index._tokens(text) if len(term) > 1 and not any(c.isdigit() for c in term)
                     and not all(c in HAN_NUMBER for c in term))


def split_spans(text, pattern):
    spans = []
    start = 0
    for match in pattern.finditer(text):
        if text[start:match.start()].strip():
            spans.append((start, match.start()))
        start = match.end()
    if text[start:].strip():
        spans.append((start, len(text)))
    return spans or [(0, len(text))]


def evidence_spans(text):
    """保留表行、自然句和相邻两项，仅从固定回填原文取局部证据。"""
    ranges = split_spans(text, EVIDENCE_BREAK)
    ranges += split_spans(text, CLAUSE_BREAK)
    ranges = sorted(set(ranges))
    adjacent = [(first[0], second[1]) for first, second in zip(ranges, ranges[1:]) if first[1] <= second[0]]
    return list(dict.fromkeys(text[a:b].strip() for a, b in [*ranges, *adjacent] if text[a:b].strip()))


def idf(collection):
    count = Counter(value for values in collection for value in values)
    return {key: math.log((len(collection) + 1) / (n + 1)) + 1 for key, n in count.items()}


def query_facts(text):
    """使用原句子句及直接出现的字面值估计支持关系。"""
    parent_terms = text_terms(text)
    facts = []
    value_contexts = defaultdict(list)
    for start, end in split_spans(text, CLAUSE_BREAK):
        original = text[start:end].strip()
        terms = text_terms(original)
        values = anchor_values(original)
        if len(terms) >= 2:
            facts.append({"kind": "text", "text": original, "terms": terms, "values": values})
        for value in sorted(values):
            if value.startswith("md:") and any(v.startswith("date:") and v.endswith(value[3:]) for v in values):
                continue
            value_contexts[value].append((original, terms if len(terms) >= 3 else parent_terms))
    for value, mentions in value_contexts.items():
        facts.append({"kind": "anchor", "text": mentions[0][0], "terms": frozenset().union(*(mention[1] for mention in mentions)),
                      "values": frozenset({value})})
    if not facts:
        facts.append({"kind": "text", "text": text, "terms": parent_terms, "values": anchor_values(text)})
    return facts


def compatible_value(value, available):
    if value in available:
        return 1.
    if value.startswith("date:") and "md:" + value[-5:] in available:
        # 明确年份不同不计同一事实，缺少年份仅提供部分支持。
        if not any(v.startswith("date:") and v.endswith(value[-5:]) for v in available):
            return .5
    return 0.


def term_similarity(left, right, weights, left_mass, right_mass):
    overlap = sum(weights.get(term, 0.) for term in left & right)
    return overlap / math.sqrt(max(left_mass * right_mass, 1e-9))


class SupportCorpus:
    def __init__(self, case):
        self.contexts = {int(k): row["context"] for k, row in case["rows"].items()}
        unique = sorted(set(self.contexts.values()))
        self.term_weights = idf([text_terms(text) for text in unique])
        self.value_weights = idf([anchor_values(text) for text in unique])
        self.passages = {}

    def mass(self, terms):
        return sum(self.term_weights.get(term, 0.) for term in terms)

    def passage(self, key):
        if key in self.passages:
            return self.passages[key]
        records = []
        for text in evidence_spans(self.contexts[key]):
            terms = text_terms(text)
            values = anchor_values(text)
            records.append((text, terms, values, self.mass(terms)))
        self.passages[key] = records
        return records

    def weights(self, facts):
        import numpy as np

        return np.asarray([
            max((self.value_weights.get(value, 1.) for value in fact["values"]), default=1.)
            if fact["kind"] == "anchor" else self.mass(fact["terms"]) / max(1, len(fact["terms"]))
            for fact in facts
        ])

    def pair_score(self, fact, passage, fact_mass):
        _, terms, values, mass = passage
        lexical = term_similarity(fact["terms"], terms, self.term_weights, fact_mass, mass)
        if fact["kind"] == "anchor":
            anchor = compatible_value(next(iter(fact["values"])), values)
            # 数值须在同一局部证据匹配，上下文用于区别裸值和关联原文。
            return anchor * (.5 + .5 * math.sqrt(lexical))
        if fact["values"]:
            literal = sum(compatible_value(value, values) for value in fact["values"]) / len(fact["values"])
            return lexical * (.5 + .5 * literal)
        return lexical

    def matrix(self, facts, keys):
        import numpy as np

        support = np.zeros((len(keys), len(facts)), dtype=float)
        locations = np.zeros((len(keys), len(facts)), dtype=np.int32)
        fact_masses = [self.mass(fact["terms"]) for fact in facts]
        for i, key in enumerate(keys):
            passages = self.passage(key)
            for j, fact in enumerate(facts):
                best = -1.
                best_span = 0
                for n, passage in enumerate(passages):
                    score = self.pair_score(fact, passage, fact_masses[j])
                    if score > best:
                        best = score
                        best_span = n
                support[i, j] = max(0., best)
                locations[i, j] = best_span
        return support, locations
