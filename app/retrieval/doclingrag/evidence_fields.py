import re
from dataclasses import dataclass

from .index import normalize
from .targets import _EMAIL, _EMAIL_LABEL, _UNITS

LOCATIONS = r"施工地点|交货地点|卸货位置|卸货位|集合点"
_CODE = r"(?=[a-z0-9._/-]*[a-z])(?=[a-z0-9._/-]*\d)[a-z0-9]+(?:[-._/][a-z0-9]+)*"
_IDENTIFIER = re.compile(rf"^(?:合同|协议|项目)(?:编号|号)\s*[:：]\s*({_CODE})$")
_LOCATION = re.compile(rf"^\s*({LOCATIONS})\s*(?:[:：]|为|是)\s*(.+)$")
_CLAUSE = re.compile(r"[。！？；!?;\r\n]|[，]|,(?!\d)|(?<!\d),|\.(?=\s|$)")
_REVIEW = r"复(?:核|查|验)(?:(?:过|之)?后(?:的|[ ,]|是|什么)*)?的?结果"
_CAUSE = (
    r"(?:(?:出现|出)?(?:故障|异常|报警)(?:是因为什么|的?(?:原因|成因))"
    r"|为什么(?:会)?(?:出现|出)?(?:故障|异常|报警))"
)
_LABELED = {
    "review": r"复核结果|复查结果|复验结果",
    "cause": r"故障原因|异常原因|异常成因|报警原因|(?:现场)?检测确认",
    "observation": r"故障现象|报警现象|异常表现",
    "inspector": r"(?:现场)?复验人",
    "action": r"现场处理(?!人)|处理方案",
}
_EMAIL_ASSERTION = re.compile(rf"^(.*?)\s*(?:{_EMAIL_LABEL})\s*[:为是]\s*({_EMAIL})$")
_EMAIL_REQUEST = re.compile(
    rf"(?:{_EMAIL_LABEL})(?:(?:是|为)?(?:什么|多少|哪个|哪一个)(?:地址)?)?$"
)
_PAYMENT_STAGE = re.compile(r"预付款|初验款|验收款|进度款|尾款|质保金")
_PAYMENT_QUESTION = re.compile(
    r"结算状态|支付状态|付款状态|付了没有|付了吗|(?:是否|有没有)(?:已经|已)?(?:支付|付款)|是否确认"
)
_SHELL = re.compile(
    r"^(?:请(?:给出|给一下|说一下|查一下|说明|问|查|告诉我)|说一下|想知道|我想查)\s*"
)
_SCOPE = re.compile(
    r"(?P<title>.+?(?:回执|回单|报告|记录|(?:复核|复验|签收|维修|处理)单))"
    r"(?:(?:(?:里|中|上|内)的?|的)(?P<subject>.*))?"
)
_UPPER = re.compile(
    r"上限|最高|最大|最多|不(?:得|能|应)?超过|不(?:得|能|应)高于|至多|≤|<="
)
_LOWER = re.compile(r"下限|最低|最小|最少|不(?:得|能|应)?低于|至少|≥|>=")
_EMPTY = re.compile(
    r"^(?:未知|无记录|无数据|无(?:$|[。;!?])|未(?:填写|提供|公布|记录|约定|指定|规定)"
    r"|待(?:定|填写|补充|确认)|暂无|见附件|另行约定)"
)
_NUMBER = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_CURRENCY_NAMES = {
    "美元": "usd",
    "人民币": "cny",
    "rmb": "cny",
    "欧元": "eur",
    "日元": "jpy",
    "英镑": "gbp",
    "港币": "hkd",
    "港元": "hkd",
}
_CURRENCY = (
    "|".join(_CURRENCY_NAMES) + r"|(?<![a-z])(?:usd|cny|eur|jpy|gbp|hkd)(?![a-z])"
)
_PAIR = re.compile(
    rf"(?P<base>{_CURRENCY})\s*(?:兑(?:换成?)?|换算(?:为|成)|对|/)\s*(?P<quote>{_CURRENCY})"
)
_RATE = r"结算汇率|兑换汇率|汇率|兑换比率|兑换比例"
_RATE_VALUE = re.compile(
    rf"(?:{_RATE})\s*(?:是|为|:|=)\s*({_NUMBER})(?![\d.,]|\s*(?:年|月|日|元))"
)
_PARTICIPANT = re.compile(
    r"(?<=[\u3400-\u9fff])(?:受到?|遭受|遭到|被|由于|因(?=.{2,})|由(?=.{2,}))"
)
_REVIEW_EVENT = re.compile(r"(?:重新启动|启动|运行|通电|供电|停机)(?:后|前|时)$")


def compact(value):
    return re.sub(r"[\s的]+", "", normalize(value))


def title_key(value):
    value = compact(value)
    return re.sub(r"(?:扫描|影印)(?=回执|回单|单|记录|报告)", "", value)


def observation_key(value):
    return re.sub(r"间歇(?:性)?|持续|偶发", "", compact(value))


def direction(text):
    upper, lower = bool(_UPPER.search(text)), bool(_LOWER.search(text))
    if upper == lower:
        return ""
    return "upper" if upper else "lower"


def currency_pair(match):
    return ":".join(
        _CURRENCY_NAMES.get(word, word) for word in match.group("base", "quote")
    )


@dataclass(frozen=True)
class Request:
    field: str
    owner: str = ""
    qualifier: str = ""
    scope: str = ""
    code: str = ""
    event: str = ""


@dataclass(frozen=True)
class Assertion:
    field: str
    owner: str
    qualifier: str
    value: str
    start: int
    end: int


def _subject_request(field, prefix):
    prefix = prefix.strip(" ,:")
    section = _SCOPE.fullmatch(prefix)
    scope = title_key(section["title"]) if section else ""
    owner = (section["subject"] or "") if section else prefix
    owner = owner.rstrip().removesuffix("的")
    event = _REVIEW_EVENT.search(owner) if field == "review" else None
    if event:
        owner = owner[: event.start()]
    else:
        owner = re.sub(r"(?:期间|之后|时候|时|后)$", "", owner)
    return Request(
        field, owner=compact(owner), scope=scope, event=event[0] if event else ""
    )


def requested_record_field(question: str) -> Request | None:
    question = _SHELL.sub("", normalize(question)).strip(" \t?!。")
    locations = re.findall(LOCATIONS, question)
    codes = re.findall(rf"(?<![\w./-]){_CODE}(?![\w./-])", question, flags=re.ASCII)
    if locations and codes:
        code = codes[0] if len(set(codes)) == len(set(locations)) == 1 else ""
        if len(locations) == 1:
            # 组合问题仍由原有路径完整解释。
            remaining = question.partition(locations[0])[2]
            if not re.search(r"和|及|以及|并且|还有", remaining):
                return Request(locations[0], code=code)
    if codes and _PAYMENT_QUESTION.search(question):
        stages = set(_PAYMENT_STAGE.findall(question))
        if len(stages) == len(set(codes)) == 1:
            return Request("payment", qualifier=next(iter(stages)), code=codes[0])
    if match := _EMAIL_REQUEST.search(question):
        prefix = re.sub(
            r"(?:需要用哪个|要用哪个|用哪个|请给|请提供)$",
            "",
            question[: match.start()],
        )
        return _subject_request("email", prefix)
    if re.search(_RATE, question) and not re.search(
        r"结算币种|哪些货币|哪个币种", question
    ):
        pairs = {currency_pair(match) for match in _PAIR.finditer(question)}
        pair = next(iter(pairs)) if len(pairs) == 1 and not direction(question) else ""
        return Request("rate", qualifier=pair)
    for pattern, field in (
        (_REVIEW, "review"),
        (_CAUSE, "cause"),
        (
            r"(?:现场)?复验人(?:姓名)?(?:是谁|是谁来着|是哪位|姓名|是什么|)$",
            "inspector",
        ),
        (r"(?:(?:都)?做了哪些(?:项)?)?现场处理(?!人)", "action"),
    ):
        if match := re.search(pattern, question):
            return _subject_request(field, question[: match.start()])
    bound = direction(question)
    if bound or (_UPPER.search(question) and _LOWER.search(question)):
        dimensions = [aliases for aliases in _UNITS if re.search(aliases, question)]
        if len(dimensions) == 1:
            aliases = dimensions[0]
            dimension = re.search(aliases, question)
            prefix = _UPPER.sub("", _LOWER.sub("", question[: dimension.start()]))
            owner = compact(re.sub(r"(?:规定|允许|要求)$", "", prefix.rstrip("的 ")))
            return Request(aliases.split("|")[0], owner=owner, qualifier=bound)
    return None


def _clauses(text):
    start = 0
    for separator in _CLAUSE.finditer(text):
        yield start, separator.start(), text[start : separator.start()]
        start = separator.end()
    yield start, len(text), text[start:]


def _claim(chunk, start, end):
    if match := _IDENTIFIER.fullmatch(chunk):
        yield Assertion("identifier", "", "", match[1], start, end)
    if (match := _LOCATION.fullmatch(chunk)) and not _EMPTY.match(match[2]):
        field = "卸货位置" if match[1] == "卸货位" else match[1]
        yield Assertion(field, "", "", match[2], start, end)
    if match := _EMAIL_ASSERTION.fullmatch(chunk):
        yield Assertion("email", compact(match[1]), "", match[2], start, end)
    for field, label in _LABELED.items():
        if (
            match := re.fullmatch(
                rf"(?:(?P<owner>.+?)的)?(?:{label})\s*[:为是]\s*(?P<value>.+)", chunk
            )
        ) and not _EMPTY.match(match["value"]):
            value = match["value"]
            # 致因或比较对象未必是受影响的设备。
            owner = match["owner"] or ""
            if field in {"cause", "review", "observation"} and not owner:
                owner = _PARTICIPANT.split(value, maxsplit=1)[0]
            yield Assertion(field, compact(owner), "", value, start, end)
    if value := _RATE_VALUE.search(chunk):
        pairs = {currency_pair(match) for match in _PAIR.finditer(chunk)}
        if len(pairs) == 1:
            yield Assertion("rate", "", next(iter(pairs)), value[1], start, end)
    if bound := direction(chunk):
        for aliases, units in _UNITS.items():
            if dimension := re.search(aliases, chunk):
                detail = chunk[dimension.end() :].lstrip(" :为是")
                if (
                    value := re.search(rf"{_NUMBER}\s*(?:{units})(?![a-z])", detail)
                ) and not _EMPTY.match(detail):
                    prefix = _UPPER.sub("", _LOWER.sub("", chunk[: dimension.start()]))
                    owner = compact(
                        re.sub(r"(?:规定|允许|要求)$", "", prefix.rstrip("的 "))
                    )
                    yield Assertion(
                        aliases.split("|")[0], owner, bound, value[0], start, end
                    )


def assertions(text):
    for start, end, raw in _clauses(text):
        chunk = normalize(raw)
        if chunk:
            yield from _claim(chunk, start, end)
