"""D4 主张归并、关系及检索前来源计划。所有结果仍为首轮候选。"""

import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

from ....runtime.skill_runtime import invoke_skill
from document_review.decomposition import fingerprint, utf16_size
from .decomposition_claims import (AMOUNT, CASE, DATE, RATE, TERM, CONDITION, RULE_VERSION,
                                   ADJUDICATOR_ROLE, PERIODIC_INTEREST_TOTAL, PERIODIC_PAYMENT,
                                   attribution_only, reported_actor)
from document_review.statement_patterns import IDENTIFIER, LAW


ACCOUNT = re.compile(r"(?:账户|账号|卡号)\s*(?:为|[:：])?\s*[A-Za-z\d-]+")
EVIDENCE_REF = re.compile(r"证据\s*(?:第|编号|序号)?\s*[A-Za-z\d一二三四五六七八九十]+")
CHANNEL = re.compile(r"银行转账|微信|支付宝|现金|支票|汇款|转账")
PERIOD = re.compile(r"于当日|于同日|当日|同日|此后|其后|从.{1,30}?至.{1,30}?(?:期间|为止)|截至.{1,20}?(?:日|月|年)|自.{1,20}?(?:日起|以来)")
FACT_CONTEXT_REASON = "同一原句明确时间或收讫对象指代"
RHETORIC = {"显然恶意", "显然不诚信", "不言而喻", "令人遗憾"}
FIELD_PATTERNS = (("amount", AMOUNT), ("date", DATE), ("rate", RATE), ("term", TERM),
                  ("identifier", IDENTIFIER), ("account", ACCOUNT), ("channel", CHANNEL),
                  ("period", PERIOD), ("statute", LAW), ("case_number", CASE), ("evidence_reference", EVIDENCE_REF))

# 九号规格 5.3 的初始产品检查项，规则版本随首轮抽取冻结。
# 元素为空时仅根据原文显式结构线索判断；所有缺项仍待专业适用性确认。
SUBJECT_FIELD = ("subject", "主体信息", ("E-SUBJ",), r"(?:原告|被告|申请人|答辩人|上诉人|代理人|发函方|收函方)\s*[:：]", "主体区")
REQUEST_FIELD = ("claim", "独立诉请", ("E-CLAIM",), r"判令|请求|诉请|要求", "请求区")
FACT_FIELD = ("facts", "事实及理由", ("E-FACT", "E-LAW"), r"事实与理由\s*[:：]?.+", "事实与理由区")
RESPONSE_FIELD = ("response", "回应及答辩立场", ("E-CROSS", "E-CLAIM"), r"回应|答辩意见|认可|否认|驳回", "答辩区")
ERROR_FIELD = ("prior-error", "原审指错或事由", ("E-ERR", "E-LAW"), r"上诉理由|再审事由|原审.{0,30}(?:错误|遗漏)", "理由区")
PRIOR_FIELD = ("prior-decision", "所针对的裁判", (), r"原审|原判|一审裁判|案号|判决书|裁定书", "裁判指向区")
FIELD_RULES = {
    "qs": (SUBJECT_FIELD, REQUEST_FIELD, FACT_FIELD, ("recipient", "受理对象或文书指向", (), r"此致|人民法院|仲裁委|仲裁机构", "受理对象区")),
    "db": (SUBJECT_FIELD, RESPONSE_FIELD, FACT_FIELD, ("response-target", "所回应事项", ("E-CROSS",), r"原告|上诉人|对方|仲裁请求|被答辩人", "答辩区")),
    "zj": (("evidence-identity", "证据名称及身份", ("E-EVID",), r"证据名称|证据编号|证据\s*[A-Za-z\d]", "证据条目"),
           ("proof-purpose", "待证对象", ("E-PURP",), r"证明目的|待证事实|证明事项", "证明目的区")),
    "zz": (("cross-target", "被质证证据身份", ("E-EVID",), r"证据\s*(?:第|编号)?\s*[A-Za-z\d一二三四五六七八九十]+", "质证对象区"),
           ("cross-opinion", "具体质证意见", ("E-CROSS",), r"认可|否认|异议|真实性|关联性|合法性", "质证意见区")),
    "dlc": (SUBJECT_FIELD, ("case-reference", "所代理案件", (), r"案号|本案|诉讼|仲裁", "案件指向区"),
            ("issue", "争点或具体论证", ("E-FOCUS", "E-FACT", "E-LAW"), r"争点|争议焦点|认为", "论证区"),
            ("conclusion", "独立结论", ("E-CLAIM", "E-LAW"), r"综上|结论|请求", "结论区")),
    "ss": (SUBJECT_FIELD, REQUEST_FIELD, PRIOR_FIELD, ERROR_FIELD),
    "zs": (SUBJECT_FIELD, REQUEST_FIELD, PRIOR_FIELD, ERROR_FIELD),
    "lsh": (("letter-sender", "发函对象身份", ("E-SUBJ",), r"律师事务所|发函方|委托人", "发函区"),
            ("letter-recipient", "收函对象身份", (), r"致\s*[:：]?\s*\S|收函方|收件人", "收函区"), REQUEST_FIELD, FACT_FIELD),
    "flyj": (("legal-question", "法律问题", ("E-FOCUS",), r"法律问题|争议焦点|法律咨询|争点", "问题区"),
             ("legal-facts", "事实或假设基础", ("E-FACT",), r"事实|假设|资料", "事实基础区"),
             ("legal-analysis", "法律分析及结论", ("E-LAW",), r"法律分析|法律依据|结论|法律意见", "分析区")),
    "proc": (SUBJECT_FIELD, REQUEST_FIELD, FACT_FIELD, ("procedure-target", "程序申请对象", ("E-PROC",), r"管辖|保全|回避|执行|申请对象", "申请区")),
}


def stable_id(prefix, value):
    return prefix + "-" + fingerprint(value)[:24]


def anchor_key(row):
    return row["origin"], row.get("attachment_id", ""), row["block_id"], row["start"], row["end"]


def occurrence_key(row):
    """比较同一原文断言时忽略句首、句末的分隔标点，完整锚点继续用于定位。"""
    quote = row["quote"]
    edge = " \t\r\n。；;，,、．."
    left = len(quote) - len(quote.lstrip(edge))
    right = len(quote.rstrip(edge))
    if left >= right:
        return anchor_key(row)
    return (*anchor_key(row)[:3], row["start"] + utf16_size(quote[:left]),
            row["start"] + utf16_size(quote[:right]))


def amount_currency(raw):
    if re.search(r"港币|港元|(?i:HKD|HK\$)", raw):
        return "HKD"
    if re.search(r"人民币|[￥¥]", raw):
        return "CNY"
    return None


def amount_value(raw):
    cleaned = raw.replace("人民币", "").replace("￥", "").replace("¥", "").replace("，", "").replace(",", "").strip()
    if amount_currency(raw) == "HKD":
        cleaned = re.sub(r"^(?:港币|港元|(?i:HKD|HK\$))\s*", "", cleaned).strip()
        cleaned = re.sub(r"(?:港币|港元)$", "元", cleaned)
        if not cleaned.endswith(("元", "元整")):
            cleaned += "元"
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([百千万亿]*)元(?:整)?", cleaned)
    if match is None:
        # 中文金额使用检索已有的明确数值转换，保留逐字原文。未识别金额不猜测。
        if re.fullmatch(r"[零〇一二三四五六七八九十百千万亿两壹贰叁肆伍陆柒捌玖拾佰仟]+元(?:整)?", cleaned):
            from retrieval.doclingrag.rag_support import numeric
            try:
                return format(numeric(cleaned.removesuffix("整").removesuffix("元")), "f")
            except (InvalidOperation, ValueError, KeyError):
                return None
        return None
    units = {"": 1, "百": 100, "千": 1000, "万": 10000, "十万": 100000, "百万": 1000000,
             "千万": 10000000, "亿": 100000000}
    try:
        multiplier = units.get(match[2])
        return format(Decimal(match[1]) * multiplier, "f") if multiplier is not None else None
    except InvalidOperation:
        return None


def numeric_amounts(raw_values):
    """仅用于数值比较，保留原始字段值和原文锚点不变。"""
    result = set()
    for value in raw_values:
        if value is None:
            continue
        try:
            number = Decimal(value)
        except (InvalidOperation, TypeError, ValueError):
            continue
        if number.is_finite():
            result.add(number)
    return result


def monetary_values(values_with_currency):
    """货币金额保留明确币种，未注明币种仍以原有未知币种建模。"""
    return {(currency, number) for value, currency in values_with_currency for number in numeric_amounts([value])}


def monetary_fields(row):
    return monetary_values((f.get("value"), f.get("currency") or amount_currency(f.get("raw", "")))
                           for f in row.get("fields", []) if f.get("name") == "amount")


def compatible_currency(left, right):
    return left[0] is None or right[0] is None or left[0] == right[0]


def compatible_amount(left, right):
    return left[1] == right[1] and compatible_currency(left, right)


def different_comparable_amounts(left, right):
    for expected, observed in ((left, right), (right, left)):
        for amount in expected:
            comparable = [other for other in observed if compatible_currency(amount, other)]
            if comparable and not any(compatible_amount(amount, other) for other in comparable):
                return True
    return False


def date_value(raw):
    parts = re.findall(r"\d+", raw)
    try:
        if len(parts) == 3:
            return date(*(int(value) for value in parts)).isoformat()
        if len(parts) == 2:
            month, day = (int(value) for value in parts)
            date(2000, month, day)  # 仅核对月日合法性，不为原文补写年份。
            return f"--{month:02d}-{day:02d}"
    except ValueError:
        pass
    return None


def projected_fields(source):
    """仅补足原规则未完整识别的数字字段，保留原件的逐字引文。"""
    text = source["quote"]
    if not re.search(r"[０-９，．]|\d[ ]+\d", text):
        return
    for part in invoke_skill("F1", "project", text)["fields"]:
        value = part["value"]
        if value == part["quote"]:
            continue
        if part["kind"] == "date" and DATE.fullmatch(value):
            name, normalized = "date", date_value(value)
        elif part["kind"] == "quantity" and AMOUNT.fullmatch(value):
            name, normalized = "amount", amount_value(value)
        else:
            continue
        if normalized is None:
            continue
        left, right = part["utf16"]
        anchor = {**source, "quote": part["quote"], "start": source["start"] + left,
                  "end": source["start"] + right}
        field = {"name": name, "raw": part["quote"], "value": normalized, "state": "CANDIDATE", "anchor": anchor}
        if name == "amount":
            field["currency"] = amount_currency(value)
        else:
            field["precision"] = "DAY" if re.search(r"\d{4}", value) else "MONTH_DAY"
        yield field


def fields_for(row):
    fields = []
    for source in row["anchors"]:
        projected = list(projected_fields(source))
        fields.extend(projected)
        for name, pattern in FIELD_PATTERNS:
            for match in pattern.finditer(source["quote"]):
                raw = match.group()
                if name in {"amount", "date"} and re.search(r"[\t\r\n]", raw):
                    continue
                start = source["start"] + utf16_size(source["quote"][:match.start()])
                if any(field["name"] == name and field["anchor"]["start"] <= start
                       and start + utf16_size(raw) <= field["anchor"]["end"] for field in projected):
                    continue
                value = amount_value(raw) if name == "amount" else date_value(raw) if name == "date" else raw
                field = {"name": name, "raw": raw, "value": value, "state": "CANDIDATE",
                         "anchor": {**source, "quote": raw, "start": start, "end": start + utf16_size(raw)}}
                if name == "amount":
                    field["currency"] = amount_currency(raw)
                if name == "date":
                    field["precision"] = "DAY" if re.search(r"\d{4}", raw) else "MONTH_DAY"
                fields.append(field)
        for name in ("reported_speaker", "condition"):
            match = reported_actor(source["quote"]) if name == "reported_speaker" else CONDITION.search(source["quote"])
            if match:
                raw = match[1] if name == "reported_speaker" else source["quote"][match.start():]
                start = source["start"] + utf16_size(source["quote"][:match.start()])
                fields.append({"name": name, "raw": raw, "value": raw, "state": "CANDIDATE",
                               "anchor": {**source, "quote": raw, "start": start, "end": start + utf16_size(raw)}})
    return fields


def text_key(text):
    return re.sub(r"\s+", "", text).strip("。！？；;，,、．.")


def semantic_key(row):
    return (row["region_id"], row["element_type"], row["speaker"], row["speaker_basis"], row["polarity"],
            row["modality"], row["stance"], tuple(sorted({(a["origin"], a.get("attachment_id", "")) for a in row["anchors"]})),
            text_key(row["statement"]))


def combine(target, source, *, continuation=False):
    anchors = {anchor_key(row): row for row in target["anchors"] + source["anchors"]}
    target["anchors"] = sorted(anchors.values(), key=lambda a: (a["origin"], a.get("attachment_id", ""), a["start"], a["end"]))
    target["methods"] = sorted(set(target["methods"] + source["methods"]))
    for key in ("model_annotations", "model_source_suggestions", "model_relation_hints"):
        if source.get(key):
            target.setdefault(key, [])
            for entry in source[key]:
                if entry not in target[key]:
                    target[key].append(entry)
    if continuation:
        target["statement"] += "\n" + source["statement"]


def overlaps(a, b):
    return anchor_key(a)[:3] == anchor_key(b)[:3] and a["start"] < b["end"] and b["start"] < a["end"]


def contains(outer, inner):
    return anchor_key(outer)[:3] == anchor_key(inner)[:3] and outer["start"] <= inner["start"] < inner["end"] <= outer["end"]


def competing_anchor_overlap(left, right, a, b):
    if not overlaps(a, b):
        return False
    smaller, larger = (a, b) if len(a["quote"]) <= len(b["quote"]) else (b, a)
    if left["element_type"] == right["element_type"] and left["element_type"] in {"E-LAW", "E-CASE"}:
        pattern = LAW if left["element_type"] == "E-LAW" else CASE
        if (anchor_key(smaller) != anchor_key(larger) and contains(larger, smaller)
                and pattern.fullmatch(smaller["quote"].strip()) and not pattern.fullmatch(larger["quote"].strip())):
            # An explicit source identifier and a longer proposition can share their citation location.
            # Fully subsumed citation-only items are removed after independent review.
            return False
    # 同一明确裁判转述前缀可以由同句多个独立事项共享。其他正文重叠仍视为竞争边界。
    return not (left["speaker_basis"] == right["speaker_basis"] == "REPORTED" and left["speaker"] == right["speaker"]
                and smaller["start"] == larger["start"] and larger["quote"].startswith(smaller["quote"])
                and attribution_only(smaller["quote"]))


def merge_candidates(plan, candidates, gaps):
    rows, indexed, by_block = [], {}, defaultdict(list)
    order = {block["block_id"]: i for i, block in enumerate(plan["blocks"])}
    separate_rows = {block["block_id"] for block in plan["blocks"] if block.get("list") or
                     any("row" in location["position"] for location in block["locations"])}
    for row in sorted(candidates, key=lambda c: (c["methods"] != ["RULE"], anchor_key(c["anchors"][0])[:2],
                                                 c["anchors"][0]["start"], c["element_type"])):
        source = row["anchors"][0]
        if row.pop("continuation", False):
            previous = [item for item in rows if item["element_type"] == "E-FACT" and item["region_id"] == row["region_id"]
                        and item["speaker"] == row["speaker"] and item["polarity"] == row["polarity"]
                        and source["origin"] == item["anchors"][-1]["origin"]
                        and order.get(source["block_id"], -10) - order.get(item["anchors"][-1]["block_id"], -20) in (0, 1)]
            if len(previous) == 1:
                combine(previous[0], row, continuation=True)
                continue
            row["state"] = "UNRESOLVED"
            row["reason"] = "CONTINUATION_TARGET_AMBIGUOUS"
        key = semantic_key(row)
        prior = indexed.get(key)
        if prior and row["state"] == prior["state"] == "CANDIDATE" and len(prior["anchors"]) == len(row["anchors"]) == 1:
            a, b = prior["anchors"][0], row["anchors"][0]
            # 同一原话仅有标点范围不同，取实际包含较短范围的锚点，防止制造两个相互重叠的定位。
            if (contains(a, b) or contains(b, a)) and occurrence_key(a) == occurrence_key(b):
                selected = a if contains(a, b) else b
                prior["anchors"] = [selected]
                prior["statement"] = selected["quote"]
                row["anchors"] = [selected]
                combine(prior, row)
                continue
        unambiguous = (row["element_type"] != "E-FACT" or DATE.search(row["statement"]) or IDENTIFIER.search(row["statement"]) or
                       prior and any(anchor_key(a) == anchor_key(b) for a in row["anchors"] for b in prior["anchors"]))
        if prior and not IDENTIFIER.search(row["statement"]) and any(a["block_id"] in separate_rows for a in row["anchors"] + prior["anchors"]) and not any(anchor_key(a) == anchor_key(b) for a in row["anchors"] for b in prior["anchors"]):
            unambiguous = False
        if prior and row["state"] == "CANDIDATE" and unambiguous:
            combine(prior, row)
            continue
        if row["methods"] == ["MODEL"]:
            overlapping = {id(item): item for a in row["anchors"] for item in by_block[(a["origin"], a["block_id"], row["element_type"])]
                           if any(competing_anchor_overlap(row, item, a, b) for b in item["anchors"])}
            refinement = len(overlapping) == 1 and all(
                all(any(contains(b, a) for b in item["anchors"]) for a in row["anchors"])
                for item in overlapping.values())
            if overlapping and not refinement:
                # 模型多摘录不能把规则已识别的多个独立事件静默合并。
                for a in row["anchors"]:
                    gaps.append({**a, "reason": "MODEL_RULE_BOUNDARY_DIFFERENCE", "element_type": row["element_type"]})
                continue
        rows.append(row)
        indexed[key] = row
        for a in row["anchors"]:
            by_block[(a["origin"], a["block_id"], row["element_type"])].append(row)
    for row in rows:
        row["fields"] = fields_for(row)
        row["check_id"] = stable_id("check", [plan["input_identity"]["case_id"], plan["input_identity"]["document_version"],
                                               RULE_VERSION, semantic_key(row), [anchor_key(a) for a in row["anchors"]]])
    return sorted(rows, key=lambda row: (row["anchors"][0]["origin"] != "WORKING_DOCUMENT", row["anchors"][0]["start"], row["element_type"]))


def values(row, name):
    return list(dict.fromkeys(field["value"] or field["raw"] for field in row["fields"] if field["name"] == name))


def add_group(plan, kind, members, target=None, reference=None):
    if not members:
        return
    ids = [row["check_id"] for row in members]
    gid = stable_id("group", [kind, ids, target, reference])
    group = {"group_id": gid, "group_kind": kind, "region_id": members[0]["region_id"], "member_check_ids": ids,
             "target_check_id": target, "target_reference": reference, "stance": members[0]["stance"],
             "relation_state": "CANDIDATE", "state": "CANDIDATE"}
    plan["groups"].append(group)
    for row in members:
        row["group_ids"].append(gid)


def add_relation(plan, kind, source, target, reason):
    if source is target or source["region_id"] != target["region_id"]:
        return
    ids = [source["check_id"], target["check_id"]]
    rid = stable_id("relation", [kind, ids])
    if rid in source["relations"]:
        return
    record = {"relation_id": rid, "relation_type": kind, "source_check_id": ids[0], "target_check_id": ids[1],
              "state": "CANDIDATE", "restricted_dependency": False, "reason": reason, "rule_version": RULE_VERSION}
    plan["relations"].append(record)
    source["relations"].append(rid)
    target["relations"].append(rid)


def contextual_fact(previous, row, block):
    """仅以连续原文中的明确指代建立依赖，避免跨句补写主体或期间。"""
    if (not block or previous["element_type"] != "E-FACT" or row["element_type"] != "E-FACT"
            or previous["speaker"] != row["speaker"] or len(previous["anchors"]) != 1 or len(row["anchors"]) != 1):
        return False
    a, b = previous["anchors"][0], row["anchors"][0]
    if anchor_key(a)[:3] != anchor_key(b)[:3] or a["end"] > b["start"]:
        return False
    offset = block["snapshot_anchor"]["start"]
    gap = block["text"].encode("utf-16-le")[(a["end"]-offset)*2:(b["start"]-offset)*2].decode("utf-16-le")
    if not re.fullmatch(r"[，,、\s]*(?:并(?:且)?|以及|及|和)?[，,、\s]*", gap):
        return False
    text = row["statement"]
    temporal = bool(values(previous, "date") and (re.match(r"(?:于)?(?:当日|同日)", text)
                    or re.match(r"(?:不再|亦没有|也没有|亦未|也未)", text) and re.search(r"自.{0,25}日起", previous["statement"])))
    receipt = bool(re.search(r"收到$", text) and re.search(r"(?:寄出|寄送|发出|发送).{0,22}(?:通知|函件|邮件|文书)", previous["statement"]))
    return temporal or receipt


def group_claims(plan):
    by_region = defaultdict(list)
    for row in plan["checks"]:
        by_region[row["region_id"]].append(row)
    block_order = {block["block_id"]: i for i, block in enumerate(plan["blocks"])}
    original_blocks = {block["block_id"]: block for block in plan["blocks"]}
    for rows in by_region.values():
        response, evidence, request = [], [], None
        for row in rows:
            kind = row["element_type"]
            if kind == "E-CROSS":
                if response:
                    add_group(plan, "RESPONSE", response, response[0]["check_id"], response[0]["statement"])
                response = [row]
            elif kind == "E-FACT" and response and block_order.get(row["anchors"][0]["block_id"], -10) - block_order.get(response[-1]["anchors"][-1]["block_id"], -20) in (0, 1):
                response.append(row)
                add_relation(plan, "RESPONDS_TO", row, response[0], "相邻回应语境，具体归属待独立复核")
            elif response:
                add_group(plan, "RESPONSE", response, response[0]["check_id"], response[0]["statement"])
                response = []
            if kind == "E-EVID":
                if evidence:
                    add_group(plan, "EVIDENCE", evidence, evidence[0]["check_id"], evidence[0]["statement"])
                evidence = [row]
            elif kind == "E-PURP" and evidence:
                evidence.append(row)
                add_relation(plan, "SUPPORTS", evidence[0], row, "同一证据条目下所列证明对象")
            elif kind == "E-PURP":
                add_group(plan, "EVIDENCE", [row], reference="证据对象待定位")
            elif evidence:
                add_group(plan, "EVIDENCE", evidence, evidence[0]["check_id"], evidence[0]["statement"])
                evidence = []
            if kind == "E-CLAIM":
                if request and row["modality"] == "ALTERNATIVE":
                    add_relation(plan, "ALTERNATIVE_TO", row, request, "原文备位措辞")
                request = row
                add_group(plan, "REQUEST", [row], row["check_id"])
            if kind == "E-SUBJ":
                add_group(plan, "SUBJECT", [row], row["check_id"])
            if kind == "E-FOCUS":
                add_group(plan, "ISSUE", [row], row["check_id"])
            if kind == "E-ERR":
                add_group(plan, "PRIOR_ERROR", [row], row["check_id"], "原审裁判位置待定位")
        if response:
            add_group(plan, "RESPONSE", response, response[0]["check_id"], response[0]["statement"])
        if evidence:
            add_group(plan, "EVIDENCE", evidence, evidence[0]["check_id"], evidence[0]["statement"])
        # 以同一位置、明确交易身份或原文指示关系建立候选联系。
        by_block, by_identity = defaultdict(list), defaultdict(list)
        for row in rows:
            for source in row["anchors"]:
                by_block[source["block_id"]].append(row)
            if row["element_type"] in {"E-FACT", "E-CROSS"}:
                # 合同或订单编号不能单独证明两笔履行事件是同一笔交易。
                for field in row["fields"]:
                    if field["name"] == "identifier" and re.search(r"流水号|回单", field["raw"]):
                        match = IDENTIFIER.search(field["raw"])
                        by_identity[match[2]].append(row)
        for items in by_block.values():
            items = list({row["check_id"]: row for row in items}.values())
            for index, row in enumerate(items):
                kind = row["element_type"]
                if index and contextual_fact(items[index-1], row, original_blocks.get(row["anchors"][0]["block_id"])):
                    add_relation(plan, "DEPENDS_ON", row, items[index-1], FACT_CONTEXT_REASON)
                if kind not in {"E-LAW", "E-CALC"}:
                    continue
                for other in items[max(0, index - 1):index] + items[index + 1:index + 2]:
                    if kind == "E-LAW" and other["element_type"] in {"E-CLAIM", "E-FACT"}:
                        if LAW.search(row["statement"]):
                            add_relation(plan, "REFERS_TO", other, row, "同一原文段的相邻引用，具体论证归属待复核")
                        else:
                            add_relation(plan, "DEPENDS_ON", row, other, "同段相邻法律评价及事实前提待复核")
                    if kind == "E-CALC" and other["element_type"] == "E-FACT":
                        if not PERIODIC_INTEREST_TOTAL.match(row["statement"]) or PERIODIC_PAYMENT.search(other["statement"]):
                            add_relation(plan, "CALC_INPUT", other, row, "同段相邻事实可能构成计算输入，口径待核")
                    if kind == "E-CALC" and other["element_type"] == "E-CLAIM":
                        add_relation(plan, "SUPPORTS", row, other, "同段相邻请求及推导金额待核")
        for items in by_identity.values():
            for index, row in enumerate(items):
                amounts = monetary_fields(row)
                for other in items[index + 1:]:
                    other_amounts = monetary_fields(other)
                    if (row.get("quoted_polarity", row["polarity"]) != other.get("quoted_polarity", other["polarity"]) or
                            different_comparable_amounts(amounts, other_amounts)):
                        add_relation(plan, "CONFLICTS_WITH", row, other, "同一明确事务编号的金额或肯否差异")
        for row in rows:
            for hint in row.get("model_relation_hints", []):
                source = hint["target_anchor"]
                targets = {item["check_id"]: item for item in by_block.get(source["block_id"], []) if item is not row and
                           any(anchor_key(a)[:3] == anchor_key(source)[:3] and a["start"] <= source["start"] < source["end"] <= a["end"]
                               for a in item["anchors"])}
                if len(targets) == 1:
                    target = next(iter(targets.values()))
                    if hint["type"] == "CALC_INPUT" and row["element_type"] == "E-CALC" and target["element_type"] == "E-FACT":
                        # 既有关系契约为输入指向计算。两端类型明确时纠正模型的反向表达，避免与本地边构成虚假循环。
                        add_relation(plan, "CALC_INPUT", target, row, "模型原文定位建议，关系语义待独立复核")
                    else:
                        add_relation(plan, hint["type"], row, target, "模型原文定位建议，关系语义待独立复核")
                    hint["target_check_id"] = target["check_id"]
                else:
                    hint["state"] = "UNRESOLVED"
                    hint["reason"] = "RELATION_TARGET_NOT_UNIQUE"


def source_plan(plan, row):
    kind, text = row["element_type"], row["statement"]
    permissions = plan["input_identity"]["legal_permissions"]
    def add(source, purpose, kinds, *, required=True, gaps=()):
        state = "PLANNED"
        if source == "STATUTE" and not permissions["statutes"]:
            state = "PERMISSION_REQUIRED"
        if source == "PRECEDENT" and not (values(row, "case_number") and all(
                (permissions["guiding_cases"] if case.startswith("指导案例") else case in permissions["external_case_numbers"])
                for case in values(row, "case_number"))):
            state = "PERMISSION_REQUIRED"
        if source == "PROCEDURE_SOURCE" and not plan["input_identity"]["procedure_sources"]:
            state = "SOURCE_SCOPE_UNCONFIRMED"
        requirement = {"check_id": row["check_id"], "source_kind": source, "purpose": purpose,
                       "required": required, "expected_material_kinds": kinds, "subject": row["speaker"],
                       "matter": text, "account": values(row, "account"), "channel": values(row, "channel"),
                       "period": values(row, "period") or values(row, "date"),
                       "source_hint": values(row, "identifier") + values(row, "evidence_reference") + values(row, "statute") + values(row, "case_number"),
                       "source_scope": "CURRENT_DOCUMENT" if source == "DOCUMENT" else "CURRENT_CASE_PROCEDURE" if source == "PROCEDURE_SOURCE" else
                       "CURRENT_CASE_EVIDENCE" if source == "CASE_EVIDENCE" else "AUTHORIZED_LEGAL_SOURCE",
                       "missing_inputs": list(gaps), "state": state}
        requirement["requirement_id"] = stable_id("source", [row["check_id"], source, purpose])
        plan["source_requirements"].append(requirement)
        row["source_requirements"].append(requirement["requirement_id"])
    add("DOCUMENT", "核对原始陈述及限定范围", ["待核文书"])
    if kind == "E-FACT":
        payment = re.search(r"付款|支付|已付|未付|转账|汇款|收款|还款|入账|偿还|缴纳|缴费", text)
        agreement = re.search(r"签订|签署|借条|(?:双方|合同|协议).{0,12}约定", text) and not re.search(r"未按.{0,20}约定|违反.{0,20}约定", text)
        if row["speaker_basis"] == "REPORTED" and row["speaker"] and ADJUDICATOR_ROLE.fullmatch(row["speaker"]):
            add("CASE_EVIDENCE", "核对实际裁判或仲裁文书的认定及处理范围", ["裁判文书", "判决书", "仲裁裁决书"])
        elif payment and not agreement:
            gaps = []
            if row["polarity"] == "NEGATE":
                gaps = [name for name in ("account", "channel") if not values(row, name)]
                if not any(re.search(r"从.+至|截至|为止", period) for period in values(row, "period")):
                    gaps.append("complete_period")
            add("CASE_EVIDENCE", "核对付款事件或完整否定期间", ["转账记录", "银行流水", "收付款凭证"], gaps=gaps)
        elif agreement:
            add("CASE_EVIDENCE", "核对约定内容", ["合同", "借条", "协议"])
        elif re.search(r"交付|发货|送货|签收|验收", text):
            add("CASE_EVIDENCE", "核对实际履行事件", ["交付凭证", "签收记录", "履行记录"])
        else:
            add("CASE_EVIDENCE", "核对独立事实及发生范围", ["相关原始凭证"])
    elif kind == "E-CALC":
        required_inputs = ("base", "rate", "period", "method") if re.search(r"利息|利率|违约金", text) else ("base", "method")
        missing = [name for name in required_inputs if not (
            name == "base" and len(values(row, "amount")) >= 2 or name == "rate" and values(row, "rate") or
            name == "period" and (values(row, "period") or values(row, "term")) or name == "method" and re.search(r"[×÷=＋+−]", text))]
        row["calculation_missing_inputs"] = missing
        add("CASE_EVIDENCE", "核对计算原始输入及期间", ["合同", "履行凭证", "计算明细"], gaps=missing)
    elif kind == "E-LAW":
        add("STATUTE", "核对引用身份、文本或法律命题", ["法律法规", "司法解释"], gaps=[] if values(row, "statute") else ["legal_basis"])
        if not LAW.search(text):
            add("CASE_EVIDENCE", "核对法律评价所依赖事实", ["相关事实凭证"], gaps=["fact_dependencies"])
    elif kind == "E-CASE":
        add("PRECEDENT", "核对案例身份与引用范围", ["案例原文"], gaps=[] if values(row, "case_number") else ["case_number"])
    elif kind in {"E-CROSS", "E-ERR"}:
        add("PROCEDURE_SOURCE", "核对回应对象或原审裁判内容", ["对方文书", "原审裁判", "证据目录"], gaps=["target_location"])
        if kind == "E-CROSS":
            add("CASE_EVIDENCE", "核对质证涉及的底层证据", ["被质证材料"], required=False)
    elif kind in {"E-EVID", "E-PURP"}:
        add("CASE_EVIDENCE", "核对证据身份或独立证明对象", ["证据原件", "对应证明材料"])
    elif kind == "E-PROC":
        if plan["input_identity"]["stage"] == "final_award" and re.search(r"仲裁.*异议|首次开庭", text):
            add("PROCEDURE_SOURCE", "核对仲裁异议时间", ["仲裁异议提交记录", "仲裁庭审记录"])
        elif plan["input_identity"]["stage"] == "final_award" and re.search(r"仲裁.*期限|答辩期限|反请求期限", text):
            add("PROCEDURE_SOURCE", "核对仲裁程序期限", ["仲裁受理通知书", "仲裁答辩通知书", "仲裁反请求通知书", "机构仲裁规则"])
        else:
            add("PROCEDURE_SOURCE", "核对程序事项及期间", ["送达回证", "程序文书", "裁判文书"])
    elif kind == "E-SUBJ":
        add("CASE_EVIDENCE", "核对主体身份与资格", ["主体身份材料"], required=False)
    elif kind == "E-CLAIM":
        if (plan["input_identity"]["stage"] == "first_instance" and row["speaker"] in {"答辩人", "被告"}
                and re.match(r"^(?:答辩请求|请求)\s*[:：]?\s*(?:依法)?(?:驳回|不予支持)", text)):
            add("PROCEDURE_SOURCE", "核对一审答辩对应文书", ["民事起诉状", "证据清单"])
        if (plan["input_identity"]["stage"] == "second_instance" and row["speaker"] == "上诉人"
                and re.search(r"改判|撤销(?:原判|原审|一审)|发回重审", text)):
            add("PROCEDURE_SOURCE", "核对上诉请求对应的原审判项", ["民事判决书", "民事裁定书"])
        add("CASE_EVIDENCE", "核对请求对应的事实基础", ["请求所依赖的原始凭证"], required=False)


def reconcile_coverage(plan, gaps, blocks):
    by_block = defaultdict(list)
    for row in plan["checks"]:
        if row["state"] == "CANDIDATE":
            for a in row["anchors"]:
                by_block[(a["origin"], a["block_id"])].append((a["start"], a["end"], row["check_id"]))
    coverage = []
    represented_attachments = set()
    for block in blocks:
        origin, bid = block["origin"], block["block_id"]
        base = {"origin": origin, "block_id": bid}
        if origin == "ATTACHMENT":
            represented_attachments.add((block["attachment_id"], block["attachment_region_id"]))
            base.update(attachment_id=block["attachment_id"], attachment_region_id=block["attachment_region_id"])
        raw_bytes = block["text"].encode("utf-16-le")
        offset = block["snapshot_anchor"]["start"]
        for span in block["dispositions"]:
            start, end = span["start"], span["end"]
            if span["disposition"] in {"CONTEXT", "STRUCTURE"} and block["in_scope"]:
                coverage.append({**base, **span})
                continue
            if not block["in_scope"] or block["quality"] != "READABLE":
                coverage.append({**base, "start": start, "end": end, "disposition": "UNRESOLVED",
                                 "reason": "OUTSIDE_REQUESTED_SCOPE" if not block["in_scope"] else "UNREADABLE_INPUT"})
                continue
            events = defaultdict(list)
            for a, b, cid in by_block[(origin, bid)]:
                if a < end and b > start:
                    events[max(start, a)].append((cid, 1))
                    events[min(end, b)].append((cid, -1))
            bounds = sorted({start, end, *events})
            active = defaultdict(int)
            for a, b in zip(bounds, bounds[1:]):
                for cid, delta in events[a]:
                    active[cid] += delta
                    if not active[cid]:
                        del active[cid]
                ids = sorted(active)
                if ids:
                    coverage.append({**base, "start": a, "end": b, "disposition": "CANDIDATE", "check_ids": ids})
                else:
                    raw = raw_bytes[(a-offset)*2:(b-offset)*2].decode("utf-16-le")
                    context = not re.search(r"[\w\u3400-\u9fff]", raw) or text_key(raw) in RHETORIC
                    coverage.append({**base, "start": a, "end": b, "disposition": "CONTEXT" if context else "UNRESOLVED",
                                     **({} if context else {"reason": "NO_ANCHORED_FIRST_PASS_CANDIDATE"})})
    plan["coverage"]["claim_ranges"] = coverage
    unresolved = [row for row in coverage if row["disposition"] == "UNRESOLVED"] + gaps
    for block in plan["attachment_blocks"]:
        if (block["attachment_id"], block["region_id"]) in represented_attachments:
            continue
        unresolved.append({"origin": "ATTACHMENT", "attachment_id": block["attachment_id"], "block_id": block["region_id"],
                           **block["snapshot_anchor"], "reason": "ATTACHMENT_SEMANTIC_SCOPE_REQUIRES_CONFIRMATION" if block["quality"] == "READABLE" else "UNREADABLE_INPUT"})
    plan["coverage"]["unresolved_block_ids"] = sorted({row["block_id"] for row in unresolved if row["origin"] == "WORKING_DOCUMENT"})
    plan["review"]["unresolved_ranges"] = unresolved


def missing_fields(plan, source_blocks):
    # 初始产品规则只形成待复核候选。法定必备字段规则仍须专业评审。
    checks = defaultdict(set)
    for row in plan["checks"]:
        if row["state"] == "CANDIDATE":
            checks[row["region_id"]].add(row["element_type"])
    pending = []
    unresolved_blocks = {(row["origin"], row["block_id"]) for row in plan["review"]["unresolved_ranges"]}
    unmapped_attachments = len(plan["attachment_blocks"]) != sum(block["origin"] == "ATTACHMENT" for block in source_blocks)
    for region in plan["regions"]:
        if region["confidence"] != "HIGH":
            continue
        blocks = [block for block in source_blocks if block["region_id"] == region["region_id"]]
        checked_ranges = [{"origin": b["origin"], "block_id": b["block_id"], **b["snapshot_anchor"],
                           **({"attachment_id": b["attachment_id"], "attachment_region_id": b["attachment_region_id"]} if b["origin"] == "ATTACHMENT" else {})}
                          for b in blocks]
        coverage_limited = (unmapped_attachments or any(not b["in_scope"] or b["quality"] != "READABLE" or (b["origin"], b["block_id"]) in unresolved_blocks for b in blocks) or
                            bool(plan["coverage"]["limitations"] or plan["coverage"]["attachment_limitations"]))
        for code, field, elements, signal, position in FIELD_RULES.get(region["profile_key"], ()):
            if set(elements) & checks[region["region_id"]]:
                continue
            if any(re.search(signal, b["text"]) for b in blocks if b["in_scope"] and b["quality"] == "READABLE"):
                # 原文出现相应信号但首轮没有形成独立主张时，D5 检查漏拆或结构归属。
                if elements:
                    pending.append({"rule_id": f"product-{code}", "rule_version": RULE_VERSION, "field": field,
                                    "scope": region["region_id"], "checked_ranges": checked_ranges,
                                    "state": "UNRESOLVED", "reason": "ORIGINAL_SIGNAL_REQUIRES_REVIEW"})
                continue
            if coverage_limited:
                pending.append({"rule_id": f"product-{code}", "rule_version": RULE_VERSION, "field": field,
                                "scope": region["region_id"], "checked_ranges": checked_ranges,
                                "state": "UNRESOLVED", "reason": "FIELD_SCOPE_NOT_FULLY_RESOLVED"})
                continue
            rule_id = f"product-{code}"
            record = {"rule_id": rule_id, "rule_version": RULE_VERSION, "field": field, "applicability": "CANDIDATE",
                      "scope": region["region_id"], "expected_location": position, "checked_ranges": checked_ranges,
                      "state": "CANDIDATE", "reason": "产品字段检查未见明确内容，待独立复核及专业规则确认"}
            record["missing_id"] = stable_id("missing", [plan["run_key"], region["region_id"], rule_id])
            plan["missing_fields"].append(record)
    plan["coverage"]["field_review_pending"] = pending


def normalize_claims(plan, candidates, gaps, blocks):
    plan["checks"] = merge_candidates(plan, candidates, gaps)
    group_claims(plan)
    for row in plan["checks"]:
        source_plan(plan, row)
    reconcile_coverage(plan, gaps, blocks)
    missing_fields(plan, blocks)
    plan["review"].update(state="AWAITING_REVIEW", first_pass_ref=stable_id("first-pass", [plan["run_key"],
                                [row["check_id"] for row in plan["checks"]]]))
