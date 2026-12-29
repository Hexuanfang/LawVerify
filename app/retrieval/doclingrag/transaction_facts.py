"""从裁判事实的相邻分句绑定交易参与方、款项和已发生的动作。"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from itertools import pairwise

from .payment_alignment import _clean

_WHO = r"(?:谁|何人|哪一方)"
_NAME = r"[\u3400-\u9fff](?:[x\d]{0,3}某(?:某|[甲乙丙丁戊己])?|x+\d*|\d+)(?!\d)"
_ROLE = r"(?:原告|被告人?|被害人|案外人|第三人)"
_ORG = r"[\w·（）()]{1,32}?(?:保险公司|公司|银行|中心|合作社|商行)"
_PERSON = rf"(?:{_ROLE}(?:{_NAME}|{_ORG})?|{_NAME}|{_ORG})"
_KIN = r"(?:近亲属|亲属|家属|家人|前女友|前男友|父亲|母亲|丈夫|妻子)"
_ACCOUNT = r"(?:银行)?(?:账户|账号|银行卡|账上)"
_AMOUNT = r"(?:人民币)?(\d+(?:\.\d+)?)(万|千|百)?元"
_MOVE = r"(?:转入|转至|转到|汇入|汇至|打至|打到|划入|存入)"
_ADVERSE = re.compile(
    r"未|没有|拒绝|否认|不曾|并非|尚待|尚欠|拟|计划|打算|将要|准备|应当|应该|应由|应向|须|需要|约定|要求|请求|主张|声称|诉称|辩称|以为|假如|如果|否则|能否|是否|指令|指示"
)
# 仅消去已执行结构中的状语，动作和宾语仍须独立匹配。
_DIRECTION = re.compile(rf"(?:按|依照|按照){_PERSON}(?:的)?(?:要求|指示)(?=将|把)")
_AT_REQUEST = re.compile(r"应[^,;。]{1,48}的请求(?=赔偿了|支付了|给付了)")
_CLAUSES = re.compile(r"[,;。！？:\n]|另查明|事后")
_DOC_DENIAL = re.compile(r"原告诉称|被告辩称|公诉机关指控|诉讼请求|判决如下|请求判令")
_FINDINGS = re.compile(r"经审理查明|另查明|本院(?:查明|认定)|确认以下(?:基本)?事实")
_FEE = r"[\w]{1,12}?费"
_GOODS = {
    "电动车": r"电动(?:自行车|摩托车|轿车|车)",
    "电脑": r"(?:笔记本)?电脑",
    "现金": r"现金",
}
_MONEY_WORDS = {"钱", "钱款", "款项", "资金", "现金"}
_NUMBERED_NAME = rf"(?:{_NAME}|[\u3400-\u9fff]某\d+)"
_PEOPLE = rf"{_NUMBERED_NAME}(?:(?:、|和|及){_NUMBERED_NAME})*"
_ACTOR = rf"(?:{_ROLE})?{_NUMBERED_NAME}"
_CASH = r"(?:\d+(?:\.\d+)?)(?:万(?:元|某)?|[千百]?元)"
_CREDIT_MOVE = rf"(?:打入|{_MOVE})"
_LOAN_ACCOUNT = r"(?:银行)?(?:账户|账号|银行卡)"
_TEXT_POSITION = re.compile(r"(?:^| · )#/texts/(\d+)$")
_LOAN_QUESTION = re.compile(rf"({_PERSON})向{_WHO}(?:违法)?发放({_CASH})(?:的)?贷款")
_DATE = r"\d{4}年\d{1,2}月\d{1,2}日"
_END_DATE = r"(?:\d{4}年)?(?:\d{1,2}月)?\d{1,2}日"


@dataclass(frozen=True)
class Request:
    kind: str
    owner: str = ""
    item: str = ""
    amount: str = ""
    agent: str = ""


@lru_cache(maxsize=256)
def parse(question):
    q = _clean(question).strip("。?")
    if _ADVERSE.search(q):
        return None
    m = re.fullmatch(
        rf"(?:{_WHO}(?:实际)?支付了?(?P<a>.+?)|(?:实际)?支付(?P<b>.+?)的是{_WHO})", q
    )
    if m:
        term = m["a"] or m["b"]
        fee = re.fullmatch(rf"(?:(.+?)的)?({_FEE})用?", term)
        if fee:
            return Request("expense", fee[1] or "", fee[2])
    m = re.fullmatch(
        rf"({_PERSON})(?:把|将)(.+?){_MOVE}了?{_WHO}的?{_ACCOUNT}(?:上|内|中)?", q
    )
    if m:
        return Request("account", m[1], m[2])
    m = re.fullmatch(
        rf"(.+?)(?:中|中的)(\d+(?:\.\d+)?[万千百]?元){_MOVE}了?{_WHO}的?{_ACCOUNT}(?:内|上)?",
        q,
    )
    if m:
        return Request("part", item=m[1], amount=m[2])
    m = re.fullmatch(
        rf"({_PERSON})(?:转给|借给)({_PERSON})的(借款|贷款){_MOVE}了?{_WHO}的?{_ACCOUNT}上?",
        q,
    )
    if m:
        return Request("loan", m[1], m[3], agent=m[2])
    m = re.fullmatch(
        rf"(保险(?:赔偿款|理赔款)){_MOVE}了?{_WHO}的?{_ACCOUNT}(?:内|上)?", q
    )
    if m:
        return Request("insurance", item=m[1])
    m = re.fullmatch(rf"{_WHO}(?:替|代)({_ROLE})(?:退还|退回)(部分)?(?:赃款|赃物)", q)
    if m and q.endswith("赃款"):
        return Request("restitution", m[1], m[2] or "")
    m = re.fullmatch(
        rf"{_WHO}(?:替|代)({_ROLE})向(?:被害人|受害人)?({_NAME})赔偿(\d+(?:\.\d+)?[万千百]?元)",
        q,
    )
    if m:
        return Request("proxy", m[1], m[2], m[3])
    m = re.fullmatch(rf"{_WHO}赔偿(?:了)?(?:被害人|受害人)?({_NAME})的经济损失", q)
    if m:
        return Request("victim", item=m[1])
    m = re.fullmatch(rf"追回的(.+?)由([\w]{{2,16}})(?:退回|退还|发还)给了?{_WHO}", q)
    if m:
        return Request("assets", m[2], m[1])
    if re.fullmatch(rf"{_WHO}(?:取走|提取|支取)了?(?:存款|银行存款)", q):
        return Request("withdraw")
    return _related_request(q)


def _related_request(q):
    if m := re.fullmatch(rf"{_WHO}垫付了?(.{{1,24}}?)(?:所花的|产生的|的)费用", q):
        return Request("advance", item=m[1])
    if m := re.fullmatch(rf"(.{{2,16}}?)的出资人(?:是|为)?{_WHO}", q):
        return Request("funding", item=m[1])
    if re.fullmatch(rf"(?:借款|贷款)(?:是|系)?(?:发放[在到至]|打入|转入)了?{_WHO}的?{_LOAN_ACCOUNT}(?:上|内|中)?", q):
        return Request("loan_credit")
    if re.fullmatch(rf"{_WHO}对(?:被害人|受害人)的?(?:经济)?损失(?:进行)?了?赔偿", q):
        return Request("damages")
    if m := re.fullmatch(rf"(.+?)(?:中的?)({_CASH})(?:分给|发给)了?{_WHO}", q):
        if re.search(_CASH + r"$", m[1]):
            return Request("distribution", item=m[1].replace("的名义将", "的名将"), amount=m[2])
    if m := re.fullmatch(rf"({_NAME})(?:去世|亡故|逝世)(?:之后|后)由{_WHO}(?:收取|领取)([\u3400-\u9fff]{{2,12}})", q):
        return Request("following_death", owner=m[1], item=m[2])
    if m := re.fullmatch(
        rf"{_WHO}出资({_CASH})为({_NAME})注册了?((?:由其任法定代表人的)?)([^。?]*)", q
    ):
        return Request("registration", owner=m[2], item=m[4], amount=m[1], agent=m[3])
    if m := re.fullmatch(
        rf"({_CASH})([\u3400-\u9fff]{{2,12}}资金)(?:被|已)?{_CREDIT_MOVE}了?{_WHO}的?{_ACCOUNT}(?:内|上|中)?", q
    ):
        return Request("fund_credit", item=m[2], amount=m[1])
    return None


def _asserted(text):
    return not _ADVERSE.search(_AT_REQUEST.sub("", _DIRECTION.sub("", text)))


def _cost(r, prev, line):
    fee = re.escape(r.item)
    # 话题前置“关于某费……，系某人实际支出”。
    if re.fullmatch(rf"(?:关于)?{re.escape(r.owner)}的?{fee}(?:用)?{_AMOUNT}", prev):
        m = re.match(rf"(?:因属|系|由)({_PERSON})(?:实际|已经)?(?:支出|支付)", line)
        if m:
            return m[1]
    if not re.match(
        rf"(?:并|共|另|又|合计)(?:已)?支付(?:了)?{fee}(?:用)?{_AMOUNT}", line
    ):
        return None
    # 并列支出的主语只从紧邻的主动分句继承，不能越过角色切换。
    parent = re.match(
        rf"(?:所以|因此)?({_PERSON})(?=就|前往|应|于|已|支付|赔偿|购买|维修)", prev
    )
    if parent and (not r.owner or r.owner in prev):
        return parent[1]
    return None


def _recipient(line):
    m = re.search(rf"{_MOVE}了?(?:案外人|被告人?)?([\w·]{{1,35}}?)的?{_ACCOUNT}", line)
    if m and not re.search(r"和|或|以及|各自|不明|未知|指定|要求|委托", m[1]):
        # 账户前的供应链描述以最后一个明确姓名为实际持有人。
        names = list(re.finditer(_NAME, m[1]))
        return names[-1][0] if names and names[-1].end() == len(m[1]) else m[1]
    return None


def _amounts(text):
    scales = {"万": 10000, "千": 1000, "百": 100, "": 1}
    return [Decimal(n) * scales[scale] for n, scale in re.findall(_AMOUNT, text)]


def _cash(value):
    value = value.replace("万某", "万元")
    return _amounts(value + "元" if value.endswith("万") else value)[0]


def _day(value, start=None):
    fields = [int(number) for number in re.findall(r"\d+", value)]
    if start and len(fields) < 3:
        fields = [start.year, start.month, start.day][: 3 - len(fields)] + fields
    return date(*fields)


def independent_loans(question, verified):
    """区分有独立起止日期的放款与同一笔贷款的主体冲突。"""
    q = _LOAN_QUESTION.fullmatch(question)
    if not q or len({item.source for item in verified}) != 1:
        return False
    event = re.compile(
        rf"(?:^|[。;])(?:\d+[、.])?{re.escape(q[1])}(?:于|在)"
        rf"(?P<start>{_DATE})(?:(?:至|到)(?P<end>{_END_DATE}))?(?:期间|间)?[,]?"
        rf"向(?P<person>{_NUMBERED_NAME})(?:违法)?发放(?:了)?"
        rf"(?:(?P<first>{_CASH})(?:的)?贷款|贷款(?:共计|合计)?(?:人民币)?(?P<last>{_CASH}))"
        r"(?=[,。;]|$)"
    )
    intervals = set()
    for item, parties in verified.items():
        matches = list(event.finditer(_clean(item.text)))
        if {m["person"] for m in matches} != parties:
            return False
        for m in matches:
            if _cash(m["first"] or m["last"]) != _cash(q[2]):
                return False
            try:
                start = _day(m["start"])
                end = _day(m["end"], start) if m["end"] else start
            except ValueError:
                return False
            if end < start:
                return False
            intervals.add((start, end, m["person"]))
    return all(a[1] < b[0] for a, b in pairwise(sorted(intervals)))


def _account(r, prev, line):
    recipient = _recipient(line)
    if not recipient:
        return None
    prefix = re.split(_MOVE, line, maxsplit=1)[0]
    if re.search(r"委托|指派|代为", prefix):
        return None
    if r.kind == "part" and re.search(
        re.escape(r.item) + r"中(?:的)?" + re.escape(r.amount) + r"(?:已|全部)?$",
        prefix,
    ):
        return recipient
    if r.kind == "insurance" and re.search(
        r"(?:保险公司|保险股份有限公司)(?:[\w]{1,12}分公司)?将[^,;。]{0,42}(?:赔偿款|理赔款).{0,56}$",
        prefix,
    ):
        return recipient
    if r.kind != "account":
        return None
    subject = re.escape(r.owner)
    action = re.match(rf"^{subject}(?:{_DIRECTION.pattern})?(?:把|将)(.+)", prefix)
    if not action:
        return None
    obj = action[1]
    if r.item in _MONEY_WORDS and re.fullmatch(
        rf"(?:现金|款项|钱款|人民币)?{_AMOUNT}", obj
    ):
        return recipient
    goods = re.fullmatch(r"(.+?)的(货款|价款)", r.item)
    if (
        goods
        and re.fullmatch(re.escape(goods[2]) + _AMOUNT, obj)
        and re.search(
            r"(?:供应|交付|交货|出售|购买)了?[^,;。]{0,18}"
            + re.escape(goods[1])
            + r"$",
            prev,
        )
    ):
        return recipient
    return None


def _loan(r, prev, line, earlier, later):
    # 委托转账须有付款链和借款人对全额收款的确认。
    payer, borrower = map(re.escape, (r.owner, r.agent))
    paid = re.fullmatch(rf"{payer}[^,;。]{{0,12}}向{borrower}支付现金{_AMOUNT}", prev)
    transfer = re.match(
        rf"并委托{_PERSON}向{borrower}指定的(?:案外人)?({_PERSON})的?{_ACCOUNT}转账{_AMOUNT}",
        line,
    )
    principal = re.search(
        rf"{borrower}[^,;。]{{0,16}}向{payer}借款({_AMOUNT})$", earlier
    )
    if not (paid and transfer and principal) or not _asserted(
        earlier.replace("需要资金", "资金需求")
    ):
        return None
    total = _amounts(principal[1])[0]
    if sum(_amounts(prev) + _amounts(transfer[0])) != total:
        return None
    if re.search(
        r"未(?:能)?(?:汇|转|收)|取消委托|撤回|另行(?:付|汇|转)|转账失败", later
    ):
        return None
    receipt = re.search(
        rf"{borrower}[^,;。]{{0,12}}向{payer}补?出具借条.{{0,50}}今借到.{{0,45}}?[¥￥](\d+(?:\.\d+)?)",
        later,
    )
    if receipt and Decimal(receipt[1]) == total:
        return transfer[1]
    return None


def _returned_assets(r, line):
    assets = re.split(r"、|以及|及|和", r.item)
    if not assets or not all(assets):
        return None
    m = re.search(
        rf"追回的(.+?)已由([\w]{{2,25}}?{re.escape(r.owner)}|{re.escape(r.owner)})(?:于[\d年月日]+)?(?:退给|退还给|发还给)({_PERSON})(?=$|[（(。])",
        line,
    )
    if m and all(
        re.search(_GOODS.get(asset, re.escape(asset)), m[1]) for asset in assets
    ):
        return m[3]
    return None


def _declared_victim(db, source, victim):
    names = set()
    for (text,) in db.execute("SELECT body FROM evidence WHERE source=?", (source,)):
        if re.search(rf"(?:被害人|受害人){_NAME}(?:、|和|等人|等多)", _clean(text)):
            return False
        for name in re.findall(rf"(?:被害人|受害人)({_NAME})", _clean(text)):
            names.add(name)
    return names == {victim}


def _proxy_party(db, r, item, line, later):
    kin = re.search(
        rf"(?P<party>(?P<principal>{re.escape(r.owner)}人?{_NAME})(?:的)?{_KIN}(?:{_NAME})?)代(?:其|为)",
        line,
    )
    if not kin:
        return None
    tail = line[kin.end() :]
    if r.kind == "proxy":
        if re.match(
            rf"向(?:被害人|受害人)?{re.escape(r.item)}赔偿(?:了)?(?:人民币)?{re.escape(r.amount)}",
            tail,
        ):
            return kin["party"]
        return None
    amount = re.fullmatch(rf"退赃({_AMOUNT})", tail)
    receipt = re.match(
        r"由[^,。;]{2,24}发还给了?(?:被害人|受害人)([\w]{2,40})(?=[。,;]|$)", later
    )
    if not (amount and receipt):
        return None
    if not r.item:
        return kin["party"]
    # “部分”须由同案同一被告、同一受害单位的涉案本金与退还额印证。
    for (body,) in db.execute(
        "SELECT body FROM evidence WHERE source=?", (item.source,)
    ):
        narrative = _clean(body)
        amount_due = re.search(
            rf"{re.escape(receipt[1])}签订了?[^,;。]{{1,22}}合同,?向该公司借款({_AMOUNT})",
            narrative,
        )
        if (
            amount_due
            and kin["principal"] in narrative
            and "诈骗" in narrative
            and _amounts(amount_due[1])[0] > _amounts(amount[1])[0]
        ):
            return kin["party"]
    return None


def _withdraw(earlier, previous, line, before, following):
    withdrawal = re.match(rf"并将({_AMOUNT})(?:现金|存款)取走", line)
    if not withdrawal or not re.search("张卡|银行卡", previous):
        return None
    amount = _amounts(withdrawal[1])[0]
    deposits = re.findall(rf"存款(?:总额|余额|金额)?({_AMOUNT})", before)
    if not any(_amounts(m[0])[0] == amount for m in deposits):
        return None
    subject = re.fullmatch(rf"({_PERSON})(?:回家|到场|到达银行)", earlier)
    if subject:
        who = re.escape(subject[1])
        if re.search(who + r"在取款的时候", following) and re.search(
            who + r"(?:已)?返还" + _AMOUNT, following
        ):
            return subject[1]
    return None


def _prior_paragraph(db, item):
    pos = _TEXT_POSITION.search(item.position)
    if not pos or int(pos[1]) == 0:
        return ""
    row = db.execute(
        """
        SELECT previous.body, previous.position
        FROM evidence current
        JOIN evidence previous ON previous.id = current.id - 1 AND previous.source = current.source
        JOIN evidence_record record ON record.evidence_id = current.id
        JOIN evidence_record prior ON prior.evidence_id = previous.id AND prior.record_key = record.record_key
        WHERE current.source = ? AND current.position = ? AND current.body = ?
        """,
        (item.source, item.position, item.text),
    ).fetchone()
    previous = _TEXT_POSITION.search(row[1]) if row else None
    return _clean(row[0]) if previous and int(previous[1]) + 1 == int(pos[1]) else ""


def _credit(db, r, item, line, prior, *, paragraph_start):
    m = re.search(
        rf"{_CREDIT_MOVE}(?:了)?(?P<holder>[\w·]{{1,32}}?)(?P<personal>个人)?{_LOAN_ACCOUNT}", line
    )
    if not m:
        return None
    names = re.findall(_NUMBERED_NAME, m["holder"])
    if len(names) != 1 or re.search(r"各自|或|指定|委托|不明", m["holder"]):
        return None
    prefix = line[:m.start()]
    if r.kind == "loan_credit":
        if re.search(rf"(?:{_CASH})?(?:贷款|借款)(?:已|已实际)?$", prefix):
            return names[0]
        return None
    transfer = re.search(rf"(?:将|把)({_CASH})(?:{re.escape(r.item)})?(?:已)?$", prefix)
    if not transfer or _cash(transfer[1]) != _cash(r.amount):
        return None
    if r.item in transfer[0]:
        return names[0]
    if not m["personal"]:
        return None
    # 省略款项名称时，前句须明确决定将同额同用途资金转入个人账户。
    anticipated = re.compile(
        rf"(?:决定|安排)将({_CASH}){re.escape(r.item)}{_CREDIT_MOVE}(?:私人|个人){_LOAN_ACCOUNT}"
    )
    clause = prior
    planned = anticipated.search(clause)
    if not planned and paragraph_start:
        clause = _prior_paragraph(db, item).rstrip("。").rsplit(",", 1)[-1]
        planned = anticipated.search(clause)
    if planned and _asserted(clause) and _cash(planned[1]) == _cash(r.amount):
        return names[0]
    return None


def _registration(r, text, begin, line, phrases):
    m = re.fullmatch(
        rf"(?:由)?(?P<person>{_ACTOR})出资(?P<amount>{_CASH})为(?P<owner>{_NAME}|其)"
        rf"注册了?(?P<company>.+)",
        line,
    )
    if not m or _cash(m["amount"]) != _cash(r.amount):
        return None
    tail = m["company"]
    if not tail.startswith(r.agent):
        return None
    company = re.fullmatch(r'[“"]?([^“"”()]{2,40})[”"]?(?:\([^)]{1,24}\))?', tail.removeprefix(r.agent))
    expected = set(phrases)
    if r.item:
        expected.add(r.item)
    if not company or expected != {company[1]}:
        return None
    if m["owner"] == r.owner:
        return m["person"]
    if m["owner"] == "其":
        start = max(text.rfind(mark, 0, begin) for mark in "。;！？") + 1
        context = text[start:begin]
        subject = re.match(rf"(?:{_ROLE}){re.escape(r.owner)}(?=在|曾|因|通过|委托)", context)
        if subject and re.fullmatch(
            rf"[^,]{{0,100}}(?:,(?:通过{_ACTOR}[^,]{{0,32}}|在[^,]{{1,45}}后))*,?",
            context[subject.end():],
        ):
            return m["person"]
    return None


def _related_party(r, prior, line, following):
    label = re.escape(r.item)
    if r.kind == "advance":
        m = re.search(rf"(?:^|\()({_PEOPLE})(?:因|为){label}垫付(?:的部分|了?(?:相关)?费用)", line)
    elif r.kind == "funding":
        m = re.fullmatch(rf"({_ACTOR})(?:实际|已)?出资", line)
        # 租赁、购置与开设须在同一句，且没有另一笔出资或拟议开设。
        link = re.match(
            rf"(?:以[^,。;]{{1,32}}名义)?(?:租下|租赁|购买|购置)[^。;！？]{{1,220}}?"
            rf"(?:开设|开办|设立){label}(?=[,。;]|$)",
            following,
        )
        if not link or re.search(r"出资|另由|转租", link[0]) or not _asserted(link[0]):
            return None
    elif r.kind == "damages":
        agreement = re.fullmatch(rf"({_ACTOR})与(?:受害人|被害人)达成(?:了)?赔偿协议", prior)
        if not agreement or not _asserted(prior):
            return None
        m = re.match(rf"({re.escape(agreement[1])})赔偿了?{_PEOPLE}的?(?:经济)?损失", line)
    elif r.kind == "distribution":
        context = line.replace("的名义将", "的名将")
        m = re.fullmatch(
            rf"{label}中的?({_CASH})(?:已|集体|违规|私)*分给(?:了)?({_PEOPLE}|{_PERSON}|单位职工|本单位职工)",
            context,
        )
        return m[2] if m and _cash(m[1]) == _cash(r.amount) else None
    elif r.kind == "following_death":
        if not _asserted(prior) or not re.search(
            rf"{re.escape(r.owner)}(?:去世|亡故|逝世)(?:之后|后)的?{label}$", prior
        ):
            return None
        m = re.match(
            rf"由({_PEOPLE})(?:共同|一同|一并)?(?:收取|领取)(?:{label})?(?=$|审理期间|[（(])",
            line,
        )
    else:
        return None
    return m[1] if m else None


def resolve(db, r, item, *, phrases=()):
    text = _clean(item.text)
    roles = set()
    prior = earlier = ""
    claimed = False
    paragraph_start = True
    start = 0
    for split in _CLAUSES.finditer(text + "。"):
        begin = start
        line = text[begin : split.start()]
        start = split.end()
        following = text[start:]
        if _FINDINGS.search(line):
            claimed = False
        if _DOC_DENIAL.search(line):
            claimed = True
        # 金额后紧接另一主体的合同叙事，缺失的句号不改变上一笔费用的事实状态。
        if r.kind == "expense":
            cut = re.match(
                rf"((?:并|共|另|又|合计)(?:已)?支付(?:了)?{re.escape(r.item)}(?:用)?{_AMOUNT})(?={_PERSON}与)",
                line,
            )
            if cut:
                line = cut[1]
        party = None
        contradicted = re.match(
            r"(?:但|然而)?(?:实际|最终|事实上)?(?:并)?(?:未|没有)(?:能|实际)?(?:转|汇|划|付|支出|交付|赔偿|退|取款|执行)|(?:该笔)?转账(?:失败|已撤回)",
            following,
        )
        if not claimed and _asserted(line) and line and not contradicted:
            if r.kind == "expense" and _asserted(prior):
                party = _cost(r, prior, line)
            elif r.kind in {"account", "part", "insurance"}:
                party = _account(r, prior if _asserted(prior) else "", line)
            elif r.kind == "loan" and _asserted(prior):
                party = _loan(r, prior, line, earlier, following)
            elif r.kind == "assets":
                party = _returned_assets(r, line)
            elif r.kind in {"restitution", "proxy"}:
                party = _proxy_party(db, r, item, line, following)
            elif r.kind == "victim":
                m = re.match(rf"(其{_KIN})(?:积极)?赔偿(?:了)?被害方的经济损失", line)
                if (
                    m
                    and re.match("取得了被害人的谅解", following)
                    and _declared_victim(db, item.source, r.item)
                ):
                    party = m[1]
            elif r.kind == "withdraw":
                party = _withdraw(earlier, prior, line, text[:begin], following)
            elif r.kind in {"loan_credit", "fund_credit"}:
                party = _credit(db, r, item, line, prior, paragraph_start=paragraph_start)
            elif r.kind == "registration":
                party = _registration(r, text, begin, line, phrases)
            else:
                party = _related_party(r, prior, line, following)
        if party:
            roles.add(party)
        if split[0] in {"。", ";", "！", "？", "另查明", "事后"}:
            earlier = prior = ""
            paragraph_start = False
            if split[0] == "另查明":
                claimed = False
        else:
            earlier, prior = prior, line
    return roles
