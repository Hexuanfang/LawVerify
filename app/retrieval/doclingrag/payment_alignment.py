"""在同一交易子句内对齐动作两侧的参与方、款项和数额。"""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import pairwise

from .index import normalize

_WHO = re.compile(r"哪一?家公司|哪家单位|哪个单位|哪一方|哪些人|哪个人|哪位|何人|谁")
_ACTIONS = {
    "transfer": "转账支付给 汇入 转入 打入 划入 存入 转至 打至 划至 汇至 存至 打到 转到 划到 汇到 发放到 交付给 交给 支付给 付给 打给 汇给 转给 借给",
    "payment": "支付 付款 缴纳 缴付 支出",
    "compensation": "赔偿 赔付 理赔",
    "refund": "退回 退还 返还 退赔 退赃 退出",
    "receive": "收取 领取 收受 收到 领走",
    "withdraw": "取走 提取 支取 取出",
}
_VERBS = {v: k for k, words in _ACTIONS.items() for v in words.split()}
_PREDICATE = re.compile("|".join(sorted(_VERBS, key=len, reverse=True)))
_AMOUNT = re.compile(
    r"(?<![\d.])(?:\d+(?:\.\d+)?|[零〇一二三四五六七八九十百千万亿两]+)(?:[万千百亿]?[元圆]|万某)"
)
_CLAUSE_BREAK = re.compile(r"[,;。！？:\n]")
_ACCOUNT = re.compile(r"(?:银行)?(?:账户|帐户|账号|银行卡|账上|帐上)(?:内|里|上|中)?")
_FILLER = re.compile(
    r"人民币|实际上|实际|该笔|这笔|一笔|已将|款项|钱款|(?:是)?由|[了的把将]|^是|^请问|^中|中$"
)
_NARRATIVE_STOP = re.compile(
    r"原告诉称|被告辩称|诉讼请求|判决如下|公诉机关指控|本院查明|经审理查明|本院认定"
)
_NOT_FACT = re.compile(
    r"不详|不明|未知|不应|不能|并非|未|没有|拒绝|应当|应该|应向|应由|应予|应付|应支|须|需要|拟|同意将|打算|计划|将要|要求|约定|主张|请求|认为|判令|否认|如果|若|是否"
)
_PARTY = re.compile(
    r"(?:原告|被告人?|被害人|当事人|案外人|第三人)(?:的)?|"
    r"[\u3400-\u9fff](?:[x\d]{0,3}某|x+\d*|\d+(?!\d))|"
    r"公司|银行|企业|中心|商行|单位|支行|商店|合作社|事务所|父亲|母亲|亲属|家属|丈夫|妻子|会计|司机"
)


def _clean(text):
    text = normalize(text).replace(" ", "").replace("帐", "账")
    text = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)
    return text.replace("医药费", "医疗费").replace("块钱", "元")


def _argument(text):
    return _FILLER.sub("", _ACCOUNT.sub("", _AMOUNT.sub("", text))).strip("，,。?：:")


def _aligned(needle, haystack):
    """所有已知字符须对齐；限制间隙，避免把不同名称的单字拼成实体。"""
    if not needle or needle in haystack:
        return True
    blocks = SequenceMatcher(
        None, needle, haystack, autojunk=False
    ).get_matching_blocks()[:-1]
    if sum(b.size for b in blocks) != len(needle) or not blocks:
        return False
    return all(
        re.fullmatch(
            r"(?:的|了|已|实际|具体|全部|人民币|被害人|当事人|原告|被告人?)*",
            haystack[a.b + a.size : b.b],
        )
        for a, b in pairwise(blocks)
    )


@dataclass(frozen=True)
class RoleQuery:
    action: str
    target_after: bool
    before: str
    after: str
    amounts: tuple
    account: bool
    organization: bool
    sender: str


@lru_cache(maxsize=256)
def role_query(question):
    q = _clean(question).strip("。?")
    q, n = _WHO.subn("◇", q)
    if (
        n != 1
        or _NOT_FACT.search(q)
        or re.search(
            r"原件|银行流水|回单|凭证|到账|入账|诉请|判项|主文|上诉|担保人|为什么|怎么|多少|哪些证据",
            q,
        )
    ):
        return None
    verbs = [
        m
        for m in _PREDICATE.finditer(q)
        if not (
            m[0] in {"付款", "赔偿", "赔付", "理赔"}
            and (
                q[: m.start()].endswith(("首", "预"))
                or q[m.end() :].startswith(("款", "金"))
            )
        )
    ]
    if len(verbs) != 1:
        return None
    verb = verbs[0]
    left, right = q[: verb.start()], q[verb.end() :]
    # “支付某费用的是谁”把施事移到句尾。支付给谁仍是资金的去向。
    if right.endswith(("的是◇", "者是◇")):
        left, right = "◇" + left, right[:-3]
    action = _VERBS[verb[0]]
    target_after = "◇" in right
    if target_after and action not in {"transfer", "refund"}:
        return None
    if not target_after and re.search(r"(?:向|给|从|对)◇", left):
        return None
    before = _argument(left.replace("◇", ""))
    after = _argument(right.replace("◇", ""))
    amounts = tuple(_AMOUNT.findall(q))
    if not before and not after and not amounts:
        return None
    sender = re.match(r"(.+?)[把将]", left) if target_after else None
    return RoleQuery(
        action,
        target_after,
        before,
        after,
        amounts,
        bool(_ACCOUNT.search(q)),
        bool(re.search(r"哪.*?(?:公司|单位)", question)),
        _argument(sender[1]) if sender else "",
    )


def _answer_side(text, after):
    if after:
        text = re.split(
            r"的?账[户号上]|的?银行卡|[，,。;]|(?:于|在).{0,8}银行|共计|合计",
            text,
            maxsplit=1,
        )[0]
        text = _AMOUNT.split(text, maxsplit=1)[0]
        text = re.sub(r"^(?:了|给|至|到|案外人|被告人?)*", "", text)
    else:
        # 保留离动作最近的施事；费用、日期等数字不能成为人物的一部分。
        text = re.split(r"[元,:。;]|查明|认定|关于|因诉讼|由", text)[-1]
        text = re.sub(r"(?:分别|共同|已经|实际|代为|已|并|曾|均|主动)+$", "", text)
    text = text.strip("的了")
    if not (1 <= len(text) <= 40 and _PARTY.search(text)):
        return ""
    return text


def aligned_parties(request, raw_text):
    """每个谓词产生独立窗口；歧义由调用方按来源和角色值统一处理。"""
    text = _clean(raw_text)
    parties = set()
    claimed = False
    for clause in _CLAUSE_BREAK.split(text):
        headings = _NARRATIVE_STOP.findall(clause)
        if headings:
            claimed = headings[-1] in {
                "原告诉称",
                "被告辩称",
                "诉讼请求",
                "判决如下",
                "公诉机关指控",
            }
        if claimed or _NOT_FACT.search(clause):
            continue
        verbs = list(_PREDICATE.finditer(clause))
        for i, verb in enumerate(verbs):
            if _VERBS[verb[0]] != request.action:
                continue
            left = clause[verbs[i - 1].end() if i else 0 : verb.start()]
            right = clause[
                verb.end() : verbs[i + 1].start() if i + 1 < len(verbs) else len(clause)
            ]
            if request.account and not _ACCOUNT.search(right):
                continue
            observed = set(_AMOUNT.findall(left + "|" + right))
            if request.amounts and observed != set(request.amounts):
                continue
            if request.target_after and re.search(
                r"(?:受.+委托|代为|替|委托|要求|指示)", left
            ):
                continue
            if (
                request.sender
                and request.sender not in re.split(r"[把将向从]", left, maxsplit=1)[0]
            ):
                continue
            if not _aligned(request.before, _argument(left)) or not _aligned(
                request.after, _argument(right)
            ):
                continue
            answer = _answer_side(
                right if request.target_after else left, request.target_after
            )
            if answer and (
                not request.organization
                or re.search(r"公司|企业|中心|银行|商行|事务所", answer)
            ):
                parties.add(answer)
    return parties
