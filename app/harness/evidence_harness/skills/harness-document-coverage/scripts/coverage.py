"""完整文书结构清单与逐项执行覆盖。"""

import re
from datetime import date
from collections import Counter
from unicodedata import category

from document_review.docx import TITLE, SECTION
from document_review.statement_patterns import AMBIGUOUS, AMOUNT, DATES, EVENT_PATTERNS, EXHIBIT, IDENTIFIER, LAW, MATERIAL_CODE
from document_review.review_plan import snapshot_ranges


FIXED_TITLES = re.compile(r"^(?:民事)?(?:上诉状|上诉答辩状|二审答辩状|反诉状)|^仲裁(?:申请书|答辩书|反请求申请书)$")
BOILERPLATE = {"综上所述。", "综上所述", "此致", "特此说明。"}
TABLE_LABELS = {"序号", "编号", "证据编号", "证据名称", "材料名", "材料名称", "材料类型", "日期", "金额",
                "主体", "付款人", "收款人", "页码", "证明目的", "备注", "依据", "数量", "单价"}
KEY_TERMS = re.compile(r"判令|驳回|撤销|反诉|反请求|期限|截止|受送达|证据|案号|裁判|原告|被告|仲裁|应付|实付|利息|余额|尚欠|万元|元")
TOPIC_HEADING = re.compile(r"^\s*(?:[（(][一二三四五六七八九十\d]+[）)]|[一二三四五六七八九十\d]+[、.．])\s*"
                           r"(?:(?:合同|协议|合伙|委托|合作|借贷|劳动|租赁|买卖)(?:合同|协议|关系)?(?:的)?"
                           r"(?:建立过程|形成过程|签订过程|履行过程|履行情况|履行|订立|成立|形成|解除|终止)|"
                           r"(?:基本事实|事实经过|争议焦点|相关证据|证据分析|法律依据|法律分析|答辩意见))\s*[:：]?\s*$")


def confirmed_skip(block):
    text = block["text"].strip()
    if block["limitations"]:
        return False
    if text in BOILERPLATE or TOPIC_HEADING.fullmatch(text):
        return True
    # 仅识别单独成段的文书落款。含法律事实、期限或附加说明的段落继续核验。
    if block["kind"] == "metadata":
        if re.fullmatch(r"此致\s*[:：]\s*[\u4e00-\u9fff]{1,30}(?:人民法院|仲裁委员会)|具状人\s*[:：]\s*[\u4e00-\u9fff]{1,30}", text):
            return True
        written = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日", text)
        if written:
            try:
                date(*map(int, written.groups()))
            except ValueError:
                return False
            return True
    if block["kind"] == "heading":
        return bool(TITLE.fullmatch(text) or FIXED_TITLES.fullmatch(text) or SECTION.fullmatch(text))
    if block["kind"] == "table_header":
        return all(label.strip() in TABLE_LABELS for label in text.split("\t"))
    return False


def critical(block):
    if confirmed_skip(block) or block["limitations"]:
        return False
    if block["kind"] in {"fact", "request", "legal", "metadata", "exhibit"}:
        return True
    text = block["text"]
    patterns = (AMOUNT, DATES, IDENTIFIER, LAW, EXHIBIT, MATERIAL_CODE, AMBIGUOUS, KEY_TERMS,
                *(pattern for _, pattern in EVENT_PATTERNS))
    return "row" in block["segments"][0] or any(pattern.search(text) for pattern in patterns)


def include_required(report, selection):
    marked = {block["id"] for block in selection["blocks"]}
    # 桌面宽筛会标记全部非标题段。已确认的落款只登记结构覆盖，避免产生虚假的事件。
    return [block for block in report["blocks"] if not block["limitations"] and
            not (block["kind"] == "metadata" and confirmed_skip(block)) and
            (block["id"] in marked or critical(block))]


def make_inventory(report, blocks, snapshot, *, blocked_reason=None):
    starts = snapshot_ranges(report)
    fragments = {}
    by_unit = {}
    for block in blocks:
        unit = block.get("parent_id", block["id"])
        start = starts[unit] + block.get("_fragment_start", 0)
        fragments[block["id"]] = {"start": start, "end": start + len(block["text"])}
        by_unit.setdefault(unit, []).append(block["id"])
    omitted = {block.get("parent_id", block["id"]) for block in blocks if block.get("initial_evidence_omitted")}
    units = []
    for block in report["blocks"]:
        identity = block["id"]
        ids = by_unit.get(identity, [])
        start = starts[identity]
        if block["limitations"]:
            status, reason = "UNSUPPORTED", "、".join(block["limitations"])
        elif confirmed_skip(block) and not ids:
            status, reason = "SKIPPED_CONFIRMED", "STRUCTURAL_OR_BOILERPLATE"
        elif blocked_reason:
            status, reason = "UNPROCESSED", blocked_reason
        elif ids:
            status, reason = "UNPROCESSED", "AWAITING_VERIFICATION"
        else:
            status, reason = "NEEDS_REVIEW", "SCREENING_NOT_SELECTED"
        anchor = {"start": start, "end": start + len(block["text"])}
        units.append({"unit_id": identity, "position": block["segments"][0], "positions": block["segments"],
                      "snapshot_anchor": anchor, "fragment_ids": ids, "status": status, "reason": reason,
                      "confirmed_skip": confirmed_skip(block), "evidence_omitted": identity in omitted})
    limitations = list(report["limitations"])
    limitations.extend({"part": part, "reason": "未提取独立文档部件"} for part in report.get("coverage_parts", []))
    for index, limitation in enumerate(limitations, 1):
        if any(unit["status"] == "UNSUPPORTED" and unit["position"].get("body_index") == limitation.get("body_index")
               and unit["position"].get("row") == limitation.get("row") for unit in units):
            continue
        position = {key: value for key, value in limitation.items() if key != "reason"}
        units.append({"unit_id": f"limitation-{index}", "position": position, "positions": [position],
                      "fragment_ids": [], "status": "UNSUPPORTED", "reason": limitation["reason"],
                      "confirmed_skip": False})
    inventory = {"schema_version": 1, "snapshot": snapshot, "units": units,
                 "fragments": fragments, "limitations": limitations}
    if blocked_reason:
        inventory["blocked_reason"] = blocked_reason
    return inventory


def validate_anchors(inventory, snapshot, text, blocks):
    if inventory is None:
        return {}
    if inventory.get("schema_version") != 1 or inventory.get("snapshot") != snapshot:
        raise ValueError("覆盖清单与当前授权快照不符。")
    anchors = inventory["fragments"]
    if set(anchors) != {block["id"] for block in blocks}:
        raise ValueError("覆盖清单与当前文书片段不符。")
    assigned = {}
    for unit in inventory["units"]:
        for key in unit["fragment_ids"]:
            if key in assigned:
                raise ValueError("覆盖清单中片段归属重复。")
            assigned[key] = unit["snapshot_anchor"]
    if set(assigned) != set(anchors):
        raise ValueError("覆盖清单缺少片段归属。")
    for block in blocks:
        key = block["id"]
        span = anchors[key]
        start, end = span["start"], span["end"]
        origin = assigned[key]
        if (type(start) is not int or type(end) is not int
                or not 0 <= origin["start"] <= start < end <= origin["end"] <= len(text)
                or text[start:end] != block["text"]):
            raise ValueError("覆盖清单原文坐标与当前片段不符。")
    return anchors


def checked_spans(result, fragment):
    evidence = result.get("evidence", {})
    candidates = [item for item in evidence.get("claims", []) if item.get("assessment_complete") is True]
    for item in result.get("legal_references", {}).get("items", []):
        if item.get("status") in {"SOURCE_LINKED", "VERIFIED", "COMPLETE"}:
            candidates.append(item["anchor"])
    for item in result.get("review", {}).get("checks", []):
        if item.get("sources") and all(source.get("assessment_complete") is True for source in item["sources"]):
            candidates.extend(anchor["fragment"] for anchor in item["anchors"])
    spans = []
    for candidate in candidates:
        start, end = candidate.get("start"), candidate.get("end")
        if (type(start) is int and type(end) is int and 0 <= start < end <= len(fragment)
                and fragment[start:end] == candidate.get("quote")):
            spans.append((start, end))
    return spans


def significant(char):
    return not char.isspace() and not category(char).startswith("P")


def coverage_report(inventory, text, results, review_plan):
    if inventory is None:
        return {"status": "UNAVAILABLE", "summary": {}, "units": [], "limitations": []}
    pending_checks = [row for row in (review_plan or {}).get("checks", []) if row["status"] != "EXECUTED"]
    pending_fragments = {row.get("fragment_id") for row in pending_checks}
    units = []
    for entry in inventory["units"]:
        unit = {key: value for key, value in entry.items() if key not in {"confirmed_skip", "evidence_omitted"}}
        ids = unit["fragment_ids"]
        if ids:
            anchor = unit["snapshot_anchor"]
            covered = set()
            for key in ids:
                span = inventory["fragments"][key]
                value = results.get(key, {})
                for start, end in checked_spans(value, text[span["start"]:span["end"]]):
                    if 0 <= start < end <= span["end"] - span["start"]:
                        covered.update(range(span["start"] + start, span["start"] + end))
            unfinished = any(results.get(key, {}).get("conclusion", {}).get("status") in {None, "INCOMPLETE", "INVALID_INPUT"}
                             for key in ids)
            blocked = entry.get("evidence_omitted", False) or not pending_fragments.isdisjoint(ids)
            # 已核完的文字无需逐字分类，尚未开始的片段也无需扫描原文。
            offsets = range(anchor["start"], anchor["end"])
            if not unfinished and not blocked and all(offset in covered or not significant(text[offset]) for offset in offsets):
                unit.update(status="CHECKED", reason="VERIFIED_SPANS")
            elif any(offset in offsets and significant(text[offset]) for offset in covered):
                unit.update(status="PARTIAL", reason="UNCHECKED_OR_INCOMPLETE_SPANS")
            elif entry["confirmed_skip"] and not unfinished and not blocked:
                unit.update(status="SKIPPED_CONFIRMED", reason="STRUCTURAL_OR_BOILERPLATE")
            elif unfinished:
                unit.update(status="UNPROCESSED", reason="VERIFICATION_INCOMPLETE")
            else:
                unit.update(status="NEEDS_REVIEW", reason="NO_CHECKED_SPANS")
        units.append(unit)
    statuses = ("CHECKED", "PARTIAL", "SKIPPED_CONFIRMED", "NEEDS_REVIEW", "UNSUPPORTED", "UNPROCESSED")
    counts = Counter(unit["status"] for unit in units)
    summary = {"total": len(units), **{status.lower(): counts[status] for status in statuses}}
    complete = summary["total"] == summary["checked"] + summary["skipped_confirmed"] and not pending_checks
    complete = complete and not inventory.get("blocked_reason") and (review_plan or {}).get("status") != "INVALID"
    complete = complete and not any(row.get("reason") == "LIMITED_REVIEW_SCOPE" for row in inventory["limitations"])
    return {"status": "COMPLETE" if complete else "PARTIAL", "summary": summary, "units": units,
            "limitations": [*inventory["limitations"], *pending_checks]}
