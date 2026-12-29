"""D5 独立复核、局部重拆与候选放行，仅作用于内部文书拆解产物。"""

import json
import re
from collections import defaultdict
from copy import deepcopy

from .decomposition import fingerprint
from .decomposition_claims import (CASE, LAW, EXTRACTION_INSTRUCTIONS, RULE_VERSION as CLAIM_RULE_VERSION, PROMPT_VERSION as CLAIM_PROMPT_VERSION, anchor, claim_source_blocks,
                                   clauses, extraction_inputs, local_candidates, model_batches, model_failure_reason, read_model_candidates, table_columns)
from .claim_batches import TRANSIENT_FAILURES, PriorBatchUnresolved, checkpoint_key, evaluate_batch, execute_batches
from .decomposition_normalization import FIELD_RULES, anchor_key, competing_anchor_overlap, contains, fields_for, normalize_claims, occurrence_key, overlaps, semantic_key, stable_id, text_key, values
from .decomposition_review_rules import (SEMANTIC_FIELDS, canonical_row, check_signature, mechanical_inventory, original_semantics_supported,
                                         source_index, validate_structure)


REVIEW_RULE_VERSION = "decomposition-review-v1.26"
REVIEW_PROMPT_VERSION = "qwen-independent-review-v23"
REPAIR_PROMPT_VERSION = "qwen-local-repair-v25"
REVIEW_INSTRUCTIONS = ("你是独立的第二轮文书拆解复核人员。仅依据给定原文及区域规则重新列出完整的核验事项；"
                       "不要推测首轮结果，也不要评价证据能否证明事实。必须检查拆分、归并、角色、转述、否定、条件及引用。"
                       "每个语义事项均须分别给出可回切的 polarity、modality 两条属性，存在明确回应时给出 stance，仅有明确的转述来源时给出 speaker。"
                       "逐项填写必要 source_kinds（含 DOCUMENT）、关系及无法确定的范围。"
                       "输入有 field_rules 时，完整检查可见范围中这些字段，无法确定时保留 unresolved；不得宣称法定适用性。\n"
                       + EXTRACTION_INSTRUCTIONS.replace("第一轮主张抽取", "独立复核") +
                       "\n在顶层 JSON 额外输出 field_observations 数组，每条含 region_id、rule_id、state（PRESENT/ABSENT/UNCERTAIN）和 input_ids（本批实际检查范围）。"
                       "仅填写输入 field_rules 明确列出的 rule_id。若本批没有字段规则，field_observations 必须为空数组；不要填写 N/A 等占位规则。"
                       "ABSENT 仅指实际读取范围中未见内容，不能跨未读范围；判断不清用 UNCERTAIN。")
REPAIR_INSTRUCTIONS = ("你负责局部重读并重新拆解文书。根据受影响原文独立重新列出该范围的全部事项，逐项检查所列问题。"
                       "修复遗漏、过拆、归属、否定、条件、数值、定位及关系；原文没有内容时不得补写。"
                       "issues 中若有 input_id 对应的 boundary_groups，每组是本块出现过宽边界时从受管原文机械切出的多个逐字片段。"
                       "boundary_candidates 是同一原文中待复核范围内由程序先行定位的完整候选片段，未附语义结论。逐一独立判断是否有完整且独立的查证事项；有则尽量按该逐字边界输出，需补必要限定或拆合时改用完整原文，不成立则省略或标记 unresolved。"
                       "semantic_hints 是本次局部重读中由原文显式规则产生的类型待核建议，不是首轮模型的结果。逐一独立核对 quote 是否构成完整事项，独立判断 suggested_element 是否正确，确认时输出该逐字范围的真实类型、属性及来源，类型不准则按原文纠正，无法确认仍输出 unresolved。不可照搬建议或自行添加文中没有的内容。"
                       "如果 issues 列出 verification_targets，请逐项独立判定并在 target_reviews 中按 target_id 各登记一次 decision 和 reason。完整、正确、可独立查证的事项返回 CONFIRMED 和 COMPLETE_ASSERTION，并在 checks 写入完全相同的逐字锚点和真实类型、必要属性及来源；原文边界或类型要修正时返回 CORRECTED 和 INCOMPLETE_SCOPE 或 WRONG_CATEGORY，并写入修正后的原文 checks；仅为上下文、重复或非独立事项时返回 NOT_INDEPENDENT 和 CONTEXT_ONLY 或 DUPLICATE_OCCURRENCE；语义或来源不确定时返回 UNCERTAIN 和 SEMANTIC_CONFLICT、INSUFFICIENT_SOURCE 或 OTHER，并登记原文 unresolved。"
                       "请逐一判断组内片段是否各自能独立核验；若是设备清单与另列总价等独立事实，必须分别生成 checks 并完整给出属性和来源。"
                       "当 issues 给出 review_spans 时，只重新检查与这些逐字范围相交的事项。可读取范围周围的完整句子以保留归属、否定和条件，不能对其余上下文生成新的核验事项。"
                       "同时重新检查本批全部原文和必要限定；机械片段仅提示需要检查的分隔位置，无法确认语义或边界时保留 unresolved。"
                       "对无法解决的范围明确输出 unresolved；不能直接照搬问题清单中的描述。语义属性、来源和定位要求与独立复核相同。\n" + REVIEW_INSTRUCTIONS)
MAX_REPAIRS = 2


def clean_plan(structure, identity=None):
    value = deepcopy({key: item for key, item in structure.items() if key != "plan_digest"})
    if identity is not None:
        value.update(input_identity=identity, run_key=fingerprint(identity))
    for key in ("checks", "groups", "relations", "source_requirements", "missing_fields", "dispatch_mapping"):
        value[key] = []
    value["review"] = {"state": "AWAITING_REVIEW", "released_check_ids": []}
    return value


def normalized(structure, identity, rows, gaps, blocks):
    plan = clean_plan(structure, identity)
    raw = deepcopy(rows)
    for row in raw:
        row.update(group_ids=[], relations=[], source_requirements=[])
    normalize_claims(plan, raw, deepcopy(gaps), blocks)
    return plan


def range_record(source, reason):
    return {**{k: source[k] for k in ("origin", "block_id", "start", "end")},
            **{k: source[k] for k in ("attachment_id", "attachment_region_id") if k in source}, "reason": reason}


def key_blocks(row):
    return {anchor_key(a)[:3] for a in row["anchors"]}


def key_overlap(left, right):
    return left["region_id"] == right["region_id"] and left["element_type"] == right["element_type"] and any(
        competing_anchor_overlap(left, right, a, b) for a in left["anchors"] for b in right["anchors"])


def gap_overlap(row, gaps):
    return any(overlaps(a, gap) for a in row["anchors"] for gap in gaps
               if all(k in gap for k in ("origin", "block_id", "start", "end"))
               and gap.get("element_type", row["element_type"]) == row["element_type"])


def connector_gap(gap, selected, verified, indexed):
    block = indexed.get(anchor_key(gap)[:3])
    if not block:
        return False
    offset = block["snapshot_anchor"]["start"]
    raw = block["text"].encode("utf-16-le")[(gap["start"]-offset)*2:(gap["end"]-offset)*2].decode("utf-16-le").strip()
    if raw not in {"并", "并且", "以及", "及", "和"}:
        return False
    before, after = set(), set()
    for key in verified:
        for a in selected[key]["anchors"]:
            if anchor_key(a)[:3] == anchor_key(gap)[:3]:
                if a["end"] == gap["start"]:
                    before.add(key)
                if a["start"] == gap["end"]:
                    after.add(key)
    return any(left != right for left in before for right in after)


def gap_covered(gap, selected, verified, indexed):
    """以同一原文区连续闭合范围判定问题是否已解决。"""
    end = gap["start"]
    spans = sorted((max(gap["start"], a["start"]), min(gap["end"], a["end"]))
                   for key in verified for a in selected[key]["anchors"] if overlaps(a, gap))
    for left, right in spans:
        if left > end:
            break
        end = max(end, right)
    return end >= gap["end"] or connector_gap(gap, selected, verified, indexed)


def review_inputs(structure, blocks, regions):
    inputs = list(extraction_inputs(blocks, regions, structure["argument_units"]))
    for item, _, _ in inputs:
        region = regions[item["region_id"]]
        item["field_rules"] = [{"rule_id": f"product-{code}", "field": field, "expected_location": position}
                               for code, field, _, _, position in FIELD_RULES.get(region["profile_key"], ())]
    for (left, _, _), (right, _, _) in zip(inputs, inputs[1:]):
        if left["region_id"] == right["region_id"]:
            left["next_input_id"], right["previous_input_id"] = right["id"], left["id"]
    return inputs


def check_target_reviews(response, batch, issues, candidates):
    from harness.evidence_harness.runtime.skill_runtime import invoke_skill
    return invoke_skill("F9", "targets", response, batch, issues, candidates)


def run_model(inputs, regions, invoke, *, marker=None, progress=None, issues=None, attempt=None):
    rows, gaps, calls, field_observations = [], [], [], []
    stage = "decomposition_review" if attempt is None else f"decomposition_repair_{attempt}"
    version = REVIEW_PROMPT_VERSION if attempt is None else REPAIR_PROMPT_VERSION
    phase = f"{stage}:{REVIEW_RULE_VERSION}:{version}"
    def execute(batch, allow_provider):
        data = [{key: value for key, value in item.items() if key != "repair_focus"} for item, _, _ in batch]
        ranges = [range_record(anchor(block, start, start + len(item["text"])), "MODEL_REVIEW_INPUT") for item, block, start in batch]
        call = {"input_ids": [item["id"] for item in data], "ranges": ranges}
        if attempt is not None:
            call["attempt"] = attempt
        try:
            if invoke is None:
                call.update(state="UNRESOLVED", reason="MODEL_REVIEW_UNAVAILABLE")
                return [], [{**r, "reason": call["reason"]} for r in ranges], call, []
            local_issues = None if issues is None else [issue for issue in issues if any(
                issue["input_id"] == item["id"] for item in data)]
            payload = {"blocks": data, "issues": local_issues}
            call.update(checkpoint_key(marker, phase, payload))
            def validate(response):
                if not isinstance(response, dict):
                    raise ValueError("Invalid model review response")
                fields = usable_field_observations(response, data)
                excluded_fields = {"field_observations"}
                if any(issue.get("verification_targets") for issue in local_issues or []):
                    excluded_fields.add("target_reviews")
                candidates, unresolved = read_model_candidates({key: value for key, value in response.items() if key not in excluded_fields}, batch, regions)
                target_reviews, unconfirmed = (check_target_reviews(response, batch, local_issues, candidates)
                                                if "target_reviews" in excluded_fields else ([], set()))
                scoped = [span for item, _, _ in batch for span in item.get("repair_focus", [])]
                candidates = [row for row in candidates if check_signature(row) not in unconfirmed
                              and (not scoped or any(overlaps(source, focus) for source in row["anchors"] for focus in scoped))]
                return candidates, unresolved, fields, target_reviews
            candidates, unresolved, fields, target_reviews = evaluate_batch(marker, phase,
                payload, lambda: invoke(data) if local_issues is None else invoke(data, local_issues),
                validate, allow_provider)
            call.update(state="CANDIDATE", candidate_count=len(candidates))
            if target_reviews:
                call["target_reviews"] = target_reviews
            return candidates, unresolved, call, fields
        except (ValueError, TypeError, KeyError, OSError, RecursionError) as error:
            call.update(state="UNRESOLVED", reason=model_failure_reason(error))
            if isinstance(error, PriorBatchUnresolved):
                call["reused_unresolved"] = True
            return [], [{**r, "reason": call["reason"]} for r in ranges], call, []
    for candidates, unresolved, call, fields in execute_batches(model_batches(inputs, marker, repair=attempt is not None, phase=phase), execute, marker,
                                                                 progress=progress if invoke is not None else None, stage=stage):
        rows.extend(candidates)
        gaps.extend(unresolved)
        calls.append(call)
        field_observations.extend(fields)
    return rows, gaps, calls, field_observations


def failed_input_ids(calls):
    return {key for call in calls if call.get("reason") in TRANSIENT_FAILURES for key in call["input_ids"]}


def repair_ranges(selected, verified, gaps, indexed):
    return [a for key, row in selected.items() if key not in verified for a in row["anchors"]] + [
        gap for gap in gaps if all(k in gap for k in ("origin", "block_id", "start", "end"))
        and not gap_covered(gap, selected, verified, indexed)]


def merged_intervals(intervals):
    from importlib import import_module
    return import_module("harness.evidence_harness.skills.harness-semantic-assessment.scripts.focus").merged_intervals(intervals)


def focused_repair_inputs(targets, pending):
    from harness.evidence_harness.runtime.skill_runtime import invoke_skill
    yield from invoke_skill("F7", "focus", targets, pending)


def repair_issues(targets, boundary_ranges, regions, blocks, pending_ranges=(), review_candidates=()):
    """从待核原文定位边界建议和本批可以逐项判断的复核目标。"""
    headers = [block for block in blocks if block["kind"] == "table_header"]
    indexed = source_index(blocks)
    issues = []
    for item, block, start in targets:
        issue = {"block_id": block["block_id"], "input_id": item["id"], "reason": "LOCAL_REVIEW_DIFFERENCE_OR_UNRESOLVED"}
        source = anchor(block, start, start + len(item["text"]))
        if item.get("repair_focus"):
            issue["review_spans"] = [span["quote"] for span in item["repair_focus"]]
            issue["review_offsets"] = [[span["start"] - source["start"], span["end"] - source["start"]]
                                       for span in item["repair_focus"]]
        verification = []
        for row in review_candidates:
            if row["region_id"] != item["region_id"] or not all(contains(source, a) and item["text"].count(a["quote"]) == 1 for a in row["anchors"]):
                continue
            row = {**row, "state": "CANDIDATE"}
            if not original_semantics_supported(row, indexed, regions):
                continue
            verification.append({"target_id": stable_id("repair-target", check_signature(row)), "element_type": row["element_type"],
                                 "anchors": [{"id": item["id"], "quote": a["quote"]} for a in row["anchors"]]})
            if len(verification) == 8:
                break
        if verification:
            issue["verification_targets"] = verification
        conflicts = [span for span in boundary_ranges if contains(source, span)]
        pending = [span for span in pending_ranges if overlaps(source, span)]
        if conflicts or pending:
            candidates = local_candidates(block, regions[item["region_id"]], table_columns=table_columns(block, headers))
            hints = []
            semantic_hints = []
            for row in candidates:
                if len(row["anchors"]) != 1 or row.get("continuation"):
                    continue
                part = row["anchors"][0]
                if (not contains(source, part) or item["text"].count(part["quote"]) != 1
                        or not any(overlaps(part, span) for span in pending)):
                    continue
                if original_semantics_supported({**row, "fields": fields_for(row)}, indexed, regions):
                    if part["quote"] not in hints:
                        hints.append(part["quote"])
                    hint = {"quote": part["quote"], "suggested_element": row["element_type"]}
                    if hint not in semantic_hints:
                        semantic_hints.append(hint)
            if hints:
                issue["boundary_candidates"] = hints
                issue["semantic_hints"] = semantic_hints
            exact = {anchor_key(row["anchors"][0]): row["anchors"][0] for row in candidates
                     if row["element_type"] == "E-FACT" and len(row["anchors"]) == 1 and not row.get("continuation")
                     and contains(source, row["anchors"][0]) and item["text"].count(row["anchors"][0]["quote"]) == 1}
            parts = sorted(exact.values(), key=lambda a: a["start"])
            groups = []
            for span in conflicts:
                matching = [part for part in parts if contains(span, part)]
                if len(matching) < 2 or any(a["end"] > b["start"] for a, b in zip(matching, matching[1:])):
                    continue
                quotes = [part["quote"] for part in matching]
                if quotes not in groups:
                    groups.append(quotes)
            if groups:
                issue.update(reason="LOCAL_REVIEW_BOUNDARY_DIFFERENCE", boundary_groups=groups)
        issues.append(issue)
    return issues


def read_field_observations(response, data):
    if not isinstance(response, dict) or not isinstance(response.get("field_observations", []), list):
        raise ValueError("MODEL_FIELD_OBSERVATIONS_INVALID")
    by_id = {item["id"]: item for item in data}
    result, seen = [], set()
    for item in response.get("field_observations", []):
        if not isinstance(item, dict) or set(item) != {"region_id", "rule_id", "state", "input_ids"} or item["state"] not in {"PRESENT", "ABSENT", "UNCERTAIN"}:
            raise ValueError("MODEL_FIELD_OBSERVATIONS_INVALID")
        ids = item["input_ids"]
        if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids):
            raise ValueError("MODEL_FIELD_SCOPE_INVALID")
        sources = [by_id[bid] for bid in ids]
        if any(source["region_id"] != item["region_id"] for source in sources):
            raise ValueError("MODEL_FIELD_SCOPE_INVALID")
        # 该范围没有配置字段规则时，模型的占位观察不能形成字段存在或缺项依据。
        if all(not source["field_rules"] for source in sources):
            continue
        for bid, source in zip(ids, sources):
            key = (bid, item["rule_id"])
            if item["rule_id"] not in {rule["rule_id"] for rule in source["field_rules"]} or key in seen:
                raise ValueError("MODEL_FIELD_SCOPE_INVALID")
            seen.add(key)
        result.append(dict(item))
    return result


def usable_field_observations(response, data):
    """错误的附加产品字段观察不应使已定位的独立主张整批失效。"""
    try:
        return read_field_observations(response, data)
    except (TypeError, KeyError, ValueError):
        pass
    if not isinstance(response, dict) or not isinstance(response.get("field_observations"), list):
        return []
    observations = {}
    for item in response["field_observations"]:
        try:
            valid = read_field_observations({"field_observations": [item]}, data)
        except (TypeError, KeyError, ValueError):
            continue
        for row in valid:
            for bid in row["input_ids"]:
                key = (row["region_id"], row["rule_id"], bid)
                prior = observations.get(key)
                observations[key] = row["state"] if prior in {None, row["state"]} else "UNCERTAIN"
    return [{"region_id": region, "rule_id": rule, "state": state, "input_ids": [bid]}
            for (region, rule, bid), state in observations.items()]


def first_pass_identity_ok(structure, first):
    try:
        validate_structure(first)
        expected = dict(first["input_identity"])
        if expected.get("claim_rule_version") != CLAIM_RULE_VERSION or expected.get("prompt_version") != CLAIM_PROMPT_VERSION:
            return False
        expected.pop("claim_rule_version", None)
        expected["prompt_version"] = structure["input_identity"]["prompt_version"]
        return (expected == structure["input_identity"] and first["snapshot"] == structure["snapshot"] and
                all(first[k] == structure[k] for k in ("blocks", "regions", "attachment_blocks", "structure", "argument_units")) and
                all(first["coverage"][k] == structure["coverage"][k] for k in ("limitations", "attachment_limitations", "separators", "blocked_reason")) and
                all(isinstance(first[k], list) for k in ("checks", "groups", "relations", "source_requirements", "missing_fields")) and
                isinstance(first["coverage"].get("claim_ranges"), list) and isinstance(first["review"].get("unresolved_ranges"), list) and
                isinstance(first["extraction"], dict) and first["review"]["state"] == "AWAITING_REVIEW" and
                not first["review"]["released_check_ids"] and not first["dispatch_mapping"])
    except (ValueError, KeyError, TypeError, RecursionError):
        return False


def audit_item(row):
    if not isinstance(row, dict):
        return {"state": "INVALID", "reason": "INVALID_CHECK_STRUCTURE"}
    return {k: deepcopy(row[k]) for k in ("check_id", "element_type", "region_id", "statement", "anchors", "fields",
                                         *SEMANTIC_FIELDS, "state", "methods", "model_annotations", "model_source_suggestions",
                                         "model_relation_hints", "group_ids", "relations", "source_requirements") if k in row}


def inventory_audit(plan, ref, calls=None):
    return {"ref": ref, "checks": [audit_item(row) for row in plan["checks"]],
            "groups": deepcopy(plan["groups"]), "relations": deepcopy(plan["relations"]),
            "source_requirements": deepcopy(plan["source_requirements"]), "missing_fields": deepcopy(plan["missing_fields"]),
            "unresolved_ranges": deepcopy(plan["review"].get("unresolved_ranges", [])), **({"calls": calls} if calls is not None else {})}


def validate_inventory(plan, indexed, regions):
    valid, invalid, seen = {}, [], set()
    for row in plan["checks"]:
        try:
            normalized_row, problems = canonical_row(plan, row, indexed, regions)
            key = check_signature(normalized_row)
            if key in seen:
                problems.append("DUPLICATE_CHECK")
            seen.add(key)
            if problems:
                invalid.append({"check_id": row.get("check_id"), "key": key, "row": normalized_row,
                                "reasons": sorted(set(problems))})
            else:
                valid[key] = normalized_row
        except (ValueError, TypeError, KeyError, IndexError) as error:
            # 错定位仅保留错误项标识及程序错误类别，不能进入最终原文锚点。
            invalid.append({"check_id": row.get("check_id") if isinstance(row, dict) else None,
                            "reasons": ["INVALID_CHECK_OR_ANCHOR"], "detail": str(error) if isinstance(error, ValueError) else "INVALID_CHECK_STRUCTURE"})
    return valid, invalid


def source_kinds(plan, row):
    return {req["source_kind"] for req in plan["source_requirements"] if req["check_id"] == row["check_id"] and req["required"]}


def required_annotations(row):
    required = {"polarity", "modality"}
    if row["stance"] != "UNKNOWN":
        required.add("stance")
    if row["speaker_basis"] == "REPORTED":
        required.add("speaker")
    return required


def semantic_evidence(plan, row, gaps, indexed, regions):
    if not original_semantics_supported(row, indexed, regions) or gap_overlap(row, gaps):
        return False
    annotations = {annotation["field"]: annotation["value"] for annotation in row.get("model_annotations", [])}
    required = required_annotations(row)
    if not required <= annotations.keys() or any(annotations[k] != row[k] for k in required):
        return False
    return source_kinds(plan, row) <= set(row.get("model_source_suggestions", []))


def graph_difference(first, expected):
    keys = ("groups", "relations", "source_requirements")
    return [name for name in keys if first.get(name) != expected.get(name)]


def validate_first_coverage(first, indexed):
    """首轮覆盖只作诊断输入，所有引用和区间须属于受管原文，错误范围由 D5 重建。"""
    checked = defaultdict(list)
    valid = True
    ids = {row.get("check_id") for row in first["checks"] if isinstance(row, dict)}
    for span in first["coverage"].get("claim_ranges", []):
        try:
            key = anchor_key(span)[:3]
            block = indexed[key]
            if (span["disposition"] not in {"CANDIDATE", "CONTEXT", "STRUCTURE", "UNRESOLVED"} or
                    type(span["start"]) is not int or type(span["end"]) is not int or
                    not block["snapshot_anchor"]["start"] <= span["start"] < span["end"] <= block["snapshot_anchor"]["end"] or
                    not set(span.get("check_ids", [])) <= ids):
                valid = False
            checked[key].append(span)
        except (KeyError, TypeError, ValueError):
            valid = False
    for key, block in indexed.items():
        spans = sorted(checked[key], key=lambda row: row["start"])
        if (not spans or spans[0]["start"] != block["snapshot_anchor"]["start"] or spans[-1]["end"] != block["snapshot_anchor"]["end"] or
                any(a["end"] != b["start"] for a, b in zip(spans, spans[1:]))):
            valid = False
    safe_gaps = []
    for gap in first["review"].get("unresolved_ranges", []):
        try:
            block = indexed.get(anchor_key(gap)[:3])
            if not block and gap.get("origin") == "ATTACHMENT":
                # 未映射附件由可信原始附件清单再次登记。
                continue
            if not block or type(gap["start"]) is not int or type(gap["end"]) is not int or not block["snapshot_anchor"]["start"] <= gap["start"] <= gap["end"] <= block["snapshot_anchor"]["end"]:
                raise ValueError
            offset = block["snapshot_anchor"]["start"]
            quote = block["text"].encode("utf-16-le")[(gap["start"]-offset)*2:(gap["end"]-offset)*2].decode("utf-16-le")
            if "quote" in gap and gap["quote"] != quote:
                raise ValueError
            safe_gaps.append(gap)
        except (KeyError, TypeError, ValueError, UnicodeError):
            valid = False
    return safe_gaps, valid


def compare_inventories(first, independent, invalid, mechanical, first_gaps, independent_gaps, graph_errors):
    differences, affected = [], set()
    def add(kind, rows, **detail):
        anchors = [range_record(a, kind) for row in rows for a in row["anchors"]]
        item = {"difference_id": stable_id("difference", [kind, anchors, detail]), "kind": kind, "ranges": anchors,
                "state": "UNRESOLVED", **detail}
        differences.append(item)
        for row in rows:
            affected.update(key_blocks(row))
    for key, row in first.items():
        if key not in independent:
            matches = [other for other in independent.values() if key_overlap(row, other)]
            add("BOUNDARY_OR_MERGE_DIFFERENCE" if matches else "INDEPENDENT_ITEM_NOT_FOUND", [row, *matches], first_check_id=row["check_id"])
    for key, row in independent.items():
        if key not in first:
            add("MISSING_FIRST_PASS_ITEM", [row], independent_check_id=row["check_id"])
    for item in invalid:
        rows = [item["row"]] if "row" in item else []
        add("INVALID_FIRST_PASS_ITEM", rows, first_check_id=item["check_id"], reasons=item["reasons"],
            **({"detail": item["detail"]} if "detail" in item else {}))
    if graph_errors:
        add("GRAPH_INTEGRITY_DIFFERENCE", [], objects=graph_errors)
    seen_gaps = set()
    for gap in first_gaps + independent_gaps:
        if all(k in gap for k in ("origin", "block_id", "start", "end")):
            # 明确剩余语义范围也必须进入局部重读计划。
            affected.add(anchor_key(gap)[:3])
            signature = (*anchor_key(gap), gap.get("reason"))
            if signature not in seen_gaps:
                seen_gaps.add(signature)
                differences.append({"difference_id": stable_id("difference", ["COVERAGE_GAP", signature]),
                                    "kind": "COVERAGE_GAP", "ranges": [range_record(gap, gap.get("reason", "COVERAGE_GAP"))],
                                    "state": "UNRESOLVED"})
    if any("row" not in item for item in invalid):
        # 锚点无法定位时，独立清单的所有可定位事项仍需逐项比对。
        for row in independent.values():
            if check_signature(row) not in first:
                affected.update(key_blocks(row))
    return differences, affected


def choose_candidates(first, corrected, mechanical, independent, observations, prior_verified=None):
    """以独立机械证据或至少两次可对照抽取加原文校验作为放行候选证据。"""
    all_rows = dict(first)
    all_rows.update({key: row for key, row in corrected.items() if key not in all_rows})
    all_rows.update(independent)
    all_rows.update(mechanical)
    prior_verified = prior_verified or {}
    all_rows.update({key:row for key,row in prior_verified.items() if key not in mechanical})
    seen = defaultdict(set)
    occurrence_evidence = defaultdict(set)

    def repeated_occurrences(row):
        """仅关联完全相同断言的重复原文位置，禁止把不同摘录组成的复合主张当作重复。"""
        statement = text_key(row["statement"])
        if not statement or any(text_key(source["quote"]) != statement for source in row["anchors"]):
            return set()
        return {occurrence_key(source) for source in row["anchors"]}

    def observe_occurrences(row, name):
        for occurrence in repeated_occurrences(row):
            occurrence_evidence[semantic_key(row), occurrence].add(name)

    supported_rows = set(mechanical) | set(prior_verified)
    for key, row in first.items():
        if row["state"] == "CANDIDATE":
            seen[key].add("FIRST")
            observe_occurrences(row, "FIRST")
    for row in mechanical.values():
        observe_occurrences(row, "MECHANICAL")
    for row in prior_verified.values():
        observe_occurrences(row, "PRIOR_VERIFIED")
    for name, observed, supported in observations:
        for key, row in observed.items():
            if key in supported or key not in supported_rows:
                all_rows[key] = row
            if key in supported:
                seen[key].add(name)
                supported_rows.add(key)
                observe_occurrences(row, name)
    verified = {key for key in set(mechanical) | set(prior_verified) if key in all_rows}
    verified.update(key for key in all_rows if len(seen[key]) >= 2 and seen[key] - {"FIRST"})
    for key, row in all_rows.items():
        occurrences = repeated_occurrences(row)
        if occurrences and all(len(occurrence_evidence[semantic_key(row), occurrence]) >= 2 for occurrence in occurrences):
            verified.add(key)
    # 重复主张的某个原文位置先闭合后，只有所有其他位置也闭合才能采用合并项。
    # 已全部闭合的合并项优先，避免同一断言的单个位置与合并位置相互制造冲突。
    occurrences_by_key = {key: repeated_occurrences(all_rows[key]) for key in verified}
    repeated_subsets = {key for key in verified if occurrences_by_key[key] and any(
        occurrences_by_key[key] < occurrences_by_key[other] and semantic_key(all_rows[key]) == semantic_key(all_rows[other])
        for other in verified if other != key)}
    citation_subsets = set()
    for key in verified:
        row = all_rows[key]
        pattern = {"E-LAW": LAW, "E-CASE": CASE}.get(row["element_type"])
        if pattern is None or not all(pattern.fullmatch(source["quote"].strip()) for source in row["anchors"]):
            continue
        if any(other != key and all_rows[other]["element_type"] == row["element_type"]
               and all_rows[other]["region_id"] == row["region_id"]
               and all(any(contains(full, source) for full in all_rows[other]["anchors"]) for source in row["anchors"])
               and any(any(contains(full, source) and anchor_key(full) != anchor_key(source) for full in all_rows[other]["anchors"])
                       for source in row["anchors"]) for other in verified):
            citation_subsets.add(key)
    verified -= repeated_subsets | citation_subsets
    # 同类型边界彼此冲突且均有独立证据时，一并保留待解析，禁止用顺序强行选中一个。
    conflicts = {key for key in verified if any(other != key and key_overlap(all_rows[key], all_rows[other]) for other in verified)}
    verified -= conflicts
    superseded = repeated_subsets | citation_subsets
    for key, row in all_rows.items():
        if key not in verified and key not in conflicts and any(key_overlap(row, all_rows[other]) for other in verified):
            superseded.add(key)
    selected = {key: row for key, row in all_rows.items() if key not in superseded}
    return selected, verified, superseded, conflicts


def relation_dependencies(plan, verified):
    ids = {row["check_id"]: check_signature(row) for row in plan["checks"]}
    dependencies = defaultdict(set)
    for relation in plan["relations"]:
        source, target = ids[relation["source_check_id"]], ids[relation["target_check_id"]]
        if relation["relation_type"] == "DEPENDS_ON":
            dependencies[source].add(target)
        elif relation["relation_type"] == "CALC_INPUT":
            dependencies[target].add(source)
    # 只有前提已经闭合的项可放行，环形依赖无法进入闭合集合。
    ready = {key for key in verified if not dependencies[key]}
    while True:
        new = {key for key in verified - ready if dependencies[key] <= ready}
        if not new:
            return ready
        ready.update(new)


def review_product_fields(plan, indexed, regions, field_observations):
    """独立检查完整可读原文中的显式产品字段，并区分未读、漏拆和适用性待批。"""
    missing, pending = [], []
    unread_attachments = len(plan["attachment_blocks"]) != sum(b["origin"] == "ATTACHMENT" for b in indexed.values())
    for rid, region in regions.items():
        if region["confidence"] != "HIGH":
            continue
        blocks = [b for b in indexed.values() if b["region_id"] == rid]
        checked = [{"origin": b["origin"], "block_id": b["block_id"], **b["snapshot_anchor"],
                    **({"attachment_id": b["attachment_id"], "attachment_region_id": b["attachment_region_id"]} if b["origin"] == "ATTACHMENT" else {})} for b in blocks]
        fully_read = (bool(blocks) and not unread_attachments and not plan["coverage"]["limitations"] and not plan["coverage"]["attachment_limitations"] and
                      all(b["quality"] == "READABLE" and b["in_scope"] for b in blocks))
        for code, field, elements, signal, position in FIELD_RULES.get(region["profile_key"], ()):
            rule = f"product-{code}"
            record = {"rule_id": rule, "rule_version": CLAIM_RULE_VERSION, "review_rule_version": REVIEW_RULE_VERSION, "field": field, "applicability": "CANDIDATE",
                      "scope": rid, "expected_location": position, "checked_ranges": checked}
            checks = [row for row in plan["checks"] if row["region_id"] == rid and row["element_type"] in elements]
            if code == "facts" and region.get("subtype") in {"arbitration_claim", "arbitration_counterclaim"}:
                # 仅识别事实与理由区内的程序陈述，其他位置的期限不代替该字段。
                fact_blocks = {b["block_id"] for b in blocks if b["origin"] == "WORKING_DOCUMENT"
                               and b["kind"] == "fact" and b["section"] in {"事实与理由", "事实及理由", "事实和理由"}}
                checks.extend(row for row in plan["checks"] if row["region_id"] == rid and row["element_type"] == "E-PROC"
                              and all(a["origin"] == "WORKING_DOCUMENT" and a["block_id"] in fact_blocks for a in row["anchors"]))
            had_signal = any(re.search(signal, b["text"]) for b in blocks if b["quality"] == "READABLE" and b["in_scope"])
            if checks or had_signal:
                if elements and not any(row["state"] == "VERIFIED" for row in checks):
                    pending.append({**record, "state": "UNRESOLVED", "reason": "ORIGINAL_FIELD_SIGNAL_REQUIRES_SEMANTIC_REVIEW"})
                continue
            if not fully_read:
                pending.append({**record, "state": "UNRESOLVED", "reason": "FIELD_SCOPE_NOT_FULLY_READ"})
                continue
            contrary = any(item["region_id"] == rid and item["rule_id"] == rule and item["state"] != "ABSENT" for item in field_observations)
            if contrary:
                pending.append({**record, "state": "UNRESOLVED", "reason": "INDEPENDENT_FIELD_OBSERVATION_CONFLICT"})
                continue
            record.update(missing_id=stable_id("missing", [plan["run_key"], rid, rule]), state="CANDIDATE",
                          review_state="ABSENCE_OF_EXPLICIT_FIELD_SIGNAL", requires_professional_confirmation=True,
                          reason="完整可读范围未见明确产品字段信号；专业规则适用性待确认")
            missing.append(record)
    plan["missing_fields"] = missing
    plan["coverage"]["field_review_pending"] = pending


def finalize_states(plan, verified, conflicts, mechanical, indexed, regions, field_observations):
    verified = {check_signature(row) for row in plan["checks"] if check_signature(row) in verified and original_semantics_supported(row, indexed, regions)}
    verified = relation_dependencies(plan, verified)
    by_id = {row["check_id"]: row for row in plan["checks"]}
    released = []
    unresolved = list(plan["review"]["unresolved_ranges"])
    for row in plan["checks"]:
        key = check_signature(row)
        if key in verified and row["state"] == "CANDIDATE":
            row["state"] = "VERIFIED"
            row["review_basis"] = "INDEPENDENT_MECHANICAL" if key in mechanical else "INDEPENDENT_SEMANTIC_AND_ORIGINAL"
            released.append(row["check_id"])
            for field in row["fields"]:
                field["state"] = "VERIFIED"
        else:
            row["state"] = "UNRESOLVED"
            row["reason"] = "AMBIGUOUS_COMPETING_BOUNDARIES" if key in conflicts else "INDEPENDENT_REVIEW_OR_DEPENDENCY_UNRESOLVED"
            unresolved.extend(range_record(a, row["reason"]) for a in row["anchors"])
    released_set = set(released)
    verified_rows = {check_signature(row): row for row in plan["checks"] if row["check_id"] in released_set}
    for span in plan["coverage"]["claim_ranges"]:
        if span["disposition"] == "UNRESOLVED" and connector_gap(span, verified_rows, set(verified_rows), indexed):
            span.update(disposition="CONTEXT", reason="VERIFIED_CLAIM_CONNECTOR")
    unresolved = [gap for gap in unresolved if not connector_gap(gap, verified_rows, set(verified_rows), indexed)]
    for group in plan["groups"]:
        complete = all(cid in released_set for cid in group["member_check_ids"])
        group["state"] = "VERIFIED" if complete else "UNRESOLVED"
        group["relation_state"] = "CANDIDATE"  # 组成员的放行不证明组内事实关系成立。
    for relation in plan["relations"]:
        if not {relation["source_check_id"], relation["target_check_id"]} <= released_set:
            relation["state"] = "UNRESOLVED"
    for requirement in plan["source_requirements"]:
        requirement["review_state"] = by_id[requirement["check_id"]]["state"]
    for span in plan["coverage"]["claim_ranges"]:
        if span["disposition"] == "CANDIDATE":
            span["disposition"] = "VERIFIED" if set(span["check_ids"]) <= released_set else "UNRESOLVED"
            if span["disposition"] == "UNRESOLVED":
                span["reason"] = "INDEPENDENT_REVIEW_NOT_CLOSED"
    review_product_fields(plan, indexed, regions, field_observations)
    plan["coverage"]["unresolved_block_ids"] = sorted({r["block_id"] for r in unresolved if r["origin"] == "WORKING_DOCUMENT"})
    limited = (unresolved or plan["coverage"]["limitations"] or plan["coverage"]["attachment_limitations"] or
               any(row["review_state"] == "UNRESOLVED" for row in plan["missing_fields"]) or
               plan["coverage"].get("field_review_pending") or any(region["confidence"] != "HIGH" for region in plan["regions"]))
    state = "UNAVAILABLE" if not released else "PARTIAL" if limited else "VERIFIED"
    plan["review"].update(state=state, released_check_ids=released, unresolved_ranges=unresolved)
    return released_set


def validate_final_graph(plan):
    from harness.evidence_harness.runtime.skill_runtime import invoke_skill
    invoke_skill("F9", "release", plan)


def unavailable(structure, reason):
    plan = clean_plan(structure)
    identity = {**plan["input_identity"], "review_rule_version": REVIEW_RULE_VERSION, "review_prompt_version": REVIEW_PROMPT_VERSION,
                "repair_prompt_version": REPAIR_PROMPT_VERSION}
    plan.update(input_identity=identity, run_key=fingerprint(identity))
    gaps = [{"origin": block["origin"], "block_id": block["block_id"], **block["snapshot_anchor"], "reason": reason} for block in plan["blocks"]]
    plan["review"].update(state="UNAVAILABLE", reason=reason, released_check_ids=[], unresolved_ranges=gaps, differences=[], repair_history=[])
    return {**plan, "plan_digest": fingerprint(plan)}


def review_decomposition(structure, first, marker=None, *, progress=None, _independent_model_result=None,
                         prior_reviewed=None, verify_payments=False):
    from desktop_backend.files import MAX_MESSAGE

    validate_structure(structure)
    if structure["coverage"]["blocked_reason"]:
        return unavailable(structure, structure["coverage"]["blocked_reason"])
    if not first_pass_identity_ok(structure, first):
        return unavailable(structure, "FIRST_PASS_IDENTITY_OR_SCOPE_MISMATCH")
    if progress is not None and _independent_model_result is None:
        progress("decomposition_review", 0, 0)
    identity = {**first["input_identity"], "review_rule_version": REVIEW_RULE_VERSION, "review_prompt_version": REVIEW_PROMPT_VERSION,
                "repair_prompt_version": REPAIR_PROMPT_VERSION}
    blocks, regions = claim_source_blocks(structure)
    indexed = source_index(blocks)
    inputs = review_inputs(structure, blocks, regions)
    permitted = identity["model_transfer_allowed"]

    # 独立轮次只从 D0–D2 原文及适用规则构建数据，以下调用完成后才读取首轮检查项。
    mechanical_plan = normalized(structure, identity, mechanical_inventory(blocks, regions, verify_payments=verify_payments), [], blocks)
    mechanical, _ = validate_inventory(mechanical_plan, indexed, regions)
    mechanical = {key: row for key, row in mechanical.items() if original_semantics_supported(row, indexed, regions)}
    if verify_payments:
        model_rows, model_gaps, calls, field_observations = [], [], [], []
    elif permitted and _independent_model_result is not None:
        model_rows, model_gaps, calls, field_observations = _independent_model_result
    else:
        model_rows, model_gaps, calls, field_observations = run_model(inputs, regions, getattr(marker, "review_claims", None),
                                                                     marker=marker, progress=progress) if permitted else ([], [], [], [])
    if verify_payments:
        independent_plan = mechanical_plan
        independent_model, independent_invalid = {}, []
    else:
        independent_plan = normalized(structure, identity, model_rows, model_gaps, blocks)
        independent_model, independent_invalid = validate_inventory(independent_plan, indexed, regions)
    independent = {**mechanical, **independent_model}
    supported = {key for key, row in independent_model.items() if semantic_evidence(independent_plan, row, independent_plan["review"]["unresolved_ranges"], indexed, regions)}
    observations = [("INDEPENDENT", independent_model, supported)]
    independent_ref = stable_id("independent-pass", [fingerprint(identity), [audit_item(r) for r in independent.values()], calls])
    independent_audit = inventory_audit(independent_plan, independent_ref, calls)
    independent_audit["mechanical_checks"] = [audit_item(row) for row in mechanical.values()]
    independent_audit["invalid_candidates"] = [item["reasons"] for item in independent_invalid]
    independent_audit["field_observations"] = deepcopy(field_observations)

    # 首轮检查、关系、来源计划及原始定位均在独立清单完成之后比对。
    first_valid, first_invalid = validate_inventory(first, indexed, regions)
    # An explicit retry must not erase independently closed source items merely because another extraction omitted them.
    # Rebind and validate the same-version, same-source plan before using its earlier proof.
    prior_verified = {}
    rebound_prior = None
    if prior_reviewed and permitted:
        from .decomposition_reuse import reuse_reviewed
        rebound_prior = reuse_reviewed(structure, prior_reviewed)
        if rebound_prior:
            for old in rebound_prior["checks"]:
                if old["state"] != "VERIFIED":
                    continue
                old = deepcopy(old)
                old["state"] = "CANDIDATE"
                for field in old["fields"]:
                    field["state"] = "CANDIDATE"
                row, problems = canonical_row(first, old, indexed, regions)
                if not problems and original_semantics_supported(row, indexed, regions):
                    prior_verified[check_signature(row)] = row
    corrected = {item["key"]: item["row"] for item in first_invalid if "row" in item}
    first_expected = normalized(structure, identity, list(first_valid.values()), [], blocks)
    graph_errors = graph_difference(first, first_expected)
    first_gaps, coverage_valid = validate_first_coverage(first, indexed)
    if not coverage_valid:
        graph_errors.append("claim_ranges_or_unresolved_ranges")
    differences, affected = compare_inventories(first_valid, independent, first_invalid, mechanical, first_gaps,
                                                 independent_plan["review"]["unresolved_ranges"], graph_errors)
    corrected_keys = set(mechanical) - set(first_valid)
    repair_history = []
    attempts_by_block = defaultdict(int)
    local_repaired_blocks = {block for key in corrected_keys for block in key_blocks(mechanical[key])}
    for key in local_repaired_blocks:
        attempts_by_block[key] = 1
    if corrected_keys or graph_errors or first_invalid:
        repair_history.append({"attempt": 1, "method": "LOCAL_ORIGINAL_RECHECK", "state": "CANDIDATE",
                               "check_ids": [mechanical[k]["check_id"] for k in sorted(corrected_keys)], "graph_rebuilt": graph_errors,
                               "invalid_first_check_ids": [item["check_id"] for item in first_invalid],
                               "block_ids": [list(key) for key in sorted(local_repaired_blocks)]})
    selected, verified, superseded, conflicts = choose_candidates(first_valid, corrected, mechanical, independent, observations, prior_verified)
    # 局部重读仅处理尚未闭合的原文范围。
    repair = getattr(marker, "repair_claims", None) if permitted else None
    unresolved_gaps = first_gaps + independent_plan["review"]["unresolved_ranges"]
    defer_transient = getattr(marker, "claim_defer_transient", False)
    focused_repair = getattr(marker, "claim_focused_repair", False)
    deferred = (failed_input_ids(first["extraction"].get("model_batches", [])) & failed_input_ids(calls)) if defer_transient else set()
    repair_supported = set()
    closure = getattr(getattr(marker, "claim_batch_cache", None), "closure", None)
    limit = MAX_REPAIRS + int(bool(closure))
    for attempt in range(1, limit + 1):
        pending = repair_ranges(selected, verified, unresolved_gaps, indexed)
        if attempt > MAX_REPAIRS:
            pending = [source for key, row in selected.items() if key not in verified
                       and row["anchors"] == closure["checks"].get(row["check_id"]) for source in row["anchors"]]
        elif focused_repair and attempt > 1:
            # Escalate remaining independently observed disagreements, rather than re-reading every unclassified gap.
            actionable = supported | repair_supported | conflicts
            pending = [source for key in actionable - verified if key in selected for source in selected[key]["anchors"]]
        targets = []
        for item, block, start in inputs:
            source = anchor(block, start, start + len(item["text"]))
            if attempts_by_block[anchor_key(source)[:3]] >= (limit if attempt > MAX_REPAIRS else MAX_REPAIRS) or not any(overlaps(source, gap) for gap in pending):
                continue
            if item["id"] in deferred:
                unresolved_gaps.append({**source, "reason": "MODEL_REPAIR_DEFERRED"})
            else:
                targets.append((item, block, start))
        if repair is None or not targets:
            if closure and attempt < limit:
                continue
            break
        if focused_repair:
            targets = list(focused_repair_inputs(targets, pending))
            if not targets:
                if closure and attempt < limit:
                    continue
                break
        target_blocks = {(item[1]["origin"], item[1].get("attachment_id", ""), item[1]["block_id"]) for item in targets}
        # 边界问题由当前原文重新切分，未向独立复核输入首轮候选或任何语义结论。
        boundary_ranges = [gap for gap in pending if gap.get("reason") == "MODEL_RULE_BOUNDARY_DIFFERENCE"]
        boundary_ranges.extend(a for key, row in selected.items() if key not in verified and row["element_type"] == "E-FACT"
                               and "MODEL" in row["methods"] for a in row["anchors"])
        review_candidates = [row for key, row in selected.items() if key not in verified] if getattr(marker, "claim_target_decisions", False) else ()
        if attempt > MAX_REPAIRS:
            review_candidates = [row for row in review_candidates if row["anchors"] == closure["checks"].get(row["check_id"])]
        issues = repair_issues(targets, boundary_ranges, regions, blocks, pending, review_candidates)
        if attempt > MAX_REPAIRS and review_candidates:
            # 仅补读获批缺口时列明要核实的字段和来源类型，不泄露上一轮结论或预填字段值。
            by_target = {stable_id("repair-target", check_signature(row)): row for row in review_candidates}
            for issue in issues:
                for target in issue.get("verification_targets", []):
                    row = by_target[target["target_id"]]
                    target["review_fields"] = sorted(required_annotations(row))
                    target["required_source_kinds"] = sorted(source_kinds(rebound_prior or first, row))
        rows, gaps, records, repaired_fields = run_model(targets, regions, repair, marker=marker, progress=progress, issues=issues, attempt=attempt)
        attempted_ids = {key for record in records if record.get("reason") != "MODEL_CIRCUIT_OPEN" for key in record["input_ids"]}
        attempted_blocks = {(block["origin"], block.get("attachment_id", ""), block["block_id"]) for item, block, _ in targets if item["id"] in attempted_ids}
        for key in attempted_blocks:
            attempts_by_block[key] += 1
        if defer_transient:
            deferred.update(key.split("~", 1)[0] for key in failed_input_ids(records))
        field_observations.extend(repaired_fields)
        repaired_plan = normalized(structure, identity, rows, gaps, blocks)
        valid, invalid = validate_inventory(repaired_plan, indexed, regions)
        if attempt > MAX_REPAIRS:
            valid = {key: row for key, row in valid.items() if key in selected
                     and row["anchors"] == closure["checks"].get(row["check_id"])}
        evidence = {key for key, row in valid.items() if semantic_evidence(repaired_plan, row, repaired_plan["review"]["unresolved_ranges"], indexed, regions)}
        repair_supported.update(evidence)
        observations.append((f"REPAIR_{attempt}", valid, evidence))
        previous = set(verified)
        selected, verified, superseded, conflicts = choose_candidates(first_valid, corrected, mechanical, independent, observations, prior_verified)
        repair_history.append({"attempt": attempt, "method": "MODEL_LOCAL_REEXTRACTION", "calls": records,
                               "checks": [audit_item(row) for row in valid.values()], "unresolved_ranges": gaps,
                               "field_observations": repaired_fields,
                               "invalid_candidates": [item["reasons"] for item in invalid],
                               "newly_closed_check_ids": [selected[key]["check_id"] for key in sorted(verified - previous)],
                               "block_attempts": [{"block": list(key), "attempt": attempts_by_block[key]} for key in sorted(attempted_blocks)],
                               "state": "CANDIDATE" if records and all(r["state"] == "CANDIDATE" for r in records) else "UNRESOLVED"})
        if focused_repair:
            unresolved_gaps.extend(gaps)
        else:
            successful_ranges = [r for record in records if record["state"] == "CANDIDATE" for r in record["ranges"]]
            unresolved_gaps = [gap for gap in unresolved_gaps if not any(contains(r, gap) for r in successful_ranges)]
            unresolved_gaps.extend(gap for gap in repaired_plan["review"]["unresolved_ranges"] if anchor_key(gap)[:3] in target_blocks)

    # 最终归并重新建立所有组、关系、来源计划及覆盖，不复用首轮的任意旧引用。
    final_rows = []
    rejected_gaps = []
    for key, row in selected.items():
        if (key not in verified and set(row["methods"]) == {"MODEL"}
                and not original_semantics_supported({**row, "state": "CANDIDATE"}, indexed, regions)):
            # 未能证实的模型片段保留原文待核范围，避免把错误标签或残句作为独立主张。
            rejected_gaps.extend({**source, "reason": "UNCONFIRMED_MODEL_CANDIDATE_RETAINED_AS_ORIGINAL"}
                                 for source in row["anchors"])
            continue
        final_rows.append(row)
    for row in final_rows:
        if row["state"] == "UNRESOLVED" and check_signature(row) in verified:
            row["state"] = "CANDIDATE"
    remaining_gaps = list({(*anchor_key(gap), gap.get("reason"), gap.get("element_type")): gap for gap in unresolved_gaps + rejected_gaps
                           if not gap_covered(gap, selected, verified, indexed)}.values())
    plan = normalized(structure, identity, final_rows, remaining_gaps, blocks)
    plan["extraction"] = deepcopy(first["extraction"])
    released = finalize_states(plan, verified, conflicts, mechanical, indexed, regions, field_observations)
    try:
        validate_final_graph(plan)
    except (ValueError, KeyError, TypeError):
        return unavailable(structure, "D5_GRAPH_VALIDATION_FAILED")
    for item in differences:
        first_id = item.get("first_check_id")
        independent_id = item.get("independent_check_id")
        if independent_id in released or first_id in released or any(first_id == row["check_id"] for key, row in {**first_valid, **corrected}.items() if key in superseded):
            item["state"] = "REPAIRED"
        elif item["kind"] == "GRAPH_INTEGRITY_DIFFERENCE":
            item["state"] = "REBUILT"
        elif item["kind"] == "INVALID_FIRST_PASS_ITEM" and not item["ranges"]:
            item["state"] = "REJECTED"
        elif item["ranges"] and all(gap_covered(gap, selected, {key for key, row in selected.items() if row["check_id"] in released}, indexed) for gap in item["ranges"]):
            item["state"] = "REPAIRED"
    first_fields = {(row["scope"], row["rule_id"]): row for row in first["missing_fields"]}
    final_fields = {(row["scope"], row["rule_id"]): row for row in plan["missing_fields"]}
    for key in sorted(first_fields.keys() | final_fields.keys()):
        old, new = first_fields.get(key), final_fields.get(key)
        if old is None or new is None:
            kind = "FIELD_ABSENCE_OBSERVED" if new else "FIRST_FIELD_CANDIDATE_DEFERRED_OR_RETRACTED"
            differences.append({"difference_id": stable_id("difference", [kind, key]), "kind": kind, "ranges": (new or old)["checked_ranges"],
                                "state": "CANDIDATE" if new else "UNRESOLVED", "rule_id": key[1]})
    first_ref = first["review"].get("first_pass_ref") or stable_id("first-pass", first["plan_digest"])
    plan["review"].update(rule_version=REVIEW_RULE_VERSION, review_prompt_version=REVIEW_PROMPT_VERSION,
                          repair_prompt_version=REPAIR_PROMPT_VERSION, run_id=stable_id("review", [plan["run_key"], first["plan_digest"], independent_ref]),
                          bound_run_key=plan["run_key"], bound_snapshot=plan["snapshot"],
                          first_pass_ref=first_ref, first_pass_digest=first["plan_digest"], independent_pass_ref=independent_ref,
                          first_pass=inventory_audit(first, first_ref), independent_pass=independent_audit,
                          differences=differences, repair_history=repair_history,
                          model_status="NOT_NEEDED" if verify_payments else "NOT_AUTHORIZED" if not permitted else "ATTEMPTED" if calls else "UNAVAILABLE",
                          repair_limit_per_block=limit,
                          repair_budget=[{"block": list(key), "attempts": count} for key, count in sorted(attempts_by_block.items()) if count])
    if rebound_prior:
        plan["review"]["prior_verified_recheck"] = {"plan_digest": prior_reviewed["plan_digest"],
            "previous_review_run_id": prior_reviewed["review"].get("run_id"),
            "eligible_check_ids": sorted(row["check_id"] for row in prior_verified.values()),
            "retained_check_ids": sorted(row["check_id"] for row in prior_verified.values() if row["check_id"] in released)}
    result = {**plan, "plan_digest": fingerprint(plan)}
    if len(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")) + 1 > MAX_MESSAGE:
        limited = unavailable(structure, "D5_REVIEW_OUTPUT_LIMIT")
        limited["review"].update(first_pass_ref=first_ref, first_pass_digest=first["plan_digest"], independent_pass_ref=independent_ref,
                                 omitted_audit_checks=len(first["checks"]) + len(independent), repair_attempts=len(repair_history))
        limited["plan_digest"] = fingerprint({k: v for k, v in limited.items() if k != "plan_digest"})
        return limited
    return result
