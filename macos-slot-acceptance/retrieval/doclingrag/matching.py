import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Field:
    question: str
    evidence: str
    alternatives: str = ""
    table_header: str = ""
    value: str = ""


_DATE = r"\d{4}\s*(?:年\s*\d{1,2}\s*月\s*\d{1,2}|[-/]\d{1,2}[-/]\d{1,2})"
_DURATION = r"[\d一二三四五六七八九十百]+\s*(?:个\s*)?(?:月|工作日|小时|日|天|年)"
_MONEY = r"\d[\d,]*(?:\.\d+)?\s*元"

_FEE_QUESTION = re.compile(
    r"(?P<name>[\u3400-\u9fff]{1,16}?)(?:收费|费用|费)\s*(?:"
    r"(?P<time>(?:从)?(?:什么时候|何时|哪天|几点|何日)"
    r"(?:起算|开始(?:计算|计费|收费|收取|算)?|计算|计费|收费|收取|算起|起)?)"
    r"|(?P<amount>(?:金额\s*)?(?:是|为)?(?:多少(?:元|钱)?|几元)|收费标准是什么))"
)
_WARRANTY_SCOPE = re.compile(r"(?:保修|质保)期(?:\s*(期间|内|外))?")
_FEE_START = re.compile(
    r"(?:自|从)[^,。;!?]{1,40}?(?:日起|时起|起)(?:计算|计费|收费|算|收取)?"
    r"|(?:自|从)[^,。;!?]{1,40}?开始(?:计算|计费|收费|算|收取)"
    r"|(?:\d{1,2}[:：]\d{2}|\d{1,2}\s*[时点])\s*(?:起|开始)(?:计算|计费|收费|算|收取)?"
)
_FEE_AMOUNT = re.compile(rf"(?:为|是|共|合计|收取|按)?\s*{_MONEY}")
_FEE_CLAUSES = re.compile(r"(?<!\d),|,(?!\d)")


@dataclass(frozen=True)
class FeeRequest:
    name: str
    asks_start: bool
    scope: str | None

    def supported_by(self, text: str) -> bool:
        label = re.compile(
            rf"(?:本合同的?|本项目的?)?{re.escape(self.name)}(?:收费|费用|费)"
        )
        value = _FEE_START if self.asks_start else _FEE_AMOUNT
        for sentence in re.split(r"[。;!?]", text):
            sentence = sentence.strip()
            period = _WARRANTY_SCOPE.match(sentence.removeprefix("在"))
            if self.scope is not None and (
                period is None or _fee_scope(period) != self.scope
            ):
                continue
            if period is not None:
                sentence = sentence.removeprefix("在")[period.end() :].lstrip(" ,:的")
            # 不从同段其他费用或后面的无关叙述取金额、时间。
            for clause in _FEE_CLAUSES.split(sentence):
                match = label.match(clause.strip())
                if not match:
                    continue
                detail = clause.strip()[match.end() :].lstrip(" :")
                if value.match(detail) and not re.search(
                    r"未约定|待定|待确认|另行|见附件", detail
                ):
                    return True
        return False


def _fee_scope(period: re.Match[str]) -> str:
    return "外" if period[1] == "外" else "内"


def requested_fee(question: str) -> FeeRequest | None:
    question = question.strip(" \t?。!！")
    period = _WARRANTY_SCOPE.search(question)
    target = re.split(r"[的,。;:]", question)[-1].strip()
    target = target.removeprefix("请问").lstrip()
    target = _WARRANTY_SCOPE.sub("", target).lstrip()
    match = _FEE_QUESTION.fullmatch(target)
    if match is None:
        return None
    return FeeRequest(
        match["name"], match["time"] is not None, _fee_scope(period) if period else None
    )


_FIELDS = (
    Field(r"含税单价|订货单价", r"单价", value=_MONEY),
    Field(r"含税总价|(?:合同|协议)总价", r"总价", value=_MONEY),
    Field(r"运输费用|安装费用", r"运输(?:费用|费)|安装费"),
    Field(
        r"应付(?:金额|多少)|款项金额|(?:初验款|验收款|尾款|预付款)金额|(?:初验款|验收款|尾款|预付款).{0,12}各是多少",
        r"应付金额|应付",
        table_header=r"应付金额",
        value=r"\d",
    ),
    Field(
        r"结算状态|是否(?:已经)?确认|有没有(?:暂缓|支付)",
        r"已支付|待支付|未支付|暂缓|已确认|待确认",
        table_header=r"结算状态|确认状态",
    ),
    Field(r"可用|领用|能用", r"可用数量", table_header=r"可用数量", value=r"\d"),
    Field(r"隔离", r"隔离数量", table_header=r"隔离数量", value=r"\d"),
    Field(r"库存", r"库存", table_header=r"可用数量|隔离数量", value=r"\d"),
    Field(r"初验期限", r"初验期限|完成初验", "完成初验", value=_DURATION),
    Field(
        r"交货地点|卸货位|卸货位置|施工地点|集合点",
        r"(?:交货地点|卸货位置|施工地点|集合点)\s*(?:[:：]|为|是|改为)|\d+\s*号卸货位",
    ),
    Field(
        r"质保.{0,12}(?:开始|起算|计算)|保多久.{0,8}开始",
        r"自.{1,20}(?:起|开始).{0,4}(?:计|算)|(?:起算|开始)日",
        "日起计算",
    ),
    Field(
        r"保修多久|质保时长|质保期|保修期",
        r"(?:质保期|保修期)(?!内)",
        "质保期 保修期",
        value=_DURATION,
    ),
    Field(
        r"尾款.{0,15}(?:什么时候|何时).{0,4}付",
        r"(?:尾款|余款|剩余).{0,40}支付",
        "剩余 支付",
        value=_DURATION,
    ),
    Field(r"签署日期", r"签署日期", value=_DATE),
    Field(r"生效日期", r"生效", "生效", value=_DATE),
    Field(r"签发日期", r"签发日期", value=_DATE),
    Field(r"联调日期", r"联调日期", value=_DATE),
    Field(r"到货日期", r"到货日期", value=_DATE),
    Field(r"结单日期", r"结单日期", value=_DATE),
    Field(
        r"盘点日期|盘点.*哪天|哪天.*盘点",
        r"盘点日期",
        table_header=r"盘点日期",
        value=_DATE,
    ),
    Field(
        r"签收人|复验人|巡检员|处理人|由谁保管",
        r"签收人\s*:|复验人\s*:|巡检员\s*:|处理人\s*:|由.{1,12}保管",
    ),
    Field(r"(?:报警|故障).{0,12}原因", r"报警原因|故障原因|检测确认|由于", "检测确认"),
    Field(r"怎么包装", r"包装|装箱", "装箱"),
    Field(
        r"现场.{0,8}处理(?!人)|操作来固定",
        r"现场处理\s*(?:[:：]|为)|处理方案",
        "处理方案",
    ),
    Field(
        r"多长时间.{0,8}(?:提交|反馈)|(?:提交|反馈).{0,8}(?:多久|时限)|提交期限",
        r"提交|反馈",
        value=_DURATION,
    ),
    Field(r"发现.{0,8}(?:异常|问题)", r"巡检发现|检查发现|异常(?:描述|情况)"),
    Field(r"哪个字段|什么编号", r"编号\s*:|序列号\s*:"),
    Field(r"复核结果|复验.{0,16}(?:连续|多久)", r"复核结果|复验结果"),
    Field(r"外箱破损", r"外箱破损"),
    Field(r"(?:换|更换)(?:显示屏|探头)", r"(?:换|更换)(?:显示屏|探头)"),
    Field(r"\bcpu\b", r"\bcpu\b"),
    Field(r"\bdata\s*set\b", r"\bdata\s*set\b", "data set"),
    Field(r"\binference time\b", r"\binference time\b", table_header=r"inference time"),
)
_SCOPES = (
    (r"原(?:采购)?合同|原定", r"合同|协议", r"变更|补充"),
    (r"变更单|变更之?后|补充通知", r"变更|补充", ""),
    (r"签收单", r"签收单", ""),
    (r"售后(?:维修|服务|扫描)?回执", r"售后(?:维修|服务|扫描)?回执", ""),
)
_QUESTIONS = re.compile(
    r"请问|是多少|是否|有没有|什么时候|哪天|在哪(?:里)?|多少|多久|怎么|什么|谁|哪个|几[个台条件天]"
    r"|分别|哪里|如何|需要|应当|约定|记录的|这个|这笔|这次|目前|还有|里面|做了哪些|哪些|的|[吗呢]$"
)
_TABLE_ROLES = re.compile(r"\b([\d]+|two|four|six|eight)\s+(?:encoder|decoder)\b")
_TABLE_NO = re.compile(r"\btable\s+(\d+)\b")
_EN_NUMBERS = {"two": "2", "four": "4", "six": "6", "eight": "8"}
_PARALLEL = re.compile(r"预付款|初验款|验收款|进度款|尾款|质保金")
_NAMED_LOCATION = re.compile(
    r"(?:^|\s|在|位于|来自)(?:在|位于|来自)?"
    r"((?:(?!在|位于|来自)[\u3400-\u9fff]){1,12}?(?:备件库|仓库|库房|区库|配送中心))"
    r"(?=$|的|中|内|[\s,，、])"
)


@dataclass(frozen=True)
class Intent:
    focus: str
    fields: tuple[Field, ...]
    scopes: tuple[tuple[str, str], ...]
    table_no: str | None
    table_roles: tuple[str, ...]


def interpret(question: str) -> Intent:
    fields = tuple(rule for rule in _FIELDS if re.search(rule.question, question))
    scopes = tuple(
        (include, exclude)
        for pattern, include, exclude in _SCOPES
        if re.search(pattern, question)
    )
    table = _TABLE_NO.search(question)
    roles = tuple(
        _EN_NUMBERS.get(word, word) for word in _TABLE_ROLES.findall(question)
    )
    focus = _QUESTIONS.sub(" ", _TABLE_NO.sub(" ", question))
    for pattern, _, _ in _SCOPES:
        focus = re.sub(pattern, " ", focus)
    focus = re.sub(r"\bdataset\b", "data set", focus).replace("保修", "质保")
    return Intent(focus, fields, scopes, table[1] if table else None, roles)


def requested_cells(question: str, table_rows: list[str]) -> tuple[set[str], set[str]]:
    anchors = {
        cell.strip()
        for row in table_rows
        for cell in row.split("\t")
        if len(cell.strip()) >= 2
        and re.search(r"[a-z\u3400-\u9fff]", cell)
        and _mentions(question, cell.strip())
        and not any(
            re.fullmatch(rule.table_header, cell.strip())
            for rule in _FIELDS
            if rule.table_header
        )
    }
    anchors.update(_NAMED_LOCATION.findall(question))
    anchors.update(_PARALLEL.findall(question))
    anchors = {
        cell
        for cell in anchors
        if not any(cell != other and cell in other for other in anchors)
    }
    stages = {cell for cell in anchors if _PARALLEL.fullmatch(cell)}
    if len(stages) > 1 and re.search(r"和|与|及|、|分别|各", question):
        return anchors - stages, stages
    return anchors, set()


def _mentions(question: str, cell: str) -> bool:
    if cell.isascii():
        return (
            re.search(r"(?<![a-z0-9])" + re.escape(cell) + r"(?![a-z0-9])", question)
            is not None
        )
    return cell in question


def scope_matches(intent: Intent, source: str) -> bool:
    return not intent.scopes or any(
        re.search(include, source) and (not exclude or not re.search(exclude, source))
        for include, exclude in intent.scopes
    )


def field_matches(field: Field, body: str, header_matches: bool) -> bool:
    return bool(
        (header_matches or re.search(field.evidence, body))
        and (not field.value or re.search(field.value, body))
    )
