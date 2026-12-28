"""D5 依据受管原文独立生成可机械确认的事项，并校验候选定位。"""

import re
from hashlib import sha256

from .decomposition import fingerprint, utf16_size
from .decomposition_claims import (AMOUNT, CASE, CONDITION, CROSS, DATE, ERR, EVIDENCE, FOCUS, LAW, LEGAL,
                                    NEGATIVE, PROC, PURPOSE, RATE, REPORTER, SUBJECT, TERM, ADJUDICATOR_ROLE, IMPLICIT_AWARD,
                                    INDEPENDENT_SWITCH, RULE_VERSION, TEMPORAL_LEAD, AGREEMENT_TEMPORAL_LEAD, anchor, attribution_only, candidate, clauses,
                                    CALCULATION_TARGET, calculation_fact, derived_calculation, protected_quotes, recorded_fact, reported_actor, response_target_heading, select_elements, table_columns, text_ranges)
from .decomposition_normalization import anchor_key, fields_for, occurrence_key, semantic_key, stable_id
from .statement_patterns import IDENTIFIER


SEMANTIC_FIELDS = ("speaker", "speaker_basis", "reported_by", "polarity", "modality", "stance", "quoted_polarity")
REQUEST_START = re.compile(r"(?:\s*(?:[一二三四五六七八九十\d]+[、.．])?\s*)(?:诉讼请求|反诉请求|仲裁请求|上诉请求|请求|判令|裁令|责令|请于|要求|驳回|撤销原判|改判)")
RELIEF = r"判令|请求|支付|偿还|返还|赔偿|承担|驳回|撤销|改判|利息|诉讼费|律师费|违约金"
REQUEST_BOUNDARY = re.compile(r"[。！？；;\n]+|(?:[，,、]\s*|以及|并且|并|及)(?=\s*(?:" + RELIEF + r"))")
CITATION_ONLY = re.compile(r"(?:依据|根据|依照|援引|参见)?\s*(?:" + LAW.pattern.split("|")[0] + r"|" + CASE.pattern + r")\s*[。；;，,]?")
SENTENCE_BOUNDARY = re.compile(r"[。！？；;\n\t]")
QUALIFIERS = (NEGATIVE, CONDITION, REPORTER)
CLAUSE_SWITCH = re.compile(INDEPENDENT_SWITCH.pattern + r"|[，,]\s*(?=(?:我方|备位|于同日|暂计|共计|按.{0,25}(?:合计|暂计)))|(?:并且|以及|并|及)\s*(?=(?:支付|偿还|返还|判令|请求|赔偿|承担|实际交付|实际付款))")
HISTORICAL_NOTICE = re.compile(r"(?:发出|致送|发送|发函|寄送|送达)[^。！？；]{0,70}(?:函|通知)")
APPEAL_AWARD_ERROR = re.compile(
    r"(?:一审|原审)(?:法院)?(?:判决|判令)(?:原告|被告|上诉人|被上诉人)"
    r"(?:支付|偿还|返还|赔偿)(?:货款|借款|本金|利息|赔偿金|违约金|诉讼费)?"
    r"(?:人民币)?[0-9]+(?:\.[0-9]{1,2})?元(?:错误|有误|不当)[。.]?"
)


def mechanical_inventory(blocks, regions, *, verify_payments=False):
    """仅确认原文直接表示的身份、独立请求、证据身份及引文编号。

    请求拆分采用独立的请求区语法，事实、法律评价与复杂程序语义仍须语义复核。
    """
    headers = [block for block in blocks if block["kind"] == "table_header"]
    rows = []
    for block in blocks:
        if block["quality"] != "READABLE" or not block["in_scope"]:
            continue
        region = regions[block["region_id"]]
        allowed = region["allowed_elements"]
        text = block["text"]
        # 独立回切完整字段，不能把带限定、转述或否定的句子当作字段记录。
        appeal_field = (region.get("subtype") == "appeal" and block["kind"] == "general"
                        and text.startswith(("原审案号", "一审案号", "裁判类型", "送达日期", "上诉期限")))
        if ((block["kind"] == "fact" or appeal_field) and region["confidence"] == "HIGH"
                and len(block["dispositions"]) == 1 and block["dispositions"][0]["disposition"] == "SUBSTANTIVE"):
            if calculation_fact(text):
                element = "E-FACT"
            elif CALCULATION_TARGET.fullmatch(text):
                element = "E-CALC"
            elif region.get("subtype") == "appeal" and APPEAL_AWARD_ERROR.fullmatch(text):
                # 只确认上诉状引用的原判内容及指错范围，实际判项仍须与本案原件对照。
                element = "E-ERR"
            else:
                element = None
            if element in allowed and select_elements(text, block, region) == [element]:
                rows.append(candidate(element, region, [anchor(block, 0, len(text))], method="INDEPENDENT_RULE"))
                continue
        if verify_payments and block["kind"] == "fact" and "E-FACT" in allowed:
            from harness.evidence_harness.core.payment_records import payment_record

            # 独立于 D3 的句子切分，按完整交易语法从原文回切。
            if payment_record(text):
                end = len(text.rstrip("。."))
                rows.append(candidate("E-FACT", region, [anchor(block, 0, end)], method="INDEPENDENT_RULE"))
                continue
        if response_target_heading(text, region):
            continue
        if region["confidence"] == "HIGH" and "E-SUBJ" in allowed and SUBJECT.match(text):
            rows.append(candidate("E-SUBJ", region, [anchor(block, 0, len(text))], method="INDEPENDENT_RULE"))
            continue
        columns = table_columns(block, headers)
        if columns and "E-EVID" in allowed:
            parts = [anchor(block, left, right) for left, right, disposition in text_ranges(block)
                     if disposition == "SUBSTANTIVE" and columns.get(text[:left].count("\t")) == "E-EVID"]
            if parts:
                rows.append(candidate("E-EVID", region, parts, method="INDEPENDENT_RULE"))
        for left, right, disposition in text_ranges(block):
            if disposition not in {"SUBSTANTIVE", "UNRESOLVED"}:
                continue
            raw = text[left:right]
            if "E-CLAIM" in allowed and region.get("author_role") and (block["kind"] == "request" or REQUEST_START.match(raw)):
                start = 0
                bounds = [(match.start(), match.end()) for match in REQUEST_BOUNDARY.finditer(raw)] + [(len(raw), len(raw))]
                for finish, next_start in bounds:
                    phrase = raw[start:finish].strip()
                    offset = left + start + len(raw[start:finish]) - len(raw[start:finish].lstrip())
                    start = next_start
                    # 本句必须直接表达请求，且没有否定、转述或假设限定语。
                    if (phrase and (REQUEST_START.match(phrase) or re.match(RELIEF, phrase))
                            and not (CONDITION.search(phrase) or NEGATIVE.search(phrase) or reported_actor(phrase))
                            and not re.search(r"(?:共计|合计|计得|暂计|折算|尚欠|依法认定)", phrase)):
                        rows.append(candidate("E-CLAIM", region, [anchor(block, offset, offset + len(phrase))], method="INDEPENDENT_RULE"))
            # 独立核对明确的引用身份；引用所承载的法律论证不由此放行。
            clean = raw.strip().rstrip("。；;，,")
            if CITATION_ONLY.fullmatch(raw.strip()):
                element = "E-LAW" if LAW.search(clean) else "E-CASE"
                if element in allowed:
                    offset = left + len(raw) - len(raw.lstrip())
                    rows.append(candidate(element, region, [anchor(block, offset, offset + len(clean))], method="INDEPENDENT_RULE"))
            else:
                # 只确认逐字引用身份，法律论证及案例适用性仍由完整语义复核处理。
                if "E-LAW" in allowed:
                    for match in LAW.finditer(raw):
                        if match.group().startswith("《") and LAW.fullmatch(match.group()):
                            rows.append(candidate("E-LAW", region, [anchor(block, left + match.start(), left + match.end())], method="INDEPENDENT_RULE"))
                citation_context = raw + "\n" + str(block.get("section") or "")
                if ("E-CASE" in select_elements(raw, block, region) and re.search(r"参见|参考|参照|援引|另案|类案|案例|判例|裁判观点", citation_context)):
                    for match in CASE.finditer(raw):
                        rows.append(candidate("E-CASE", region, [anchor(block, left + match.start(), left + match.end())], method="INDEPENDENT_RULE"))
    return rows


def check_signature(row):
    return (row["element_type"], row["region_id"], tuple(sorted(occurrence_key(a) for a in row["anchors"])))


def expected_check_id(plan, row):
    return stable_id("check", [plan["input_identity"]["case_id"], plan["input_identity"]["document_version"],
                               RULE_VERSION, semantic_key(row), [anchor_key(a) for a in row["anchors"]]])


def source_index(blocks):
    return {(b["origin"], b.get("attachment_id", ""), b["block_id"]): b for b in blocks}


def validate_structure(plan):
    if plan["schema_version"] != 1 or plan["run_key"] != fingerprint(plan["input_identity"]):
        raise ValueError("D5 输入身份无效")
    if plan["plan_digest"] != fingerprint({k: v for k, v in plan.items() if k != "plan_digest"}):
        raise ValueError("D5 输入摘要无效")
    identity, snapshot = plan["input_identity"], plan["snapshot"]
    if (identity["snapshot_id"] != snapshot["snapshot_id"] or identity["case_id"] != snapshot["case_id"] or
            identity["authority_document_version"] != snapshot["document_version"]):
        raise ValueError("D5 快照身份不一致")
    regions = {region["region_id"]: region for region in plan["regions"]}
    ids = set()
    for block in plan["blocks"]:
        bid = block["block_id"]
        if bid in ids or bid not in regions[block["region_id"]]["block_ids"]:
            raise ValueError("D5 原文区块归属无效")
        ids.add(bid)
        if "text" not in block:  # 已阻断的大稿件或空稿件只有范围清单。
            if not plan["coverage"]["blocked_reason"]:
                raise ValueError("D5 原文缺失")
            continue
        if sha256(block["text"].encode("utf-8")).hexdigest() != block["text_sha256"]:
            raise ValueError("D5 原文区块哈希不符")
        start, end = block["snapshot_anchor"]["start"], block["snapshot_anchor"]["end"]
        ranges = block["dispositions"]
        if (end - start != utf16_size(block["text"]) or not ranges or ranges[0]["start"] != start or ranges[-1]["end"] != end or
                any(a["end"] != b["start"] for a, b in zip(ranges, ranges[1:])) or any(r["start"] >= r["end"] for r in ranges)):
            raise ValueError("D5 原文覆盖范围无效")
    if ids != {bid for region in regions.values() for bid in region["block_ids"]}:
        raise ValueError("D5 区域覆盖无效")


def validate_anchor(a, indexed, *, allowed_region=None, element=None):
    if not isinstance(a, dict) or type(a.get("start")) is not int or type(a.get("end")) is not int:
        raise ValueError("INVALID_ANCHOR_RANGE")
    block = indexed.get(anchor_key(a)[:3])
    if not block or not block["in_scope"] or block["quality"] != "READABLE":
        raise ValueError("ANCHOR_OUTSIDE_READABLE_SCOPE")
    if allowed_region is not None and block["region_id"] != allowed_region:
        raise ValueError("ANCHOR_REGION_MISMATCH")
    offset = block["snapshot_anchor"]["start"]
    if not offset <= a["start"] < a["end"] <= block["snapshot_anchor"]["end"]:
        raise ValueError("INVALID_ANCHOR_RANGE")
    raw = block["text"].encode("utf-16-le")
    try:
        quote = raw[(a["start"] - offset)*2:(a["end"] - offset)*2].decode("utf-16-le")
    except UnicodeError as error:
        raise ValueError("ANCHOR_SPLITS_UTF16_PAIR") from error
    if not quote.strip() or quote != a.get("quote"):
        raise ValueError("ANCHOR_QUOTE_MISMATCH")
    if a["origin"] == "ATTACHMENT" and any(a.get(key) != block.get(key) for key in ("document_version", "attachment_region_id", "location")):
        raise ValueError("ATTACHMENT_VERSION_OR_POSITION_MISMATCH")
    if element is not None:
        substantive = any(span["disposition"] in {"SUBSTANTIVE", "UNRESOLVED"} and span["start"] < a["end"] and a["start"] < span["end"] for span in block["dispositions"])
        if not substantive and not (element == "E-SUBJ" and SUBJECT.match(block["text"]) and a["start"] == offset and a["end"] == block["snapshot_anchor"]["end"]):
            raise ValueError("ANCHOR_ONLY_STRUCTURE_OR_CONTEXT")
    return block


def canonical_row(plan, row, indexed, regions):
    """重建可回切的候选及确定属性。身份或语义错项返回原因，修复候选仍待独立证据。"""
    region = regions.get(row["region_id"])
    if not region or row["element_type"] not in region["allowed_elements"]:
        raise ValueError("ELEMENT_OUTSIDE_PROFILE")
    anchors = row["anchors"]
    if not isinstance(anchors, list) or not anchors:
        raise ValueError("EMPTY_ANCHORS")
    for a in anchors:
        validate_anchor(a, indexed, allowed_region=region["region_id"], element=row["element_type"])
    ordered = sorted(anchors, key=lambda a: (a["origin"], a.get("attachment_id", ""), a["start"], a["end"]))
    if len({anchor_key(a) for a in ordered}) != len(ordered) or any(a["origin"] != ordered[0]["origin"] or a.get("attachment_id") != ordered[0].get("attachment_id") for a in ordered):
        raise ValueError("ANCHOR_DUPLICATE_OR_CROSS_ORIGIN")
    if any(a["end"] > b["start"] for a, b in zip(ordered, ordered[1:])):
        raise ValueError("ANCHOR_OVERLAP")
    rebuilt = candidate(row["element_type"], region, ordered, method="REVIEW_CANONICAL")
    # 重复出现位置的规范陈述只展示一次相同原话。多段归并保持各原话顺序。
    rebuilt["statement"] = "\n".join(dict.fromkeys(a["quote"] for a in ordered))
    rebuilt["methods"] = list(row.get("methods") or ["REVIEW_CANONICAL"])
    if row.get("state") == "UNRESOLVED":
        rebuilt["state"] = "UNRESOLVED"
        rebuilt["reason"] = row.get("reason", "FIRST_PASS_UNRESOLVED")
    rebuilt["fields"] = fields_for(rebuilt)
    rebuilt["check_id"] = expected_check_id(plan, rebuilt)
    problems = []
    if any(row.get(k) != rebuilt.get(k) for k in (*SEMANTIC_FIELDS, "statement")):
        problems.append("SEMANTIC_ATTRIBUTE_MISMATCH")
    if row.get("fields") != rebuilt["fields"]:
        problems.append("FIELD_OR_VALUE_MISMATCH")
    if row.get("check_id") != rebuilt["check_id"]:
        problems.append("CHECK_ID_MISMATCH")
    if row.get("state") not in {"CANDIDATE", "UNRESOLVED"} or row.get("applicability") != "CANDIDATE":
        problems.append("FIRST_PASS_STATE_INVALID")
    for field in row.get("fields", []):
        try:
            validate_anchor(field["anchor"], indexed, allowed_region=row["region_id"])
        except (KeyError, TypeError, ValueError):
            problems.append("FIELD_ANCHOR_INVALID")
            break
    for annotation in row.get("model_annotations", []):
        try:
            source = annotation["anchor"]
            validate_anchor(source, indexed, allowed_region=row["region_id"])
            if not any(anchor_key(a)[:3] == anchor_key(source)[:3] and a["start"] <= source["start"] < source["end"] <= a["end"] for a in ordered):
                raise ValueError
            if annotation["field"] in {"speaker", "polarity", "modality", "stance"} and annotation["value"] != rebuilt.get(annotation["field"]):
                problems.append("MODEL_SEMANTIC_DISAGREEMENT")
            rebuilt.setdefault("model_annotations", []).append(annotation)
        except (ValueError, KeyError, TypeError):
            problems.append("MODEL_ANNOTATION_INVALID")
    if row.get("model_source_suggestions"):
        rebuilt["model_source_suggestions"] = list(row["model_source_suggestions"])
    for hint in row.get("model_relation_hints", []):
        try:
            validate_anchor(hint["target_anchor"], indexed, allowed_region=row["region_id"])
            if hint["type"] not in {"SUPPORTS", "RESPONDS_TO", "REFERS_TO", "CALC_INPUT", "DEPENDS_ON", "ALTERNATIVE_TO", "CONFLICTS_WITH"}:
                raise ValueError
            rebuilt.setdefault("model_relation_hints", []).append({"type": hint["type"], "target_anchor": hint["target_anchor"], "state": "CANDIDATE"})
        except (ValueError, KeyError, TypeError):
            problems.append("MODEL_RELATION_INVALID")
    return rebuilt, sorted(set(problems))


def original_semantics_supported(row, indexed, regions):
    """两轮一致之外，原文须有对应类型及完整限定语的可复核线索。"""
    text, kind = row["statement"], row["element_type"]
    region = regions[row["region_id"]]
    blocks = [indexed[anchor_key(a)[:3]] for a in row["anchors"]]
    if any(response_target_heading(block["text"], region) for block in blocks):
        return False
    supported = {
        "E-SUBJ": bool(SUBJECT.match(text)),
        "E-CLAIM": bool(REQUEST_START.match(text) or (any(b["kind"] == "request" or REQUEST_START.match(b["text"]) for b in blocks) and re.match(RELIEF, text))),
        "E-FACT": bool(recorded_fact(text) or (row["speaker_basis"] == "REPORTED" and row["speaker"]
                                               and ADJUDICATOR_ROLE.fullmatch(row["speaker"]))),
        "E-CALC": derived_calculation(text, blocks[0]["text"]),
        "E-EVID": bool(EVIDENCE.search(text) or any(b.get("table_headers") for b in blocks)),
        "E-PURP": bool(PURPOSE.search(text) or any(b.get("table_headers") for b in blocks) or region["profile_key"] == "zj"),
        "E-LAW": bool(LAW.search(text) or LEGAL.search(text)), "E-CASE": bool(CASE.search(text)),
        "E-FOCUS": bool(FOCUS.search(text)), "E-PROC": bool(PROC.search(text)),
        "E-CROSS": bool(CROSS.search(text)), "E-ERR": bool(ERR.search(text)),
    }.get(kind, False)
    table_identity = kind in {"E-EVID", "E-PURP"} and any(b.get("table_headers") for b in blocks)
    request_context = any(b["kind"] == "request" or REQUEST_START.match(b["text"]) for b in blocks)
    selected_types = select_elements(text, blocks[0], region, request=bool(request_context), purpose=bool(kind == "E-PURP" and (PURPOSE.search(text) or region["profile_key"] == "zj")))
    if kind not in selected_types and not table_identity and not (kind == "E-CLAIM" and request_context and re.match(RELIEF, text)):
        supported = False
    if not supported or row["state"] != "CANDIDATE" or any(field["name"] in {"amount", "date"} and field["value"] is None for field in row["fields"]):
        return False
    for a, block in zip(row["anchors"], blocks):
        if attribution_only(a["quote"]) and len(row["anchors"]) > 1:
            continue
        if kind == "E-FACT":
            independent = [a["quote"][left:right] for left, right in clauses(a["quote"])
                           if select_elements(a["quote"][left:right], block, region)]
            if len(independent) > 1:
                return False
        offset = block["snapshot_anchor"]["start"]
        raw = block["text"].encode("utf-16-le")
        left = len(raw[:(a["start"]-offset)*2].decode("utf-16-le"))
        right = left + len(a["quote"])
        quoted = protected_quotes(block["text"])
        if any(left < end and start < right and not (left < start and end <= right) for start, end in quoted):
            return False
        # A literal, explicitly typed citation identifies a legal source; neighboring legal analysis is a separate scope.
        if (kind == "E-LAW" and LAW.fullmatch(a["quote"].strip()) or kind == "E-CASE" and CASE.fullmatch(a["quote"].strip())):
            continue
        boundaries = [m for m in SENTENCE_BOUNDARY.finditer(block["text"]) if not any(start <= m.start() < end for start, end in quoted)]
        sentence_start = max((m.end() for m in boundaries if m.end() <= left), default=0)
        next_boundary = next((m for m in boundaries if m.start() >= right), None)
        sentence_end = next_boundary.start() if next_boundary else len(block["text"])
        if kind == "E-FACT":
            if AGREEMENT_TEMPORAL_LEAD.fullmatch(a["quote"].strip()):
                return False
            # 句首仅表达前置时点，不能将其抛弃后单独放行后续动作。
            lead = block["text"][sentence_start:left].strip()
            if AGREEMENT_TEMPORAL_LEAD.fullmatch(lead.rstrip("，,").strip()):
                return False
        # 在完整原句中识别边界。日期、金额或否定恰好是下一子句的开头时，
        # 仅截取两者之间的文本会截断边界的前瞻条件。
        if (kind == "E-CLAIM" and a["quote"].startswith("要求")
                and HISTORICAL_NOTICE.search(block["text"], sentence_start, left)):
            return False
        switches, start = [], sentence_start
        for switch in CLAUSE_SWITCH.finditer(block["text"], sentence_start, sentence_end):
            if switch.group().startswith(("，", ",")) and TEMPORAL_LEAD.fullmatch(block["text"][start:switch.start()].strip()):
                continue
            switches.append(switch)
            start = switch.end()
        for pattern in (*QUALIFIERS, AMOUNT, DATE, RATE, TERM, IDENTIFIER):
            for match in pattern.finditer(block["text"], sentence_start, sentence_end):
                absolute_start = offset + utf16_size(block["text"][:match.start()])
                absolute_end = offset + utf16_size(block["text"][:match.end()])
                contained = any(anchor_key(other)[:3] == anchor_key(a)[:3] and other["start"] <= absolute_start < absolute_end <= other["end"] for other in row["anchors"])
                partial = match.start() < right and left < match.end() and not contained
                # 同一原句中未收入的否定、条件或转述，可能改变独立子项的语义。
                # 只有已明确切换到另一独立陈述的短语，才允许由下一项保留该限定语。
                before, after = min(right, match.end()), max(left, match.start())
                switched = any(before <= switch.start() <= switch.end() <= after for switch in switches)
                if pattern is CONDITION and match.end() <= left and not contained:
                    # 同句前置条件可能支配后续结论，须由实际锚点保留。
                    return False
                if (pattern is REPORTER and match.end() <= left and not contained
                        and ADJUDICATOR_ROLE.fullmatch(match[1]) and IMPLICIT_AWARD.match(a["quote"])):
                    return False
                if partial or not contained and not switched:
                    return False
    return True
