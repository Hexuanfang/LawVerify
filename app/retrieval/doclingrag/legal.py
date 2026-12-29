"""利用 v2 的原始段落、章节和表格绑定核验中文法律材料。"""

import re
from collections import defaultdict
from pathlib import PurePosixPath

from .index import SearchResult, normalize
from .legal_flow import QUANTITY_QUESTION, asks_about_flow, flow_request

_LEGAL = re.compile(
    r"起诉|诉状|诉讼请求|诉请|请求判令|答辩|辩称|自己承认还欠|法院|本院|判决|[一二]审|判给|判付"
    r"|银行回单|银行流水|转账|付款人|收款人|打给|退回?给|汇给|汇入|转给|付给|汇款|从.+收到"
    r"|证据目录|证明目的|质证|采信|原件|证据[一二三四五六七八九十百\d]+"
    r"|裁判结果|判法|判项|主文"
)
_PARTY = r"[\u3400-\u9fff·]{2,36}?"
_KIND = r"货款|欠款|本金|借款|租金|押金|保证金|服务费|工程款|赔偿金|利息|违约金|运费|劳务费|维修费|保管费|加工费|尾款|定金"
_PURPOSE = rf"(?:{_KIND}|[\u3400-\u9fff]{{1,10}}?(?:费用|费|款|金|补贴))"
_AMOUNT = r"[人民币￥¥\s]*[零〇一二三四五六七八九十百千万亿两壹贰叁肆伍陆柒捌玖拾佰仟萬\d,.点]+\s*(?:元整|圆整|元|圆)"
_END = rf"(?:{QUANTITY_QUESTION})?"
_MONEY = {
    "claim": rf"(?:原告)?(?P<c>{_PARTY})(?:诉请|请求(?:法院)?判令|要求判令)(?:被告)?(?P<d>{_PARTY})(?:向(?:其|原告))?(?:支付|给付|偿还|返还)",
    "order": rf"(?:被告)?(?P<d>{_PARTY})(?:应)?向(?:原告)?(?P<c>{_PARTY})(?:支付|给付|偿还|返还)",
    "finding": rf"(?:被告)?(?P<d>{_PARTY})(?:尚欠|仍欠)(?:原告)?(?P<c>{_PARTY})",
    "defense": rf"(?:被告)?(?P<d>{_PARTY})(?:辩称|答辩称)(?:尚欠|仍欠)",
}
_RELATIONS = {
    "claim": r"(?:原告)?C(?:在(?:民事)?起?诉状[中里上]?|起诉(?:时|的时候)?)?(?:诉请|起诉要求|要求|请求(?:法院)?(?:判令)?)(?:被告)?D(?:给付?|支付|偿还|赔偿|返还)(?:其|原告|C)?",
    "order": r"(?:法院)?(?:STAGE)?(?:法院)?(?:判令|判决|判处|判)(?:被告)?D(?:应)?(?:给|向|支付给)(?:原告)?C(?:支付|给付|偿还|返还)?",
    "finding": r"(?:法院|本院)(?:查明|认定)(?:被告)?D(?:尚欠|仍欠|欠)(?:原告)?C",
    "defense": r"(?:被告)?D(?:自己承认|辩称|在答辩状中称)(?:尚欠|还欠|仍欠)",
}
_DOC = {
    "claim": r"起诉状",
    "order": r"判决",
    "finding": r"判决",
    "defense": r"答辩状",
    "transfer": r"银行.*(?:回单|流水|凭证)|转账(?:回单|凭证)|电子回单",
    "purpose": r"证据目录|证据清单",
    "objection": r"庭审笔录|质证意见",
    "adoption": r"判决|裁定",
}
_NAME = re.compile(r"《([^《》]+)》")
_NUMBER = r"证据(?:编号)?[零〇一二三四五六七八九十百\d]+"
_COLUMNS = {
    "d": ("付款人", "付款户名", "付款方", "转出方"),
    "c": ("收款人", "收款户名", "收款方", "转入方"),
    "amount": ("转账金额", "交易金额", "金额"),
    "purpose": ("附言", "用途", "摘要", "交易用途"),
}


def _clean(text):
    return normalize(text).replace(" ", "")


def legal_question(text):
    return (
        _LEGAL.search(text)
        or (
            _NAME.search(text)
            and re.search(r"质疑|异议|认可|怎么看|真实性|关联性|合法性", text)
        )
        or (re.search(_PURPOSE, text) and asks_about_flow(text))
    )


def _scope(q, source):
    # 案卷目录名或文书名前缀是可复核的范围，不能丢弃不匹配的卷名。
    for part in PurePosixPath(source).parts:
        stem = PurePosixPath(part).stem
        named = re.match(r"^(.+?(?:卷|案))", stem)
        if named and q.startswith(named[1]):
            return re.sub(
                r"^(?:一案)?(?:[中里内]的?|的)?[，,：:]?", "", q[len(named[1]) :]
            )
    return q


def _relation(q, role, d, c, kind, metadata):
    if not d or d == c or not kind:
        return False
    words = {d: "D", kind: "K"}
    if c:
        words[c] = "C"
    expression = "|".join(re.escape(s) for s in sorted(words, key=len, reverse=True))
    q = re.sub(expression, lambda m: words[m[0]], q)
    # 只消去不改变事实角色的问句外壳。
    for stage in ("一审", "二审", "再审"):
        if stage in q:
            if stage not in metadata:
                return False
            q = q.replace(stage, "STAGE")
    suffix = (
        rf"(?:的)?(?:那笔|这笔)?(?:银行)?(?:转账)?(?:具体)?(?:多少(?:元|钱)?)?K{_END}"
    )
    patterns = [_RELATIONS[role] + suffix]
    if role == "order":
        # 提取审级后，将裁判来源和给付义务分别归一化；其余限定原样保留。
        q = re.sub(
            r"^(?:按(?:照)?|根据|依照)?(STAGE)?的?(?:法院)?(?:裁判结果|判决结果|判法|判项|判决主文|裁判主文|判决书)(?:来看|中|里|上)?[,，:]?",
            r"\1判",
            q,
        )
        q = re.sub(
            r"(?:最后|最终|到底)?(?:应当|应该|必须|应|须|要|得)(?:付给|支付给|给|向)",
            "给",
            q,
        )
        q = q.replace("判D付给", "判D给")
        patterns.append(
            r"(?:根据)?(?:STAGE)?(?:判决主文|判决书|判决)(?:载明|中|里)?[,，:]?D(?:应|须)?(?:向|给)C(?:支付|给付|偿还|返还)"
            + suffix
        )
    if role == "claim":
        patterns.append(
            r"(?:在)?起诉状(?:中|里)?[,，:]?(?:原告)?C(?:向D主张|诉请D(?:支付|给付)|要求D(?:支付|给付))"
            + suffix
        )
    return any(re.fullmatch(pattern, q) for pattern in patterns)


def _transfer(text, cells):
    if re.search(r"失败|撤销|冲正|作废|预约|待处理|待确认|未完成", text):
        return None
    fields = {}
    for key, labels in _COLUMNS.items():
        if cells:
            values = [
                (
                    col,
                    val + "元"
                    if label.endswith("(元)") and not val.endswith("元")
                    else val,
                )
                for col, label, val in cells
                if label.removesuffix("(元)") in labels
            ]
        else:
            pattern = (
                r"(?:^|[。;，,])(?:"
                + "|".join(labels)
                + r"):((?:[^。;，,]|(?<=\d),(?=\d))+)"
            )
            values = [(key, v) for v in re.findall(pattern, text)]
        if len(values) != 1:
            return None
        fields[key] = values[0]
    if len({col for col, _ in fields.values()}) != len(fields):
        return None
    d, c, amount, purpose = (fields[key][1] for key in _COLUMNS)
    kind = re.fullmatch(rf"(?:支付|退还|返还|退回|清偿|归还)?({_PURPOSE})", purpose)
    if re.fullmatch(_AMOUNT, amount) and kind:
        return d, c, kind[1], purpose
    return None


def _money(q, role, text, title, scoped):
    prefixes = {
        "claim": r"(?:诉讼请求[:：])?",
        "defense": r"(?:答辩意见[:：])?",
        "finding": r"(?:(?:本院|经审理)查明[,，:]?)",
        "order": r"(?:(?:判决如下|判决主文)[:：])?(?:[一二三四五六七八九十\d]+[、.])?",
    }
    if role == "order" and not (
        re.search(r"判决主文|判决如下|裁判主文", title)
        or re.match(r"判决如下:|判决主文:", text)
    ):
        return False
    if role in {"claim", "order"}:
        label = "诉讼请求|诉请" if role == "claim" else "判决主文|裁判主文|判项"
        wanted = re.fullmatch(
            rf"(?:(一审|二审|再审)的?)?(?:{label})(?:的原文是什么|原文|是什么|怎么写的)",
            q,
        )
        if wanted and scoped and (not wanted[1] or wanted[1] in title):
            return re.match(prefixes[role] + _MONEY[role], text) is not None or (
                role == "order"
                and re.fullmatch(
                    r"(?:[一二三四五六七八九十]+、)?驳回.+诉讼请求。?", text
                )
            )
    # “尚欠乙方货款”的主体与款项之间没有动词分隔。
    kind_pattern = _KIND if role == "finding" else _PURPOSE
    fact = re.fullmatch(
        prefixes[role]
        + _MONEY[role]
        + rf"(?P<kind>{kind_pattern})(?:为|计)?{_AMOUNT}[。.]?",
        text,
    )
    return fact and _relation(
        q, role, fact["d"], fact.groupdict().get("c"), fact["kind"], title
    )


def _reference(q, role, text):
    # 锁定引述的证据名称、编号和说话人，再检验发言性质。
    name = _NAME.search(text)
    if not name or len(_NAME.findall(text)) != 1:
        return False
    number = re.search(_NUMBER, text)
    ref = (rf"(?:{re.escape(number[0])})?" if number else "") + re.escape(name[0])
    if role == "purpose":
        return re.fullmatch(
            rf"(?:{_NUMBER}[:、]?)?{re.escape(name[0])}[。;，,]?(?:证明目的|拟证明)[:：].+[。]?",
            text,
        ) and re.fullmatch(
            rf"(?:证据目录(?:中|里)?(?:把|将)?)?{ref}(?:的证明目的(?:是什么|为何)|(?:列来|用来|拟)证明什么)",
            q,
        )
    if role == "objection":
        stance = re.fullmatch(
            rf"(?P<role>原告|被告)?(?P<speaker>{_PARTY})对{ref}的(?P<aspect>真实性|合法性|关联性)"
            r"(?P<position>无异议|没有异议|予以认可|有异议|提出异议|不予认可)[。]?",
            text,
        )
        if not stance:
            return False
        speaker = re.escape(stance["speaker"])
        if stance["role"]:
            speaker = rf"(?:{stance['role']})?{speaker}"
        bound = re.sub(ref, "E", q)
        bound = re.sub(speaker, "S", bound)
        bound = re.sub(r"^(?:对|对于|关于)E[,，]S", "S对E", bound)
        disputed = stance["position"] in {"有异议", "提出异议", "不予认可"}
        if re.fullmatch(
            r"S(?:对E(?:的)?(?:质疑|提出异议|有异议|不认可)|质疑E|不认可E)(?:的)?(?:是)?(?:什么|哪一?点|哪一?方面|哪一项)",
            bound,
        ):
            return disputed
        aspect = re.escape(stance["aspect"])
        return bool(
            re.fullmatch(
                rf"S(?:对E(?:的{aspect})?的质证意见(?:是什么|如何)|怎么看E的{aspect}|对E的{aspect}(?:有无|有没有|是否有)异议)",
                bound,
            )
        )
    return (
        re.fullmatch(
            rf"本院(?:对{ref}(?:的真实性)?(?:予以|不予)采信|(?:采信|不予采信){ref})[。]?",
            text,
        )
        and re.fullmatch(
            rf"(?:本院|法院)(?:是否|有没有)采信(?:了)?{ref}(?:的真实性)?", q
        )
        and ("真实性" not in q or "真实性" in text)
    )


def _supports(question, item, title, cells, source):
    q = _scope(question, item.source)
    filename = _clean(PurePosixPath(item.source).stem)
    document_heading = _clean(title.splitlines()[0]) if title else ""
    title = _clean(title)
    text = _clean(item.text)
    # 排除仅摘引目标材料的目录、草稿等二手来源。
    if re.search(r"草稿|摘要|摘录|转述|作废|节选", filename):
        return False
    original = re.fullmatch(
        r"(?:《(.+?)》|([^《》]+?))原件(?:中|上|里)?(?:的)?(经办人|签收人|签署日期)(?:是谁|是哪天|是什么)",
        q,
    )
    if original:
        named = original[1] or original[2]
        return (
            filename == named + "原件"
            and re.fullmatch(re.escape(original[3]) + r":[^。;:]+[。]?", text)
            and not re.search(r"未填写|不详|待定|空白|未知|见附件|:无[。]?$", text)
        )
    for role, doc in _DOC.items():
        if not re.search(doc, filename) and (
            any(re.search(marker, filename) for marker in _DOC.values())
            or not re.fullmatch(
                r"(?:民事|电子|网上)?(?:" + doc + r")(?:书)?", document_heading
            )
        ):
            continue
        if role == "transfer":
            fields = _transfer(text, cells)
            if fields and flow_request(q, *fields):
                return True
        elif role in _MONEY:
            if _money(
                q,
                role,
                text,
                filename + " " + title,
                source is not None or q != question,
            ):
                return True
        elif _reference(q, role, text):
            return True
    return False


def verify_legal(question, candidates, rows, limit, source):
    q = re.sub(r"^(?:请问|请查一下|请查)", "", _clean(question)).strip("?。")
    details = defaultdict(list)
    for row in rows:
        details[row["source"], row["position"], row["body"]].append(row)
    matched = []
    for item in candidates:
        found = details.get((item.source, item.position, item.text))
        if not found:
            continue
        cells = [
            (r["column_number"], _clean(r["label"]), _clean(r["cell_value"]))
            for r in found
            if r["label"] is not None
        ]
        if _supports(q, item, found[0]["title"], cells, source):
            matched.append(item)
    return SearchResult(candidates, matched[:limit] if len(matched) == 1 else [])
