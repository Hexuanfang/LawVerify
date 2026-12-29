import re
from collections.abc import Callable
from dataclasses import dataclass

_HAN = r"[\u3400-\u9fff]"
_END = r"(?:\s*(?:是|为)?(?:什么|多少|几个|哪个|哪一个|哪天|多久|多大|哪种)(?:号码|地址|数值|值)?|\s*)$"
_PHONE_LABEL = r"手机号码|手机号|联系电话|办公电话|固定电话|座机号码|座机号|座机|电话号码|电话|传真号码|传真号|传真"
_EMAIL_LABEL = r"电子邮箱|联系邮箱|电子邮件地址|邮箱|电子邮件"
_RATE_LABEL = r"结算汇率|兑换汇率|汇率|兑换比率|货币兑换比例"
_MOBILE = r"(?<!\d)(?:\+?86[\s-]?)?1[3-9]\d(?:[\s-]?\d{4}){2}(?!\d)"
_FIXED_PHONE = r"(?<!\d)(?:\(?0\d{2,3}\)?[\s-]?)?\d{7,8}(?!\d)"
_EMAIL = r"\b[a-z0-9.!#$%&'*+/=?^_~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+\b"
_NUMBER = r"[+-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
_UNITS = {
    "噪声|噪音|声级": r"db(?:\s*\(\s*a\s*\))?|分贝",
    "照度": r"lx|lux|勒克斯",
    "温度|气温": r"℃|°\s*c|摄氏度|度",
    "湿度": r"%",
    "压力|压强|水压|气压": r"(?:[kmg]pa|pa|bar|兆帕|千帕|帕)",
    "电流": r"ma|ka|a|毫安|千安|安培",
    "电压": r"kv|mv|v|千伏|毫伏|伏特",
    "功率": r"kw|mw|w|千瓦|瓦",
    "重量|载重|负荷": r"kg|吨|千克|公斤",
    "排量|流量": r"l/min|m3/h|升(?:每分钟|/分钟)?|立方米(?:每小时|/小时)?",
}
_UPPER = r"上限|限值|最大|最高|不超过|不得超过|不得高于|至多|≤|<="
_LOWER = r"下限|最低|最小|不低于|不得低于|至少|≥|>="
_EXPIRY = r"(?:\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|\d{4}-\d{1,2}-\d{1,2}|\d+\s*(?:个\s*)?(?:年|月|天|日))"
_CURRENCIES = (
    r"美元|(?<![a-z])usd(?![a-z])",
    r"人民币|(?<![a-z])(?:cny|rmb)(?![a-z])",
    r"欧元|(?<![a-z])eur(?![a-z])",
    r"日元|(?<![a-z])jpy(?![a-z])",
    r"英镑|(?<![a-z])gbp(?![a-z])",
    r"港币|港元|(?<![a-z])hkd(?![a-z])",
)
_SCOPE_SPLIT = re.compile(r"[的,;:。]|(?:里|中)(?=所|写|记|是|现场)|换算成|换算为")
_SCOPE_FILLER = re.compile(
    r"^(?:请(?:问|给|提供|查找)?|可否)|(?:所?记录|写明|要求|约定|允许|需要|用于|使用|结算)+$"
)
_SUBJECT_MODIFIERS = re.compile(r"日常|业务")
_SENTENCE_END = re.compile(r"[。;；!?！？\n]|\.(?=\s+[a-z]|\s*$)")
_CLAUSE_END = re.compile(r"(?<!\d),|,(?!\d)|，")
_NO_VALUE = re.compile(
    r"未(?:填写|公布|提供|规定|指定|约定)|暂无|待(?:定|补录|确认|补充)|另行通知"
)
_ROLE_VALUE = re.compile(
    rf"^(?P<role>{_HAN}{{2,24}}(?:联系人|负责人|值班员|值守人员))\s*:\s*{_HAN}{{2,5}}$"
)
_RECORD_FIELD = re.compile(
    r"(?P<prefix>.*?)(?P<field>现场复验人|复验人|现场签收人|签收人|现场处理人|处理人|"
    r"复核结果|复验结果|故障原因|报警原因|现场处理)"
    r"(?:姓名)?(?:做了哪些操作|做了什么|有何措施|(?:是|为)?(?:什么|谁|哪位))$"
)
_CAUSE_QUESTION = re.compile(r"(?P<subject>.+?)的?(?:故障|异常)(?:是)?因为什么$")
_RECORD_SCOPE = re.compile(
    r"(?P<record>.*?(?:回执|回单|报告|记录|(?:复核|复验|签收|维修|处理)单))"
    r"(?:(?:里|中|上|内)的?|的)?(?P<subject>.*)$"
)
_RECORD_LABELS = {
    "复验人": r"(?:现场)?复验人",
    "现场复验人": r"现场复验人",
    "签收人": r"(?:现场)?签收人",
    "现场签收人": r"现场签收人",
    "处理人": r"(?:现场)?处理人",
    "现场处理人": r"现场处理人",
    "复核结果": r"复核结果|复验结果",
    "复验结果": r"复验结果|复核结果",
    "故障原因": r"故障原因|报警原因|(?:现场)?检测确认",
    "报警原因": r"报警原因|故障原因|(?:现场)?检测确认",
    "现场处理": r"现场处理(?!人)|处理方案",
}
_EN_CONDITION = re.compile(
    r"^(?:when (?:does|do|will|can)|under what conditions? (?:does|do|will|can)) "
    r"(?P<subject>.+?) (?:(?:begin|start) (?:to )?)?"
    r"(?P<verb>run|open|close|stop|activate|start|lock|turn|reset|enable|engage|release|trigger|running|locking)"
    r"(?P<object> (?:green|red|amber))?(?: automatically)?$"
)
_CONDITION_CUE = (
    r"\b(?:only when|when|once|only after|after|upon|provided(?: that)?|if)\b"
)


def _subject_form(text: str) -> str:
    return _SUBJECT_MODIFIERS.sub("", text)


def _record_form(text: str) -> str:
    text = re.sub(r"(?:扫描|影印)(?=回执|回单|单|记录|报告)", "", _subject_form(text))
    return re.sub(r"^(?:这份|该份|这张|该张|该)", "", text)


def _record_scope(scope: str, source: str) -> bool:
    scope = _record_form(scope)
    source = _record_form(source)
    core = re.sub(r"(?<=维修)记录$", "", scope)
    return scope in source or (core != scope and core in source)


def _anchors(prefix: str) -> tuple[str, ...]:
    result = []
    for part in _SCOPE_SPLIT.split(prefix):
        piece = _subject_form(_SCOPE_FILLER.sub("", part.strip())).strip(" \t-")
        if (
            len(piece) >= 2
            and re.search(r"\w", piece)
            and piece not in {"合同", "协议", "记录"}
        ):
            result.append(piece)
    return tuple(dict.fromkeys(result))


@dataclass(frozen=True)
class Target:
    label: str
    value: str
    anchors: tuple[str, ...] = ()
    qualifiers: tuple[str, ...] = ()
    condition: bool = False
    contact: bool = False
    record: str = ""
    labeled_field: bool = False

    def supported_by(
        self,
        body: str,
        context: str,
        source: str,
        tokenize: Callable[[str], list[str]],
        observation: str = "",
    ) -> bool:
        context = f" {context} "
        if self.record and not (
            _record_scope(self.record, source)
            or f" {' '.join(tokenize(self.record))} " in context
        ):
            return False
        scope = tuple(
            term
            for term in self.anchors
            if term not in _record_form(source)
            and f" {' '.join(tokenize(term))} " not in context
            and term not in observation
        )
        for sentence in _SENTENCE_END.split(body):
            if self.condition:
                if (
                    all(re.search(rule, sentence) for rule in self.qualifiers)
                    and re.search(self.label, sentence)
                    and re.search(self.value, sentence)
                ):
                    return True
                continue
            clauses = _CLAUSE_END.split(sentence)
            for i, clause in enumerate(clauses):
                if not all(re.search(rule, clause) for rule in self.qualifiers):
                    continue
                field = re.search(self.label, clause)
                if field is None:
                    continue
                scope_text = _subject_form(clause)
                if self.contact and i and not clause[: field.start()].strip():
                    previous = _ROLE_VALUE.fullmatch(clauses[i - 1].strip())
                    if previous:
                        # 仅允许相邻的人名标签为无主语的联系方式提供归属。
                        scope_text = _subject_form(previous[0])
                if not all(term in scope_text for term in scope):
                    continue
                detail = clause[field.end() :]
                if not _NO_VALUE.search(detail) and re.search(self.value, detail):
                    return True
        return False


def _contact(question: str) -> Target | None:
    patterns = (
        (rf"(?P<label>{_PHONE_LABEL}){_END}", "phone"),
        (rf"(?P<label>{_EMAIL_LABEL}){_END}", "email"),
        (r"(?:应)?发邮件到哪个地址$", "email"),
    )
    for pattern, family in patterns:
        match = re.search(pattern, question)
        if not match:
            continue
        prefix = re.sub(
            r"(?:需要用哪个|用哪个|请给|请提供)$", "", question[: match.start()]
        )
        anchors = _anchors(prefix)
        alias = match.groupdict().get("label") or ""
        value_prefix = r"^[\s:为是]+"
        if family == "email":
            return Target(_EMAIL_LABEL, value_prefix + _EMAIL, anchors, contact=True)
        if "传真" in alias:
            return Target(
                r"传真(?:号码|号)?", value_prefix + _FIXED_PHONE, anchors, contact=True
            )
        if "手机" in alias:
            return Target(
                r"手机(?:号(?:码)?)?|移动电话|联系电话",
                value_prefix + _MOBILE,
                anchors,
                contact=True,
            )
        if alias in {"办公电话", "固定电话", "座机号码", "座机号", "座机"}:
            return Target(
                r"办公电话|固定电话|座机(?:号码|号)?",
                value_prefix + _FIXED_PHONE,
                anchors,
                contact=True,
            )
        return Target(
            r"手机(?:号(?:码)?)?|移动电话|联系电话|办公电话|固定电话|座机(?:号码|号)?|电话",
            value_prefix + rf"(?:{_MOBILE}|{_FIXED_PHONE})",
            anchors,
            contact=True,
        )
    return None


def _limit(question: str) -> Target | None:
    upper = re.search(_UPPER, question)
    lower = re.search(_LOWER, question)
    if not (upper or lower):
        return None
    for aliases, unit in _UNITS.items():
        field = re.search(aliases, question)
        if not field:
            continue
        subject = re.sub(r"最大|最高|最小|最低|允许", "", question[: field.start()])
        suffix = re.sub(
            rf"(?:{_UPPER}|{_LOWER}|允许|到|多少|是|为)",
            "",
            question[field.end() :],
        ).strip()
        if suffix:
            continue
        anchors = _anchors(subject)
        qualifiers = (_UPPER,) if upper else (_LOWER,)
        return Target(aliases, rf"{_NUMBER}\s*(?:{unit})(?![a-z])", anchors, qualifiers)
    return None


def _record_target(question: str) -> Target | None:
    cause = _CAUSE_QUESTION.fullmatch(question)
    match = _RECORD_FIELD.fullmatch(question)
    if cause:
        prefix, field = cause["subject"], "故障原因"
    elif match:
        prefix, field = match["prefix"].strip(), match["field"]
    else:
        return None
    if not prefix or prefix == "维修":
        return None
    scope = _RECORD_SCOPE.fullmatch(prefix)
    record = scope["record"] if scope else ""
    subject = (scope["subject"] if scope else prefix).rstrip().removesuffix("的")
    qualifier = re.search(r"(启动|运行|通电|供电)后$", subject)
    if qualifier:
        subject = subject[: qualifier.start()]
    subject = re.sub(r"(?:期间|之后|后|时|中|上|里)$", "", subject)
    return Target(
        _RECORD_LABELS[field],
        r"^\s*[:为是]\s*(?!无(?:[。;!?]|$)|未知|未填|无记录)[^\s:：-]",
        _anchors(subject),
        qualifiers=(qualifier[1],) if qualifier else (),
        record=record,
        labeled_field=True,
    )


def requested_target(question: str) -> Target | None:
    question = question.strip(" \t?。!！")
    rate_pair = re.search(r"\bexchange rate from ([a-z ]+?) to ([a-z ]+)$", question)
    if rate_pair:
        pair = rf"\bfrom {re.escape(rate_pair[1])} to {re.escape(rate_pair[2])}\b"
        return Target(pair, rf"^\s*(?:is|was|:|=)\s*{_NUMBER}")
    maker = re.fullmatch(
        r"what is the (?:maker|manufacturer) of (?:the )?(.+)", question
    )
    if maker:
        return Target(
            r"\b(?:made by|manufactured by|manufacturer|maker)\b",
            r"^\s*(?:(?:is|was|:)\s*)?(?!unknown\b|unspecified\b)[a-z0-9]",
            anchors=(maker[1],),
        )
    contact = _contact(question)
    if contact:
        return contact
    if re.search(rf"(?:{_RATE_LABEL}){_END}", question):
        rate = rf"^[\s:为是]+{_NUMBER}(?![\d.,]|\s*(?:元|年|月|日|天|小时|分钟))"
        currencies = sorted(
            (match.start(), pattern)
            for pattern in _CURRENCIES
            if (match := re.search(pattern, question))
        )
        if len(currencies) > 2:
            return Target(_RATE_LABEL, rate, qualifiers=(r"(?!)",))
        if len(currencies) == 2:
            first, second = (pattern for _, pattern in currencies)
            pair = rf"(?:{first})\s*(?:换算成?|换算为|兑换|兑|对|/|换)\s*(?:{second})"
            return Target(_RATE_LABEL, rate, qualifiers=(pair,))
        return Target(_RATE_LABEL, rate, qualifiers=tuple(p for _, p in currencies))
    limit = _limit(question)
    if limit:
        return limit
    if match := re.search(
        rf"的(?P<field>{_HAN}{{2,20}}?(?:有效期|截止日期)){_END}", question
    ):
        literal = match["field"]
        return Target(re.escape(literal), _EXPIRY, _anchors(question[: match.start()]))
    record = _record_target(question)
    if record:
        return record
    if match := _EN_CONDITION.fullmatch(question):
        verb = match["verb"]
        stem = {"running": "run", "locking": "lock"}.get(verb, verb)
        inflections = rf"\b(?:{stem}|{stem}s|{stem}ed|{stem}ing|{stem.rstrip('e')}ing|{stem}ning)\b"
        obj = match["object"]
        if obj:
            inflections += re.escape(obj)
        subject = match["subject"].removeprefix("the ").removeprefix("a ")
        condition = rf"{_CONDITION_CUE}\s+\S+\s+\S+"
        return Target(
            inflections,
            condition,
            qualifiers=(rf"\b{re.escape(subject)}\b",),
            condition=True,
        )
    return None
