"""以问句的论元和谓词在裁判事实中定位可引用的同一事件。"""

import re
from functools import lru_cache
from pathlib import PurePosixPath

from .index import SearchResult, normalize
from .payment_alignment import aligned_parties, role_query
from .transaction_facts import independent_loans
from .transaction_facts import parse as transaction_request
from .transaction_facts import resolve as transaction_parties

_WH = re.compile(r"哪些人|哪一?方|哪家(?:公司|单位)|哪个(?:被告人|单位|人)|何人|谁")
_SPECIAL = re.compile(
    r"回单|流水|到账|入账|原件|凭证|银行记录|诉请|请求判令|起诉状|主文|判项|判令|应当|应该|是否|未曾|有没有|有无"
)
_EVENT = re.compile(
    r"赔付|缴付|交付|发放|出资|退还|退赃|领取|收取|转账|汇款|打款|偿还|返还|借给|借款|代收|代付|理赔|支付|赔偿|给付|收受|归还|转来|付给|收到|汇出"
)
_UNASSERTED = re.compile(
    r"请求|诉请|诉称|辩称|认为|主张|判令|判决如下|应当|应予|须向|应向|(?:应|须|需|将要|尚待)(?:支付|偿还|赔偿|领取|退还)|拟|计划|约定|尚未|没有|并未|拒绝|未曾|未付|未收|未向|未给|未将|未能|未予|未履行|若|假如|是否"
)
_MONEY = r"(?:人民币)?(?:\d+(?:[.,]\d+)*[十百千万亿]?|[零〇一二三四五六七八九十百千万亿两]+)(?:元|圆|万某)"
_PERSON = r"(?P<party>[\w·、]{1,40}?)"
_DECOR = r"(?:了|的|进行|已|曾|全部|共计|人民币|本案当事人|被害人|当事人|具体|另行|该笔|涉案)*"
_QUERY_PREFIX = re.compile(
    r"^(?:(?:请问|根据|按照|按|据)?(?:本案|本院|法院)?(?:裁判文书|判决书|文书)(?:记载|载明|中|里|上|显示)*[,，:：]?|请问)"
)
_FACT_DOC = re.compile(r"判决|裁定|裁判文书")
_SECONDARY = re.compile(
    r"草稿|摘要|转述|作废|诉讼请求|判决主文|判决如下|裁判主文|答辩意见|原告诉称|被告辩称"
)


def _canon(text):
    text = normalize(text).replace(" ", "").strip("?。")
    for original, canonical in (
        ("医药费", "医疗费"),
        ("拆迁赔偿", "拆迁补偿"),
        ("赔付", "赔偿"),
        ("退出非法所得", "退还非法所得"),
        ("领走", "领取"),
        ("交给", "交付给"),
        ("打给", "转给"),
        ("汇给", "转给"),
        ("案件后", "案发后"),
    ):
        text = text.replace(original, canonical)
    return text


def _pattern(text):
    # 原样保留实体、数字和用途，只允许语法虚词及有限的修饰语。
    # 允许同一金额前显式标注人民币，金额仍须出现在相同对象的原有位置。
    parts = re.split(
        r"(◇|了|的|等费用|及|进行|对|向|(?<![\d.])\d+(?:\.\d+)?[万千百亿]?[元圆])", text
    )
    return "".join(
        _PERSON
        if p == "◇"
        else _DECOR
        if p in {"了", "的", "等费用", "进行"}
        else r"对(?:本案当事人|被害人|原告|被告)?"
        if p == "对"
        else r"(?:在[^,。;]{1,20}(?:中|时),)?向"
        if p == "向"
        else "(?:及|和|、)"
        if p == "及"
        else r"(?<![\d.])(?:人民币)?" + re.escape(p)
        if re.fullmatch(r"\d+(?:\.\d+)?[万千百亿]?[元圆]", p)
        else re.escape(p)
        for p in parts
        if p
    )


@lru_cache(maxsize=256)
def _frames(q):
    q = _WH.sub("◇", q)
    if q.count("◇") != 1:
        return []
    q = re.sub(r"^是(?=◇)", "", q)
    templates = [_pattern(q)]
    if "的经济损失" in q:
        templates.append(
            _pattern(q).replace(
                _DECOR + "经济损失", r"(?:因[^,。;]{1,10}造成)?的?经济损失"
            )
        )
    # 同笔交易可以从收款方叙述，保留问句里的日期、对象及金额。
    m = re.fullmatch(r"(.*?)◇给(.+?)(?:转|打|汇)了?(" + _MONEY + r")", q)
    if m:
        when, recipient, money = map(_pattern, m.groups())
        templates.append(
            when
            + r",?"
            + recipient
            + r"收到"
            + _PERSON
            + r"(?:转|汇|打)来(?:的)?"
            + money
        )
    # 接受论元位置保持相同的主动、被动、双宾和反向收费表达。
    m = re.fullmatch(r"(.+?)(?:把|将)(.+?)(?:交付|转|付|打|汇)给了?◇", q)
    if m:
        subject, obj = map(_pattern, m.groups())
        templates.extend(
            [
                subject
                + r"[^,。;]{0,35}?(?:向|给)"
                + _PERSON
                + r"(?:交付|支付|汇出)"
                + obj,
                subject
                + r"[^,。;]{0,30}?(?:将|把)"
                + obj
                + r"(?:交付|转|付|打|汇)给了?"
                + _PERSON,
            ]
        )
    m = re.fullmatch(r"◇(?:支付|缴纳|交纳)了?(.*)", q)
    if m and m[1]:
        amount = re.search(_MONEY, m[1])
        fee = _pattern(re.sub(_MONEY, "", m[1]))
        value = re.escape(amount[0]) if amount else ""
        templates.extend(
            [
                r"(?:向|从)" + _PERSON + r"(?:处)?收取了?" + fee + value,
                _PERSON + r"(?:已)?支付(?:门诊及|部分|全部)?" + fee + value,
            ]
        )
    m = re.fullmatch(r"(.+?)(?:由|被)◇(领取|支付|赔偿|退还)", q)
    if m:
        obj, verb = map(_pattern, m.groups())
        templates.extend(
            [
                obj + r"(?:全部|已经)?(?:由|被)" + _PERSON + verb,
                _PERSON + verb + r"了?" + obj,
            ]
        )
    m = re.fullmatch(r"(.*?)向◇(发放|支付|偿还|返还)的?(.*)", q)
    if m:
        subject, verb, obj = m.groups()
        templates.append(
            _pattern(subject)
            + r"[^,。;]{0,24}?向"
            + _PERSON
            + r"(?:\([^)]{0,40}\))?(?:违法)?"
            + verb
            + _pattern(obj)
        )
        amount = re.match(_MONEY, obj)
        if amount and obj[amount.end() :]:
            templates.append(
                _pattern(subject)
                + r"(?:于[\d年月日至间]+,)?向"
                + _PERSON
                + r"(?:违法)?"
                + verb
                + _pattern(obj[amount.end() :])
                + r"(?:共计|合计)?(?:人民币)?"
                + re.escape(amount[0])
            )
    m = re.fullmatch(r"◇收取了?(费用|钱款|款项)", q)
    if m:
        templates.append(_PERSON + r"收取了?(?:" + _MONEY + r")?" + m[1])
    if q.startswith("案发后"):
        templates.append(r"案发后,?" + _pattern(q.removeprefix("案发后").lstrip(",")))
    if "退赃" in q or "出资" in q:
        templates.append(_pattern(q).replace("出资成立", r"出资[^,。;]{0,24}成立"))
    # 时间状语可在前一短句，仍要求动作和全部已知宾语紧邻。
    timed = re.fullmatch(r"(.{1,16}(?:后|前|期间))◇(支付|退还|赔偿|领取)了?(.+)", q)
    if timed:
        templates.append(
            _pattern(timed[1])
            + r",?"
            + _PERSON
            + timed[2]
            + r"了?"
            + _pattern(timed[3])
        )
    delegated = re.fullmatch(r"为(.+?)代为(支付|退还|赔偿)(.+?)的是◇", q)
    if delegated:
        templates.append(
            r"(?P<party>"
            + _pattern(delegated[1])
            + r"的(?:家人|家属|亲属|父亲|母亲|代理人))代为"
            + delegated[2]
            + _pattern(delegated[3])
        )
    claim = re.fullmatch(r"◇向(.+?)(?:进行)?了?理赔", q)
    if claim:
        # 将依据从施事中分离，同一事件仅用一个模板判定主体。
        templates[0] = (
            _PERSON
            + r"(?:(?:依据|根据)[^,。;]{1,24}?)?向"
            + _pattern(claim[1])
            + r"(?:进行)?了?理赔"
        )
    expense = re.fullmatch(r"(?:本案中)?(" + _MONEY + r")(.{1,15}费)由◇支付", q)
    if expense:
        templates.append(
            _PERSON
            + r"(?:支付|支出|缴纳)了?"
            + _pattern(expense[2])
            + re.escape(expense[1])
        )
    # 借款人出具借条和在同一张借条内署名，均可直接证明资金角色。
    loan = re.fullmatch(r"(.+?)(?:把钱|将钱|把款项|将款项)?借给了?◇了?", q)
    if loan:
        lender = re.escape(loan[1])
        templates.extend(
            [
                _PERSON
                + r"(?:共同)?向(?:原告|被告)?"
                + lender
                + r"出具(?:了|一份|一张)?借条",
                r"(?:今)?借到(?:原告|被告)?"
                + lender
                + r"(?:人民币|现金)?[^,。;:]{1,60}借款人[:：]"
                + _PERSON,
            ]
        )
    passive = re.fullmatch(r"(.+?)由◇(代收|代付|支付|支出|缴纳)", q)
    if passive:
        templates.append(
            _pattern(passive[1])
            + r"(?:人民币)?"
            + "(?:"
            + _MONEY
            + r")?(?:全部|都)?由"
            + _PERSON
            + r"(?:来)?"
            + passive[2]
        )
    return [
        re.compile(t + (r"(?=$|[,。;:])" if t.endswith(_PERSON) else ""))
        for t in templates
    ]


def _entities(question, text, title):
    text = _canon(text)
    if _SECONDARY.search(title) or ("案发后" in question and "案发后" not in text):
        return set()
    entities = set()
    for frame in _frames(question):
        for match in frame.finditer(text):
            # 从局部事件起点检查否定、主张和拟议行为。
            start = max(text.rfind(c, 0, match.start()) for c in ",。;:") + 1
            clause = text[start : match.end()]
            party = match["party"].strip("的了")
            if re.search(
                r"(?:根据|依据)[^,。;]{1,24}约定向[^,。;]{1,24}进行了理赔$", clause
            ):
                clause = re.sub(r"约定(?=向)", "", clause, count=1)
            if _UNASSERTED.search(clause) or re.search(
                r"未(?:支付|交付|收取|赔偿|领取|退还)", clause
            ):
                continue
            headings = re.findall(
                r"(?:原告诉称|被告辩称|诉讼请求|判决如下)[:，,]|本院查明|经审理查明|本院认定",
                text[: match.start()],
            )
            if headings and headings[-1].endswith((":", ",")):
                continue
            if not party or re.search(
                r"金额|人民币|^\d+元|不详|未知|某笔|^其$|^他$|^她$", party
            ):
                continue
            entities.add(party)
    return entities


_VALUE = r"(?:\d+(?:\.\d+)?|[零〇一二三四五六七八九十百千万亿两]+)"


def _field_test(q):
    # 只接受与所问对象直接相连的字段值。其他问法继续走原先的核验。
    account = re.fullmatch(
        r"(.+?)(?:的)?((?:[\w]{0,12})?(?:账[号户]|卡号))(?:是|为)?(?:多少|什么)", q
    )
    if account:
        return re.compile(
            _pattern(account[1])
            + r"的?"
            + re.escape(account[2])
            + r"(?:号|号码)?(?:为|是|[:：])?\s*\d[\d -]{5,30}\d"
        )
    price = re.fullmatch(r"(.+?)(?:的)?(?:价值|单价|价格)(?:为|是)?(?:多少|几元).*", q)
    if price:
        return re.compile(
            re.escape(price[1]) + r"(?:的)?(?:价值|单价|价格)(?:为|是)?" + _MONEY
        )
    count = re.fullmatch(r"(.*?)有几个(子女|孩子|儿子|女儿)", q)
    if count:
        return re.compile(
            _pattern(count[1])
            + r"(?:生育|育有|共有|有)"
            + _VALUE
            + r"(?:名|个)?"
            + (r"(?:子女|孩子)" if count[2] in {"孩子", "子女"} else count[2])
        )
    purpose = re.fullmatch(r"(.+?)(?:的)?(?:用于|用途)(?:是什么|什么|为何)?", q)
    if purpose:
        return re.compile(
            _pattern(purpose[1]) + r"(?:用于|用作|的用途为|支出用于)[^,。;]{2,}"
        )
    if "陈述" in q and re.search(r"什么|哪些|如何", q):
        return re.compile(
            r"(?:陈述|述称|辩称|诉称)(?:[:]|称|如下[:]|为(?!证))[^。;]{3,}"
        )
    method = re.fullmatch(r"(.+?)的?方式(?:是什么|是|为何)?", q)
    if method:
        return re.compile(_pattern(method[1]) + r"的?方式(?:为|是|[:])[^,。;]{2,}")
    damages = re.fullmatch(r"(.+?赔偿)(.*?)多少(.*?)", q)
    if damages:
        # 金额既可在损失名称前，也可在其后。
        prefix, middle, end = map(_pattern, damages.groups())
        return re.compile(
            prefix + middle + "(?:" + _MONEY + end + "|" + end + _MONEY + ")"
        )
    return None


def verify_judgment(query, result, candidates, titles, limit, db=None, *, phrases=()):
    original = _canon(query)
    q = _QUERY_PREFIX.sub("", original)
    document_requested = q != original and bool(
        _FACT_DOC.search(original) or "文书" in original
    )
    payment_role = bool(
        _WH.search(q) and (_EVENT.search(q) or re.search(r"转给|给.+转|从.+收", q))
    )
    required_source = _SPECIAL.search(q)
    field = _field_test(q)
    alignment = role_query(q)
    request = transaction_request(q) if not required_source else None
    if not (payment_role or field or required_source or alignment or request):
        return result
    narrative = {}
    for item in candidates:
        filename = PurePosixPath(item.source).stem
        title = titles.get((item.source, item.position, item.text), "")
        if _FACT_DOC.search(filename + " " + title) and not _SECONDARY.search(filename):
            narrative[item] = title
    if document_requested:
        result = SearchResult(
            candidates, [item for item in result.matches if item in narrative]
        )
    if not narrative:
        return result
    if required_source:
        # 已有法律核验负责判项、诉请、回单等明确来源；流水问题不能靠普通词匹配放行裁判叙述。
        if re.search(r"回单|流水|到账|入账|交易凭证|银行记录", q):
            return SearchResult(
                candidates, [x for x in result.matches if x not in narrative]
            )
        polar = re.fullmatch(
            r"(.+?)(?:是否|有没有|有无)(?:已经|已)?(赔偿|支付|缴纳|交付)了?(.+)", q
        )
        if polar:
            event = re.compile(
                _pattern(polar[1])
                + r"(?:已|已经|未|没有|并未)?"
                + re.escape(polar[2])
                + r"了?"
                + _pattern(polar[3])
            )
            return SearchResult(
                candidates,
                [
                    item
                    for item in result.matches
                    if item not in narrative or event.search(_canon(item.text))
                ],
            )
        returned = re.fullmatch(
            r"(.+?)(?:是否|有没有|有无)(?:已|已经)?(退还|退回|退赔)(.+)", q
        )
        if returned:
            who, verb, what = returned.groups()
            what = re.sub(r"^(?:所|其)?(?:收受|收到|取得)(?:的)?", "", what)
            statement = re.compile(
                re.escape(who)
                + r"(?:已|已经|尚未|未|没有|并未)?"
                + re.escape(verb)
                + r"(?:了|其|所|收受|收到|的)*"
                + re.escape(what)
            )
            return SearchResult(
                candidates,
                [
                    item
                    for item in result.matches
                    if item not in narrative or statement.search(_canon(item.text))
                ],
            )
        return result
    if payment_role or alignment or request:
        verified = {
            item: names
            for item, title in narrative.items()
            if (names := _entities(q, item.text, title))
        }
        other = [item for item in result.matches if item not in narrative]
        if alignment and not other:
            for item, title in narrative.items():
                if item in verified or _SECONDARY.search(title):
                    continue
                if parties := aligned_parties(alignment, item.text):
                    verified[item] = parties
        if db is not None and request and not other:
            for item, title in narrative.items():
                if item in verified or _SECONDARY.search(title):
                    continue
                if parties := transaction_parties(db, request, item, phrases=phrases):
                    verified[item] = parties
        names = {
            (item.source, name) for item, group in verified.items() for name in group
        }
        if len(names) > 1 and not other and independent_loans(q, verified):
            return SearchResult(candidates, list(verified)[:limit])
        if len(names) != 1 or other:
            return SearchResult(candidates, other if not names else [])
        return SearchResult(candidates, list(verified)[:limit])
    return SearchResult(
        candidates,
        [
            item
            for item in result.matches
            if item not in narrative or field.search(_canon(item.text))
        ],
    )
