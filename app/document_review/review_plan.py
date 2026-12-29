"""文书检查项草案及受信评审配置的运行映射。"""

from .statement_patterns import EVENT_PATTERNS, LAW


SUGGESTED_KINDS = {
    "付款": ["银行回单", "银行流水"],
    "余额": ["合同对账单", "银行流水"],
    "合同": ["合同", "补充协议"],
    "签收": ["签收单", "验收单"],
    "交付": ["送货单", "交付记录"],
}


def original_check(block):
    """直接绑定完整原文，类型仅用于核验草案，不改变检索输入。"""
    text = block["text"]
    kind = next((name for name, pattern in EVENT_PATTERNS if pattern.search(text)), "原文核验")
    if LAW.search(text) or block.get("kind") == "legal":
        kind = "法律提及"
    elif block.get("kind") == "exhibit":
        kind = "证据提及"
    return {"id": block["id"] + ".1", "kind": kind, "start": 0, "end": len(text), "quote": text,
            "query": text, "status": "pending", "reason": None}


def snapshot_ranges(report):
    offset = 0
    ranges = {}
    for block in report["blocks"]:
        ranges[block["id"]] = offset
        offset += len(block["text"]) + 1
    return ranges


def draft_plan(report, blocks, authority):
    starts = snapshot_ranges(report)
    text = authority["text"]
    candidates = []
    for block in blocks:
        start = starts[block.get("parent_id", block["id"])]
        start += block.get("_fragment_start", 0)
        if text[start:start + len(block["text"])] != block["text"]:
            raise ValueError("检查项草案的原文位置与快照不符。")
        checks = block.get("checks") or [original_check(block)]
        for check in checks:
            left, right = start + check["start"], start + check["end"]
            if left >= right or not check["quote"].strip():
                continue
            if text[left:right] != check["quote"]:
                raise ValueError("检查项草案的引句与快照不符。")
            utf16_start = len(text[:left].encode("utf-16-le")) // 2
            utf16_end = utf16_start + len(check["quote"].encode("utf-16-le")) // 2
            candidates.append({"candidate_id": check["id"], "fragment_id": block["id"],
                               "kind": check["kind"], "statement": check["quote"],
                               "anchors": [{"start": utf16_start, "end": utf16_end, "quote": check["quote"]}],
                               "suggested_kinds": SUGGESTED_KINDS.get(check["kind"], []), "status": "UNREVIEWED"})
    return {"schema_version": 1, "snapshot": authority["snapshot"], "candidates": candidates}


def requested_evidence(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "evidence_id" and isinstance(item, str):
                yield item
            elif isinstance(item, (dict, list)):
                yield from requested_evidence(item)
    elif isinstance(value, list):
        for item in value:
            yield from requested_evidence(item)


def procedural_evidence(profile, procedure, check_id):
    section = {"first_instance": "first_instance", "second_instance": "appeal_comparison",
               "final_award": "arbitration"}.get(procedure.get("stage"))
    entry = profile.get(section)
    if not isinstance(entry, dict) or entry.get("approved") is not True:
        return []
    checks = entry.get("checks", {})
    if not isinstance(checks, dict) or check_id not in checks:
        return []
    sources = {key: val for key, val in entry.items() if key != "checks"}
    return list(requested_evidence([sources, checks[check_id]]))


def build_mapping(connections, authority, catalog, profile, anchors=None):
    # 解析进程也生成草案；仅在 Harness 环境做正式契约校验。
    from dataclasses import asdict
    from evidence_harness.core.contracts import MAX_EVIDENCE, HarnessError, get_object, get_text, require
    from evidence_harness.core.service_contracts import fields, reviewed_request, snapshot_ref

    configured = isinstance(profile, dict) and "direction_review" in profile
    direction = profile.get("direction_review") if configured else None
    state = {"configured": configured, "invalid": False, "checks": [], "items": {}}
    if not configured:
        return state
    code = "INVALID_DIRECTION_REVIEW_PROFILE"
    try:
        raw = fields(direction, code, ("approved", "snapshot", "checks", "issues"), ("conflicts",))
        entries = get_object(raw["checks"], code)
        issues = get_object(raw["issues"], code)
        require(raw["approved"] is True, "REVIEW_PROFILE_NOT_APPROVED")
        require(snapshot_ref(raw["snapshot"], code) == authority.snapshot, "REVIEW_SCOPE_MISMATCH")
    except HarnessError as error:
        state["invalid"] = True
        entries = direction.get("checks", {}) if isinstance(direction, dict) else {}
        if isinstance(entries, dict):
            state["checks"] = [{"check_id": key, "fragment_id": None, "status": "INVALID", "reason": error.code}
                               for key in entries]
        return state

    ranges = []
    for block in connections["blocks"]:
        if block.get("verification_error"):
            continue
        fragment = block["text"]
        span = (anchors or {}).get(block["id"])
        start = span["start"] if span is not None else authority.text.find(fragment)
        if span is not None or (start >= 0 and authority.text.find(fragment, start + 1) < 0):
            ranges.append((start, start + len(fragment), block))
    for check_id, value in entries.items():
        row = {"check_id": check_id, "fragment_id": None, "status": "NOT_EXECUTED"}
        state["checks"].append(row)
        try:
            item = fields(value, code, ("issue_id", "statement", "anchors", "requirements"), ("rule_ids",))
            get_text(check_id, code, 160)
            require(item["issue_id"] in issues, code)
            parsed = reviewed_request({"schema_version": 1, "snapshot": asdict(authority.snapshot), "checks": [
                {"check_id": check_id, **{key: item[key] for key in ("statement", "anchors", "requirements")}}]})
            check, = parsed.checks
            spans = [anchor.codepoints(authority.text) for anchor in check.anchors]
        except (HarnessError, TypeError, KeyError) as error:
            row.update(status="INVALID", reason=error.code if isinstance(error, HarnessError) else code)
            continue
        matches = [block for start, end, block in ranges
                   if all(start <= span["start"] < span["end"] <= end for span in spans)]
        if len(matches) != 1:
            row["reason"] = "CHECK_SPANS_FRAGMENTS" if not matches else "AMBIGUOUS_REVIEW_FRAGMENT"
            continue
        block, = matches
        if block["id"] not in (anchors or {}) and any(
                authority.text.find(span["quote"]) != span["start"] or
                authority.text.find(span["quote"], span["start"] + 1) >= 0 for span in spans):
            row["reason"] = "AMBIGUOUS_REVIEW_ANCHOR"
            continue
        row["fragment_id"] = block["id"]
        declared = list(requested_evidence(item["requirements"]))
        declared.extend(procedural_evidence(profile, connections["procedure"], check_id))
        needed = [key for key in dict.fromkeys(declared) if key in catalog.initial]
        request = state["items"].get(block["id"], {"review_check_ids": [], "evidence_ids": [], "requirements": 0})
        required = list(dict.fromkeys([*request["evidence_ids"], *needed]))
        if (len(request["review_check_ids"]) == 10 or len(required) > MAX_EVIDENCE
                or request["requirements"] + len(check.requirements) > 50):
            row["reason"] = "REVIEW_CHECK_LIMIT"
            continue
        state["items"][block["id"]] = {"review_check_ids": [*request["review_check_ids"], check_id],
                                        "evidence_ids": required,
                                        "requirements": request["requirements"] + len(check.requirements)}
        row["status"] = "SELECTED"
        row["anchors"] = item["anchors"]
    return state


def report_plan(mapping, draft, snapshot, results):
    mapping = mapping or {"configured": False, "invalid": False, "checks": []}
    approved_spans = {}
    checks = []
    for entry in mapping["checks"]:
        row = {key: value for key, value in entry.items() if key != "anchors"}
        if entry["status"] == "SELECTED":
            result = results.get(entry["fragment_id"], {})
            checked = result.get("review", {}).get("checks", [])
            if any(check.get("check_id") == entry["check_id"] for check in checked):
                row["status"] = "EXECUTED"
                approved_spans.setdefault(entry["fragment_id"], []).extend(entry["anchors"])
            else:
                row.update(status="NOT_EXECUTED", reason=result.get("error", "REVIEW_RESULT_MISSING"))
        checks.append(row)
    candidates = []
    invalid_draft = False
    if draft is not None:
        if (isinstance(draft, dict) and draft.get("schema_version") == 1 and draft.get("snapshot") == snapshot
                and isinstance(draft.get("candidates"), list)):
            candidates = draft["candidates"]
        else:
            invalid_draft = True
    for candidate in candidates:
        if (not isinstance(candidate, dict) or candidate.get("status") != "UNREVIEWED"
                or not isinstance(candidate.get("candidate_id"), str) or not isinstance(candidate.get("fragment_id"), str)
                or not isinstance(candidate.get("anchors"), list) or not candidate["anchors"]
                or any(not isinstance(anchor, dict) or type(anchor.get("start")) is not int or type(anchor.get("end")) is not int
                       or not 0 <= anchor["start"] < anchor["end"] for anchor in candidate["anchors"])):
            invalid_draft = True
            break
    if invalid_draft:
        candidates = []
    pending = [candidate["candidate_id"] for candidate in candidates if not all(
        any(approved["start"] <= anchor["start"] < anchor["end"] <= approved["end"]
            for approved in approved_spans.get(candidate["fragment_id"], ())) for anchor in candidate["anchors"])]
    if mapping["invalid"] or invalid_draft:
        status = "INVALID"
    elif not mapping["configured"]:
        status = "NOT_CONFIGURED"
    else:
        status = "PARTIAL" if pending or any(row["status"] != "EXECUTED" for row in checks) else "COMPLETE"
    return {"status": status, "checks": checks, "unreviewed_candidate_ids": pending}
