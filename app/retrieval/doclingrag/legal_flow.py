"""将资金问句中的施事、受事与同一笔流水的两端绑定。"""

import re
from dataclasses import dataclass

# 词元仅表示语法角色。未识别的内容（例如时间、否定、案名）保留，
# 因而不会在完整匹配时悄悄丢失查询条件。
_VOCAB = {
    "W": "哪一方|哪一位|哪家公司|哪一家公司|哪家单位|哪个单位|哪一方当事人|哪方|哪个人|哪位|谁",
    "V": "支付|支出|转出|转入|汇入|汇出|转账|打款|汇款|付款|打|付|转|汇|退还|退回|退|返还|划拨|划出|划",
    "I": "实际到账|到账|进账|入账|收到|收取|收下|收到了|收了|收",
    "T": "给|向|往|到|至",
    "F": "从",
    "B": "把|将",
    "Y": "由|被",
    "O": "付款人|付款方|转出方|汇款人|出款方|打款人",
    "N": "收款人|收款方|收款单位|收款账户户名|入账方|收款户名",
    "": "实际上|实际|到底|究竟|具体|最后|最终|那一笔|这一笔|那笔|这笔|一笔|款项|数额|金额|那里|那儿|账户上|账号上|账户里|账户|账上|账里|名下|的|是|了|有|,|，",
}
_LEXICON = {word: token for token, words in _VOCAB.items() for word in words.split("|")}
QUANTITY_QUESTION = (
    r"(?:的)?(?:金额|数额|总额)?(?:具体)?(?:是|为|有)?(?:多少(?:元|钱)?|几元|几块钱)"
)
_WORDS = re.compile(
    rf"(?P<quantity>{QUANTITY_QUESTION})|"
    + "|".join(map(re.escape, sorted(_LEXICON, key=len, reverse=True)))
)


def _word_token(match):
    return "#" if match.lastgroup == "quantity" else _LEXICON[match[0]]


_BANK = re.compile(
    r"^(?:根据|依照|按|看)?(?:银行)?(?:电子回单|回单|交易流水|流水)(?:记载|显示|上|中|里)?[,，:]?"
)

# 每个句式均标出付款槽和收款槽。主动、被动和话题前置使用同一方向检查。
_PAYER = "(?P<payer>[DCW])"
_RECIPIENT = "(?P<recipient>[DCW])"
_COMPILED = tuple(
    re.compile(frame)
    for frame in (
        rf"Y?O?{_PAYER}(?:VT?|T)N?{_RECIPIENT}V?",  # 谁付给乙、由甲向谁汇款
        rf"F{_PAYER}VT{_RECIPIENT}",  # 从甲的账户汇给谁
        rf"{_RECIPIENT}F{_PAYER}I",  # 乙从谁那里收到
        rf"{_RECIPIENT}IY?{_PAYER}V",  # 乙收到的是谁打的
        rf"{_PAYER}VY?{_RECIPIENT}I",  # 甲汇出的由谁收到
        rf"{_PAYER}VI{_RECIPIENT}",  # 甲汇出的款进了谁的账户
        rf"{_PAYER}VN{_RECIPIENT}",  # 甲打的款，收款人是谁
        rf"{_RECIPIENT}IO{_PAYER}",  # 乙收的款，付款人是谁
        rf"O{_PAYER}N{_RECIPIENT}",  # 付款人甲，收款人是谁
        rf"N{_RECIPIENT}O{_PAYER}",  # 收款人乙，付款人是谁
    )
)


@dataclass(frozen=True)
class FlowRequest:
    payer: str
    recipient: str
    target: str


def asks_about_flow(text):
    tokens = {_word_token(m) for m in _WORDS.finditer(text)}
    if "W" in tokens:
        return bool(tokens & {"V", "I", "T", "F", "Y", "O", "N"})
    # 询问收费标准或台账应付金额时，没有指明交易方向。
    return "#" in tokens and bool(tokens & {"T", "F", "Y", "O", "N"})


def flow_request(question, payer, recipient, kind, purpose):
    if not payer or not recipient or payer == recipient:
        return None
    bindings = {payer: "D", recipient: "C", kind: "K"}
    names = "|".join(map(re.escape, sorted(bindings, key=len, reverse=True)))
    bound = re.sub(names, lambda m: bindings[m[0]], question)
    bound = _BANK.sub("", bound)
    if re.search(r"退|返还", bound) and not re.search(r"退|返还", purpose):
        return None
    tokens = _WORDS.sub(_word_token, bound)
    if tokens.count("K") != 1 or tokens.count("#") + tokens.count("W") != 1:
        return None
    tokens = tokens.replace("BK", "K").replace("K", "")
    amount = "#" in tokens
    tokens = tokens.replace("#", "")
    for frame in _COMPILED:
        if match := frame.fullmatch(tokens):
            p, r = match["payer"], match["recipient"]
            if p not in ("W", "D") or r not in ("W", "C"):
                continue
            target = "amount"
            if not amount:
                target = "payer" if p == "W" else "recipient"
                answer = payer if p == "W" else recipient
                organization = re.search(
                    r"公司|中心$|商行$|厂$|社$|站$|所$|院$|局$|商店$|事务所$|合作联社$",
                    answer,
                )
                if (
                    ("家公司" in bound and "公司" not in answer)
                    or ("单位" in bound and not organization)
                    or (re.search(r"哪一?位|哪个人", bound) and organization)
                ):
                    return None
            return FlowRequest(p, r, target)
    return None
