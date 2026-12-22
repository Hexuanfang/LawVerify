"""文书准备 D0–D2 的内部版本化结构、类型及范围清单。"""

import json
import re
from hashlib import sha256
from unicodedata import category

from .coverage import BOILERPLATE, confirmed_skip, critical
from .decomposition_types import PROFILE_VERSION, RULE_VERSION as TYPE_RULE_VERSION, classify_document, title_subtype
from .docx import SECTION
from .statement_patterns import AMOUNT, EVENT_PATTERNS, LAW


PLAN_FILE = "decomposition-plan.json"
RULE_VERSION = "decomposition-input-v1"
STRUCTURE_VERSION = "docx-structure-v1"


def fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def utf16_size(text):
    return len(text.encode("utf-16-le")) // 2


def save_revision(snapshot_id):
    match = re.fullmatch(r"app-(\d+)", snapshot_id)
    return int(match[1]) if match else None


def attachment_inventory(context, documents):
    """仅处理可信编排层明确声明的组成附件及其版本化解析区域。"""
    declared = (context or {}).get("attachments") or []
    available = {row["document_id"]: row for row in documents.values()}
    restricted = {row["materialId"]: row for row in (context or {}).get("material_restrictions", [])}
    identities, records, limitations = [], [], []
    seen = set()
    for item in declared:
        document_id = item["document_id"]
        if document_id in seen:
            raise ValueError("组成附件身份重复。")
        seen.add(document_id)
        identity = {key: item[key] for key in ("document_id", "document_version", "sha256")}
        pages = item.get("pages", [])
        if any(type(page) is not int or page < 1 for page in pages):
            raise ValueError("组成附件页范围无效。")
        identity.update(name=item.get("name"), pages=pages)
        identities.append(identity)
        source = available.get(document_id)
        exclusion = restricted.get(document_id, {})
        if source is None or exclusion.get("excluded"):
            limitations.append({"document_id": document_id, "pages": pages, "reason": "组成附件缺失或不在当前授权范围"})
            continue
        if any(source[key] != item[key] for key in ("document_version", "sha256")):
            raise ValueError("组成附件的原件或解析版本与当前案卷不符。")
        regions = item.get("regions") or []
        identity["region_digest"] = fingerprint(regions)
        excluded_pages = set(exclusion.get("pages") or [])
        recorded_pages = set()
        region_ids = set()
        start = 0
        for region in regions:
            region_id = region["region_id"]
            if region_id in region_ids:
                raise ValueError("组成附件解析区域重复。")
            region_ids.add(region_id)
            locator = region.get("locator") or {}
            page = locator.get("page")
            if page is not None and (type(page) is not int or page < 1):
                raise ValueError("组成附件物理页无效。")
            if page in excluded_pages or pages and page not in pages:
                continue
            text = region.get("text") or ""
            end = start + utf16_size(text)
            box = locator.get("box")
            valid_box = (box is None or isinstance(box, list) and len(box) == 4
                         and all(type(value) in (int, float) and 0 <= value <= 1 for value in box)
                         and box[0] < box[2] and box[1] < box[3])
            if not valid_box:
                raise ValueError("组成附件区域坐标无效。")
            quality = region.get("quality", "READABLE")
            if not text.strip():
                quality = "UNREADABLE"
            elif not (page or locator.get("paragraph")) and quality == "READABLE":
                quality = "LIMITED"
            readable = bool(text.strip() and quality == "READABLE" and (page or locator.get("paragraph")))
            if page:
                recorded_pages.add(page)
            records.append({"attachment_id": document_id, "region_id": region_id, "origin": "ATTACHMENT",
                            "location": locator, "text": text, "snapshot_anchor": {"start": start, "end": end},
                            "quality": quality, "disposition": "SUBSTANTIVE" if readable else "UNRESOLVED"})
            if not readable:
                limitations.append({"document_id": document_id, "region_id": region_id, "location": locator,
                                    "reason": "组成附件区域未读清或无有效定位"})
            start = end + 1  # 同一附件文本快照中的区域分隔。
        missing = sorted(set(pages) - recorded_pages)
        if missing or not regions:
            limitations.append({"document_id": document_id, "pages": missing or pages, "reason": "组成附件缺少对应解析区域"})
    return identities, records, limitations


def input_identity(report, scope, snapshot, procedure, documents, context, upstream, scope_mode):
    version = snapshot["document_version"]
    if (snapshot["case_id"] != scope["case_id"] or snapshot["snapshot_id"] != scope["snapshot_id"]
            or re.fullmatch(r"[0-9a-fA-F]{64}", version) and version.lower() != report["sha256"]):
        raise ValueError("文书拆解输入与当前案卷或稿件快照不符。")
    context = context or {}
    if (context.get("case_id") not in (None, scope["case_id"])
            or context.get("document_version") not in (None, report["sha256"])):
        raise ValueError("文书拆解元数据与当前案卷或稿件版本不符。")
    confirmed = (upstream or {}).get("confirmed") or {}
    case = (upstream or {}).get("case") or context.get("case") or {}
    details = confirmed.get("caseDetails") or {}
    legal = context.get("legal_permissions") or {}
    material_scope = [{"document_id": row["document_id"], "document_version": row["document_version"],
                       "sha256": row["sha256"], "path": row["path"]}
                      for row in sorted(documents.values(), key=lambda item: item["path"])]
    return {
        "case_id": scope["case_id"], "snapshot_id": scope["snapshot_id"],
        "save_revision": save_revision(scope["snapshot_id"]),
        "document_id": context.get("document_id"), "document_version": report["sha256"],
        "authority_document_version": version,
        "filename": context.get("filename") or report["file"], "block_revision": context.get("block_revision"),
        "parser_version": snapshot.get("parse_version", "docx-body-v1"),
        "structure_version": STRUCTURE_VERSION, "stage": procedure["stage"], "track": procedure["track"],
        "scope": scope_mode, "case_context": case, "document_purpose": details.get("documentPurpose") or context.get("document_purpose"),
        "confirmed_type": confirmed.get("documentType") or context.get("confirmed_type"),
        "import_type": context.get("import_type"), "our_role": case.get("side"), "event_date": context.get("event_date"),
        "source_key": (upstream or {}).get("sourceKey"),
        "confirmed_context_digest": fingerprint(confirmed) if confirmed.get("confirmed") is True else None,
        "authority_approved": context.get("authority_approved") is True,
        "policy_mode": context.get("policy_mode"), "policy_digest": context.get("policy_digest"),
        "authority_rule_version": snapshot.get("rule_version"),
        "model_transfer_allowed": context.get("model_transfer_allowed") is True,
        "legal_permissions": {"statutes": legal.get("statutes") is True, "guiding_cases": legal.get("guiding_cases") is True,
                              "external_case_numbers": list(legal.get("external_case_numbers") or [])},
        "attachments": [], "attachment_scope": "NOT_DECLARED",
        "index_generation": scope["index_generation"], "materials": material_scope,
        "material_restrictions": context.get("material_restrictions") or [],
        "procedure_sources": context.get("procedure_sources") or [],
        "rule_version": RULE_VERSION, "type_rule_version": TYPE_RULE_VERSION,
        "profile_version": PROFILE_VERSION, "prompt_version": None,
    }


def paragraph_kind(block, region):
    if block["limitations"]:
        return "UNRESOLVED"
    text = block["text"].strip()
    if not text or all(category(char).startswith("P") for char in text):
        return "CONTEXT"
    if text in BOILERPLATE:
        return "CONTEXT"
    if title_subtype(text) or confirmed_skip(block):
        return "STRUCTURE"
    if block["kind"] == "metadata" and not re.search(r"否认|冒用|无权代理|资格争议|请求|未收到|未支付", text):
        return "STRUCTURE"
    if block["kind"] == "heading" and not critical(block):
        return "UNRESOLVED"
    if region["extraction_mode"] == "CONSERVATIVE":
        explicit = (re.match(r"^\s*(?:[一二三四五六七八九十\d]+[、．.]\s*)?(?:判令|请求|诉请)", text)
                    or LAW.search(text) or any(pattern.search(text) for _, pattern in EVENT_PATTERNS)
                    or AMOUNT.search(text) and re.search(r"合计|共计|尚欠|余额|暂计|折算", text))
        if not explicit:
            return "UNRESOLVED"
    return "SUBSTANTIVE" if critical(block) or region["extraction_mode"] == "PROFILE" else "UNRESOLVED"


def block_offsets(block, start):
    points = {0, len(block["text"]), block["content_start"]}
    points.update(value for segment in block["segments"] for value in (segment["start"], segment["end"]))
    offsets, previous, end = {}, 0, start
    for point in sorted(points):
        end += utf16_size(block["text"][previous:point])
        offsets[point], previous = end, point
    return offsets


def dispositions(block, region, offsets, blocked):
    text = block["text"]
    kind = "UNRESOLVED" if blocked else paragraph_kind(block, region)
    prefix = 0 if blocked or block["limitations"] else block["content_start"]
    if prefix and not SECTION.match(text):
        prefix = 0
    ranges = []
    def add(left, right, disposition):
        if left < right:
            ranges.append({"start": offsets[left], "end": offsets[right],
                           "disposition": disposition})
    offset = 0
    for segment in block["segments"]:
        left, right = segment["start"], segment["end"]
        add(offset, left, "CONTEXT")
        split = min(right, max(left, prefix))
        add(left, split, "STRUCTURE")
        add(split, right, kind)
        offset = right
    add(offset, len(text), "CONTEXT")
    if not ranges or ranges[0]["start"] != offsets[0] or ranges[-1]["end"] != offsets[len(text)]:
        raise ValueError("文书拆解原文范围未完整登记。")
    if any(left["end"] != right["start"] for left, right in zip(ranges, ranges[1:])):
        raise ValueError("文书拆解范围重叠或遗漏。")
    return ranges


def source_blocks(report, classification, blocked, included_kinds):
    regions = {key: region for region in classification["regions"] for key in region["block_ids"]}
    records, separators = [], []
    start = 0
    for index, block in enumerate(report["blocks"]):
        text = block["text"]
        region = regions[block["id"]]
        offsets = block_offsets(block, start)
        end = offsets[len(text)]
        locations = []
        for segment in block["segments"]:
            position = {key: value for key, value in segment.items() if key not in {"start", "end"}}
            locations.append({"position": position,
                              "start": offsets[segment["start"]], "end": offsets[segment["end"]]})
        row = {
            "block_id": block["id"], "region_id": region["region_id"],
            "origin": "WORKING_DOCUMENT",
            "kind": block["kind"], "section": block["section"], "snapshot_anchor": {"start": start, "end": end},
            "text_sha256": sha256(text.encode("utf-8")).hexdigest(),
            "locations": locations, "quality": "LIMITED" if block["limitations"] else "READABLE",
            "limitations": block["limitations"], "in_scope": included_kinds is None or block["kind"] in included_kinds,
            "dispositions": dispositions(block, region, offsets, blocked),
        }
        if not blocked:
            row["text"] = text
        if block.get("list"):
            row["list"] = block["list"]
        if block.get("table_headers"):
            row["table_headers"] = block["table_headers"]
        records.append(row)
        if index + 1 < len(report["blocks"]):
            separators.append({"start": end, "end": end + 1, "disposition": "CONTEXT"})
        start = end + 1
    return records, separators


def structure_records(report, blocks):
    # DOCX 的正文位置和分页提示分别保存，暂不推断物理页。
    indexed = {}
    for block, source in zip(report["blocks"], blocks):
        for segment, location in zip(block["segments"], source["locations"]):
            key = tuple(sorted(location["position"].items()))
            indexed[key] = (block, segment, location)
    result = []
    for index, entry in enumerate(report.get("structure_inventory", []), 1):
        row = {**entry, "structure_id": f"s{index}", "disposition": "UNRESOLVED" if entry.get("limitations") else "STRUCTURE"}
        if entry["kind"] == "page_break":
            match = indexed.get(tuple(sorted(entry["position"].items())))
            if match:
                block, segment, location = match
                if 0 <= entry["offset"] <= segment["end"] - segment["start"]:
                    row["snapshot_offset"] = location["start"] + utf16_size(
                        block["text"][segment["start"]:segment["start"] + entry["offset"]])
        result.append(row)
    for part in report.get("coverage_parts", []):
        result.append({"structure_id": f"s{len(result) + 1}", "kind": "unread_part", "position": {"part": part},
                       "disposition": "UNRESOLVED", "limitations": ["未提取独立文档部件"]})
    return result


def argument_units(report, blocks):
    units = []
    for raw, block in zip(report["blocks"], blocks):
        if not any(span["disposition"] in {"SUBSTANTIVE", "UNRESOLVED"} for span in block["dispositions"]):
            continue
        text = raw["text"]
        start = block["snapshot_anchor"]["start"]
        boundaries = [0]
        if "row" not in raw["segments"][0]:
            sentences = 0
            for match in re.finditer(r"[。！？；\n]+", text):
                sentences += 1
                if match.end() == len(text):
                    break
                transition = re.match(r"\s*(?:其次|另外|反之|综上|再次|然而)", text[match.end():])
                if sentences >= 6 or (sentences >= 2 and transition) or match.end() - boundaries[-1] >= 4000:
                    boundaries.append(match.end())
                    sentences = 0
        boundaries.append(len(text))
        offset = start
        for index, (left, right) in enumerate(zip(boundaries, boundaries[1:]), 1):
            end = offset + utf16_size(text[left:right])
            units.append({"unit_id": f"{block['block_id']}.u{index}", "block_id": block["block_id"],
                          "region_id": block["region_id"], "start": offset, "end": end,
                          "in_scope": block["in_scope"], "quality": block["quality"]})
            offset = end
    for index, unit in enumerate(units):
        if index and units[index - 1]["region_id"] == unit["region_id"]:
            unit["previous_unit_id"] = units[index - 1]["unit_id"]
        if index + 1 < len(units) and units[index + 1]["region_id"] == unit["region_id"]:
            unit["next_unit_id"] = units[index + 1]["unit_id"]
    return units


def build_decomposition(report, scope, snapshot, procedure, documents, *, context=None, upstream=None,
                        scope_mode="full", included_kinds=None, blocked_reason=None):
    identity = input_identity(report, scope, snapshot, procedure, documents, context, upstream, scope_mode)
    if (context or {}).get("harness_discoveries"):
        identity["harness_discoveries"] = context["harness_discoveries"]
    attachments, attachment_blocks, attachment_limitations = attachment_inventory(context, documents)
    if attachments:
        identity.update(attachments=attachments, attachment_scope="DECLARED")
    classification = classify_document(report, filename=identity["filename"], import_type=identity["import_type"],
                                       confirmed_type=identity["confirmed_type"], stage=identity["stage"])
    blocks, separators = source_blocks(report, classification, blocked_reason, included_kinds)
    structures = structure_records(report, blocks)
    units = argument_units(report, blocks)
    limitations = report["limitations"] + [{"part": part, "reason": "未提取独立文档部件"}
                                           for part in report.get("coverage_parts", [])]
    coverage = {
        "block_count": len(blocks), "structure_count": len(structures), "unit_count": len(units), "separators": separators,
        "limitations": limitations, "attachment_limitations": attachment_limitations, "unresolved_block_ids": [
            row["block_id"] for row in blocks if not row["in_scope"]
            or any(span["disposition"] == "UNRESOLVED" for span in row["dispositions"])],
        "blocked_reason": blocked_reason,
    }
    plan = {"schema_version": 1, "snapshot": snapshot, "input_identity": identity, "run_key": fingerprint(identity),
            "rule_version": RULE_VERSION, "classification": classification["confidence"],
            "regions": classification["regions"], "blocks": blocks, "structure": structures, "argument_units": units,
            "attachment_blocks": attachment_blocks,
            "coverage": coverage, "checks": [], "groups": [], "relations": [], "source_requirements": [],
            "missing_fields": [], "review": {"state": "UNAVAILABLE" if blocked_reason else "AWAITING_EXTRACTION",
                                             "released_check_ids": []}, "dispatch_mapping": []}
    return {**plan, "plan_digest": fingerprint(plan)}


def rebind_decomposition(plan, previous, snapshot, scope):
    identity = plan["input_identity"]
    if (plan["schema_version"] != 1 or plan["snapshot"] != previous or plan["run_key"] != fingerprint(identity)
            or plan["plan_digest"] != fingerprint({key: value for key, value in plan.items() if key != "plan_digest"})
            or identity["case_id"] != scope["case_id"] or identity["index_generation"] != scope["index_generation"]
            or identity["snapshot_id"] != previous["snapshot_id"]
            or identity["authority_document_version"] != snapshot["document_version"]):
        raise ValueError("文书拆解准备产物与当前稿件或索引不符。")
    review = plan["review"]
    if "association" in plan:
        from .decomposition_association import validate_association_binding

        validate_association_binding(plan, {**scope, "snapshot_id": previous["snapshot_id"]})
    if identity.get("review_rule_version") and (review.get("released_check_ids") or any(row.get("state") == "VERIFIED" for row in plan["checks"])):
        from .decomposition_claims import claim_source_blocks
        from .decomposition_review_rules import source_index, validate_anchor

        released = review["released_check_ids"]
        verified = [row for row in plan["checks"] if row["state"] == "VERIFIED"]
        if (review.get("bound_snapshot") != previous or review.get("bound_run_key") != plan["run_key"] or
                review["state"] not in {"VERIFIED", "PARTIAL"} or len(set(released)) != len(released) or
                set(released) != {row["check_id"] for row in verified} or plan["dispatch_mapping"] and "association" not in plan):
            raise ValueError("文书拆解放行清单与原准备快照不一致。")
        blocks, regions = claim_source_blocks(plan)
        indexed = source_index(blocks)
        for row in verified:
            if row["element_type"] not in regions[row["region_id"]]["allowed_elements"] or not row["anchors"]:
                raise ValueError("文书拆解放行事项超出原文类型范围。")
            for source in row["anchors"]:
                validate_anchor(source, indexed, allowed_region=row["region_id"], element=row["element_type"])
    identity = {**identity, "snapshot_id": snapshot["snapshot_id"], "save_revision": save_revision(snapshot["snapshot_id"])}
    rebound = {**{key: value for key, value in plan.items() if key != "plan_digest"},
               "snapshot": snapshot, "input_identity": identity, "run_key": fingerprint(identity)}
    if identity.get("review_rule_version") and "bound_snapshot" in review:
        rebound["review"] = {**review, "bound_snapshot": snapshot, "bound_run_key": rebound["run_key"]}
    if "association" in plan:
        from .decomposition_association import rebind_association

        rebound["association"] = rebind_association(plan, rebound, scope)
    return {**rebound, "plan_digest": fingerprint(rebound)}
