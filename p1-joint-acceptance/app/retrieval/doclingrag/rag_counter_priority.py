"""普通文书关联的明确差异线索和扩展候选筛选。"""

import re

import numpy as np

from .rag_priority import (TOP_FIVE, SECONDARY_STATEMENT, comparison_text,
                           identifiers, potential_counter_score)
from .rag_support import anchor_values, query_facts, text_terms


GUARANTEE = re.compile(r"保证责任|担保责任")
GUARANTEE_EXCLUSION = re.compile(r"(?:不承担|不负担|不属于|不属)[^。；\n]{0,38}(?:保证|担保)责任|(?:保证|担保)责任[^。；\n]{0,20}(?:不包括|不涵盖|不及于)")
COST_TOPICS = (
    ("律师费", re.compile(r"律师(?:代理|服务)?费")),
    ("保全保险费", re.compile(r"保全(?:保险|担保)费")),
    ("保全费", re.compile(r"保全费")),
    ("诉讼费", re.compile(r"诉讼费|案件受理费")),
    ("仲裁费", re.compile(r"仲裁费")),
    ("违约金", re.compile(r"违约金")),
    ("利息", re.compile(r"利息")),
    ("本金", re.compile(r"本金")),
)
OUTCOME_QUERY = re.compile(r"(?:仲裁庭|法院)(?:最终|已经|依法|实际)?(?:判令|裁决|判决|支持|认定)|(?:裁决|判决)(?:最终|已经|明确)?(?:判令|支持|认定|要求)")
FULL_OUTCOME = re.compile(r"(?:支持|返还|退还|给付|支付|赔偿)[^。；，]{0,12}(?:全额|全部|所有)|(?:全额|全部|所有)[^。；，]{0,12}(?:支持|返还|退还|给付|支付|赔偿)")
NUMBERED_RESULT = re.compile(r"(?:^|[。；\n])\s*(?:[一二三四五六七八九十]+[、.．]|\d+[.、．])[^。；\n]{0,90}(?:给付|支付|返还|退还|赔偿|承担|驳回)")
OTHER_REJECTION = re.compile(r"驳回[^。；\n]{0,28}(?:其他|其余)[^。；\n]{0,10}(?:仲裁|诉讼)?请求")
EXTERNAL = re.compile(r"指导案例|参考案例|类案|另案裁判|在该案中|该案中")
REQUEST = re.compile(r"请求判令|诉请|申请人主张|原告主张|请求裁决|证据目录|证明目的")
COUNTER_CUE = re.compile(r"不予支持|驳回|不承担|不属于|无关联|无法认定|条件未满足|尚未|未能|拒绝")
POST_COMPLETION_NONPAYMENT = re.compile(
    r"(?:调解|和解)协议(?:已(?:经)?|全部)?履行完毕(?:之)?后[^。；]{0,20}(?:仍未|尚未|没有|未)(?:支付|给付|付款|清偿|偿还)"
)
SETTLEMENT_FORMED = re.compile(r"(?:达成|签订|签署)[^。；]{0,18}(?:调解|和解)协议")
SETTLEMENT_PAYMENT = re.compile(r"支付[^。；]{0,18}(?:货款|工程款|款项|欠款|债务)|付款义务|支付义务")
COMPLETION_RECORD = re.compile(r"(?:目前|现|现已|截至[^。；，]{1,15})?[，,]?\s*(?:已(?:经)?|实际)?(?:全部|完全)履行完毕[。；]?")
COMPLETION_EXPLICIT = re.compile(r"(?:调解|和解)协议(?:已(?:经)?|实际)(?:全部|完全)?履行完毕")
COMPLETION_EXCLUSION = re.compile(r"尚未|并未|未履行|没有|应当|必须|须|将|拟|如果|若|待|预计|主张|称|要求|其他协议|另一协议")
NAMED_PAYER = re.compile(r"^[\u4e00-\u9fff]{1,24}?(?:公司|企业|机构|医院|学校)|^[甲乙丙丁]方|^[\u4e00-\u9fff]某(?:某)?")


def usable_source(query, text, source):
    if EXTERNAL.search(text) or EXTERNAL.search(source):
        return False
    expected, actual = identifiers(query), identifiers(text)
    return not any(not expected[key] & actual[key] for key in expected.keys() & actual.keys())


def counter_topics(query, texts, base, sources):
    """独立保留不同责任项目的否定，以及同一裁决主文中的其他请求驳回。"""
    query = comparison_text(query)
    terms = text_terms(query)
    costs = [topic for topic, pattern in COST_TOPICS if pattern.search(query)] if (
        GUARANTEE.search(query) and not GUARANTEE_EXCLUSION.search(query)) else []
    paired_disposition = bool(OUTCOME_QUERY.search(query) and FULL_OUTCOME.search(query) and any(
        NUMBERED_RESULT.search(texts[i]) and not REQUEST.search(texts[i]) and
        terms & text_terms(texts[i]) and usable_source(query, texts[i], sources[i])
        for i in base))
    payer = NAMED_PAYER.match(query)
    settlement_context = bool(payer and POST_COMPLETION_NONPAYMENT.search(query) and any(
        payer[0] in texts[i] and SETTLEMENT_FORMED.search(texts[i]) and SETTLEMENT_PAYMENT.search(texts[i])
        and not REQUEST.search(texts[i]) and usable_source(query, texts[i], sources[i]) for i in base))
    signals = []
    for text, source in zip(texts, sources, strict=True):
        topics = set()
        if usable_source(query, text, source):
            if paired_disposition and NUMBERED_RESULT.search(text) and OTHER_REJECTION.search(text) and not REQUEST.search(text):
                topics.add("裁决其他请求")
            if costs:
                for sentence in re.split(r"[。；\n]", text):
                    if GUARANTEE_EXCLUSION.search(sentence):
                        topics.update(topic for topic, pattern in COST_TOPICS if topic in costs and pattern.search(sentence))
            if settlement_context and not COMPLETION_EXCLUSION.search(text) and (
                    COMPLETION_RECORD.fullmatch(text.strip()) or
                    payer[0] in text and COMPLETION_EXPLICIT.search(text)):
                topics.add("调解和解实际履行完毕")
        signals.append(topics)
    return signals


def allocate_counter_topics(query, ordered, relevance, raw, joint, anchors, mass, texts, sources=None):
    """在前五的非首要位置补足未覆盖的明确反证项目，不丢失已经覆盖的明确值。"""
    if len(ordered) <= TOP_FIVE:
        return ordered
    selected = list(ordered[:TOP_FIVE])
    signals = counter_topics(query, texts, selected, sources or [""] * len(texts))
    if not any(signals):
        return ordered
    weights = mass / max(mass.sum(), 1e-9)
    for _ in range(2):
        covered = set().union(*(signals[i] for i in selected))
        baseline = joint[selected].max(axis=0)
        literals = (raw[selected][:, anchors] > 0).any(axis=0)
        best = None
        for candidate in ordered[TOP_FIVE:]:
            if candidate in selected or not signals[candidate] - covered:
                continue
            for position in range(2, TOP_FIVE):
                removed = selected[position]
                kept = selected[:position] + selected[position+1:] + [candidate]
                following = set().union(*(signals[i] for i in kept))
                if not covered <= following or not (literals <= (raw[kept][:, anchors] > 0).any(axis=0)).all():
                    continue
                loss = np.maximum(baseline - joint[kept].max(axis=0), 0.) @ weights
                score = len(following-covered) - 2*loss + .25*(relevance[candidate]-relevance[removed])
                choice = (float(score), -position, -candidate)
                if best is None or choice > best:
                    best = choice
        if best is None or best[0] <= .25:
            break
        selected[-best[1]] = -best[2]
    return selected + [i for i in ordered if i not in selected]


def complete_anchor_record(query, rows):
    """仅在复杂查询中的各文字事实均带锚点且已有原文同时记载全部明确锚点时收敛预算。"""
    facts = query_facts(query)
    anchors = {next(iter(fact["values"])) for fact in facts if fact["kind"] == "anchor"}
    textual = [fact for fact in facts if fact["kind"] == "text"]
    if len(anchors) < 3 or any(not fact["values"] for fact in textual):
        return set()
    terms = text_terms(query)
    for row in rows[:TOP_FIVE]:
        quote = row["text"]
        if REQUEST.search(quote) or SECONDARY_STATEMENT.search(quote):
            continue
        actual_terms = text_terms(quote)
        if (anchors <= anchor_values(quote) and len(terms & actual_terms) >= max(3, len(terms)/3)
                and all(fact["terms"] & actual_terms for fact in textual)):
            return anchors
    return set()


def select_ordinary_evidence(query, rows):
    """已覆盖明确锚点的复杂原段，扩展位置仅保留可对照的原文。"""
    if len(rows) <= TOP_FIVE:
        return rows
    anchors = complete_anchor_record(query, rows)
    if not anchors:
        return rows
    terms = text_terms(query)
    texts = [row["text"] for row in rows]
    sources = [row["path"] for row in rows]
    topics = counter_topics(query, texts, range(TOP_FIVE), sources)
    selected = list(rows[:TOP_FIVE])
    known = set().union(*topics[:TOP_FIVE])
    for index, row in enumerate(rows[TOP_FIVE:], TOP_FIVE):
        text = row["text"]
        if not usable_source(query, text, row["path"]):
            continue
        if (anchors & anchor_values(text) or potential_counter_score(query, text) or
                topics[index] - known or
                COUNTER_CUE.search(text) and len(terms & text_terms(text)) >= max(3, len(terms)/3)):
            selected.append(row)
            known.update(topics[index])
    return selected
