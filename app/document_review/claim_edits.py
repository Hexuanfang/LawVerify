"""人工拆解结构校正。保留原文定位及 D5 独立放行边界。"""

from copy import deepcopy
import re

from .decomposition import fingerprint
from .decomposition_claims import candidate, claim_source_blocks
from .decomposition_normalization import anchor_key, semantic_key
from .decomposition_review import finalize_states, normalized, validate_final_graph
from .decomposition_review_rules import (check_signature, mechanical_inventory, original_semantics_supported,
                                         source_index, validate_anchor)


def edit_identity(ledger):
    if not ledger:
        return {}
    return {"edit_revision": ledger["revision"], "edit_digest": ledger["digest"]}


def plan_binding(plan):
    identity = plan["input_identity"]
    return {"documentVersion": identity["document_version"], "indexGeneration": identity["index_generation"],
            "planDigest": plan["plan_digest"], **plan.get("manual_edits", {})}


def original_only_ids(plan):
    return set(plan.get("review", {}).get("original_only_check_ids", []))


def validate_ledger(ledger):
    if (not isinstance(ledger, dict) or ledger.get("schemaVersion") != 1
            or not isinstance(ledger.get("operations"), list)
            or type(ledger.get("revision")) is not int or ledger["revision"] != len(ledger["operations"])
            or ledger["revision"] <= 0
            or ledger.get("digest") != fingerprint({k: v for k, v in ledger.items() if k != "digest"})):
        raise ValueError("主张编辑审计无效")
    ids = [row["editId"] for row in ledger["operations"]]
    if len(set(ids)) != len(ids):
        raise ValueError("主张编辑审计重复")


def claim_closure(plan, ids):
    selected = set(ids)
    edges = [set(group["member_check_ids"]) for group in plan["groups"]]
    edges += [{row["source_check_id"], row["target_check_id"]} for row in plan["relations"]]
    fragments = {}
    for cid, fragment_ids in claim_fragments(plan).items():
        for fragment_id in fragment_ids:
            fragments.setdefault(fragment_id, set()).add(cid)
    edges.extend(fragments.values())
    while True:
        expanded = selected | {cid for edge in edges if selected & edge for cid in edge}
        if expanded == selected:
            return selected
        selected = expanded


def claim_fragments(plan):
    fragments = plan.get("association", {}).get("fragments", [])
    result = {row["check_id"]: {fragment["fragment_id"] for fragment in fragments if any(
        anchor["origin"] == "WORKING_DOCUMENT" and anchor["block_id"] == fragment["block_id"]
        and anchor["start"] < fragment["end"] and fragment["start"] < anchor["end"] for anchor in row["anchors"])}
        for row in plan["checks"]}
    for mapping in plan["dispatch_mapping"]:
        if mapping.get("fragment_id"):
            result.setdefault(mapping["check_id"], set()).add(mapping["fragment_id"])
    return result


def uncovered(anchor, spans):
    """返回选区未覆盖的原文，仅允许断句标点及空白没有对应主张。"""
    raw = anchor["quote"].encode("utf-16-le")
    bounds = sorted({0, len(raw) // 2, *(value for span in spans for value in span)})
    return [raw[left*2:right*2].decode("utf-16-le") for left, right in zip(bounds, bounds[1:])
            if not any(a <= left < right <= b for a, b in spans)]


def relative_spans(parent, anchors):
    return [(max(a["start"], parent["start"]) - parent["start"], min(a["end"], parent["end"]) - parent["start"])
            for a in anchors if anchor_key(a)[:3] == anchor_key(parent)[:3] and a["start"] < parent["end"] and parent["start"] < a["end"]]


def unique_unresolved_ranges(ranges):
    """已有诊断和重新生成的覆盖记录可能指向同一原文及原因。"""
    unique = {}
    for row in ranges:
        key = (*anchor_key(row), row.get("reason"))
        previous = unique.get(key, {})
        merged = {**row, **previous}
        if row.get("check_ids") or previous.get("check_ids"):
            merged["check_ids"] = sorted(set(row.get("check_ids", [])) | set(previous.get("check_ids", [])))
        unique[key] = merged
    return list(unique.values())


def edit_outputs(plan, targets, action, outputs):
    """重建用户选区，拒绝跨来源、静默省略及不兼容的合并。"""
    blocks, regions = claim_source_blocks(plan)
    indexed = source_index(blocks)
    head = targets[0]
    if any(row["region_id"] != head["region_id"] or row["element_type"] != head["element_type"] for row in targets):
        raise ValueError("请选择同一区域和类型的主张")
    if action == "MERGE" and any(semantic_key(row)[:-1] != semantic_key(head)[:-1] for row in targets):
        raise ValueError("主张的归属、否定、条件或来源不兼容，不能直接合并")
    parents = sorted({anchor_key(a): a for row in targets for a in row["anchors"]}.values(), key=anchor_key)
    if action == "MERGE":
        outputs = [{"anchors": parents}]
    elif action == "ATTRIBUTION":
        if len(outputs) != 1 or not isinstance(outputs[0].get("speaker"), str) or not 0 < len(outputs[0]["speaker"].strip()) <= 80:
            raise ValueError("请选择新的主张归属")
        outputs = [{"anchors": parents, "speaker": outputs[0]["speaker"].strip()}]
        if outputs[0]["speaker"] == head["speaker"]:
            raise ValueError("主张归属未变化")
    elif action != "SPLIT" or not 2 <= len(outputs) <= 20:
        raise ValueError("拆分须保留至少两项主张")
    result = []
    for output in outputs:
        anchors = output.get("anchors", [])
        if not 1 <= len(anchors) <= 20:
            raise ValueError("每项主张须有有效原文范围")
        anchors = sorted(deepcopy(anchors), key=anchor_key)
        for source in anchors:
            validate_anchor(source, indexed, allowed_region=head["region_id"], element=head["element_type"])
            if not any(anchor_key(source)[:3] == anchor_key(a)[:3] and a["start"] <= source["start"] < source["end"] <= a["end"] for a in parents):
                raise ValueError("编辑范围超出原主张")
        if len({anchor_key(a) for a in anchors}) != len(anchors):
            raise ValueError("重复原文锚点")
        row = candidate(head["element_type"], regions[head["region_id"]], anchors, method="LAWYER_EDIT")
        row["statement"] = "\n".join(dict.fromkeys(a["quote"] for a in anchors))
        if action == "ATTRIBUTION":
            row["speaker"] = output["speaker"]
            row["speaker_basis"] = "DOCUMENT_ROLE" if row["speaker"] == regions[head["region_id"]].get("author_role") else "REPORTED"
            row["reported_by"] = regions[head["region_id"]].get("author_role") if row["speaker_basis"] == "REPORTED" else None
        result.append(row)
    if action == "SPLIT":
        if len({check_signature(row) for row in result}) != len(result):
            raise ValueError("拆分结果重复")
        for parent in parents:
            spans = relative_spans(parent, [a for row in result for a in row["anchors"]])
            if any(re.search(r"[^\s，。；、！？]", text) for text in uncovered(parent, spans)):
                raise ValueError("拆分遗漏原文有效内容，请保留限定条件及全部陈述")
        for row in result:
            others = [a for other in result if other is not row for a in other["anchors"]]
            if not any(re.search(r"[^\s，。；、！？]", text) for a in row["anchors"] for text in uncovered(a, relative_spans(a, others))):
                raise ValueError("拆分每一项须包含独立原文陈述，不能仅重复其他项的内容")
    return result


def apply_edit(plan, operation, *, independent=None):
    """从现有 D5 清单重建图。编辑人不能直接授予独立放行。"""
    by_id = {row["check_id"]: row for row in plan["checks"]}
    targets = [by_id.get(row["checkId"]) for row in operation["parents"]]
    if not all(targets):
        raise ValueError("编辑所依据的主张已经变化")
    previous_ids = {row["check_id"] for row in targets}
    affected = claim_closure(plan, previous_ids) | set(operation.get("affectedCheckIds", []))
    original_only = original_only_ids(plan)
    action = operation["action"]
    if action in {"REMOVE", "RESTORE", "CONFIGURE"}:
        if len(targets) != 1 or action == "REMOVE" and previous_ids & original_only or action == "RESTORE" and not previous_ids <= original_only:
            raise ValueError("主张的移除或恢复状态已变化，请重新选择")
        if action == "CONFIGURE" and previous_ids & original_only:
            raise ValueError("请先恢复原文核验事项，再调整独立主张的必要来源")
        # 保留原文检查及全部必要来源。变更的是办理分类，受影响的绑定仍须重新批准和核验。
        rebuilt = deepcopy(plan)
        rebuilt["review"]["original_only_check_ids"] = sorted(original_only | previous_ids if action == "REMOVE" else original_only - previous_ids if action == "RESTORE" else original_only)
        for row in rebuilt["checks"]:
            if row["check_id"] in affected:
                row["manual_edit_id"] = operation["editId"]
        rebuilt["dispatch_mapping"] = []
        rebuilt.pop("association", None)
        validate_final_graph(rebuilt)
        return rebuilt, {"affectedCheckIds": sorted(affected), "outputs": [row for row in rebuilt["checks"] if row["check_id"] in previous_ids]}
    if previous_ids & original_only:
        raise ValueError("请先恢复原文核验事项，再修改其主张结构")
    outputs = edit_outputs(plan, targets, operation["action"], operation["outputs"])
    blocks, regions = claim_source_blocks(plan)
    indexed = source_index(blocks)
    verified_original = {check_signature(row): row for row in plan["checks"] if row["state"] == "VERIFIED"}
    mechanical = {check_signature(row): row for row in mechanical_inventory(blocks, regions)}
    verified = dict(mechanical)
    verified.update(independent or verified_original)
    source_rows = [deepcopy(row) for row in plan["checks"] if row["check_id"] not in previous_ids]
    for row in source_rows:
        if row["state"] == "VERIFIED":
            row["state"] = "CANDIDATE"
    for row in outputs:
        row["manual_edit_id"] = operation["editId"]
    edited_anchors = [a for row in targets for a in row["anchors"]]
    gaps = [gap for gap in plan["review"].get("unresolved_ranges", []) if not any(
        anchor_key(a)[:3] == anchor_key(gap)[:3] and a["start"] <= gap["start"] < gap["end"] <= a["end"] for a in edited_anchors)]
    rebuilt = normalized(plan, plan["input_identity"], source_rows + outputs, unique_unresolved_ranges(gaps), blocks)
    if original_only - {row["check_id"] for row in rebuilt["checks"]}:
        raise ValueError("本次结构调整会改变已移除事项的原文范围，请先恢复对应主张")
    new = [row for row in rebuilt["checks"] if row.get("manual_edit_id") == operation["editId"]]
    if len(new) != len(outputs):
        raise ValueError("编辑结果和已有独立主张重复，须重新选择范围")
    allowed = set()
    for row in rebuilt["checks"]:
        key = check_signature(row)
        witness = verified.get(key)
        if witness and semantic_key(row) == semantic_key(witness) and original_semantics_supported(row, indexed, regions):
            allowed.add(key)
    fields = plan["review"].get("independent_pass", {}).get("field_observations", [])
    finalize_states(rebuilt, allowed, set(), mechanical, indexed, regions, fields)
    rebuilt["review"]["unresolved_ranges"] = unique_unresolved_ranges(rebuilt["review"]["unresolved_ranges"])
    from .claim_handoff import claim_binding
    changed = {row["check_id"] for row in rebuilt["checks"] if row["check_id"] not in by_id or
               claim_binding(rebuilt, row) != claim_binding(plan, by_id[row["check_id"]])}
    affected |= claim_closure(rebuilt, {row["check_id"] for row in new} | changed)
    for row in rebuilt["checks"]:
        if row["check_id"] in affected:
            row["manual_edit_id"] = operation["editId"]
    reviewed = {key: value for key, value in plan["review"].items() if key not in {"state", "released_check_ids", "unresolved_ranges"}}
    rebuilt["review"].update(reviewed)
    rebuilt["review"]["bound_snapshot"] = rebuilt["snapshot"]
    rebuilt["review"]["bound_run_key"] = rebuilt["run_key"]
    rebuilt.pop("association", None)
    validate_final_graph(rebuilt)
    return rebuilt, {"affectedCheckIds": sorted(affected), "outputs": new}


def apply_ledger(plan, ledger):
    if not ledger:
        return plan
    validate_ledger(ledger)
    identity = plan["input_identity"]
    original = deepcopy(plan)
    witnesses = {check_signature(row): row for row in original["checks"] if row["state"] == "VERIFIED"}
    pending = []
    for operation in ledger["operations"]:
        if operation["documentVersion"] != identity["document_version"]:
            continue
        if operation["indexGeneration"] != identity["index_generation"]:
            pending.append(operation)
            continue
        try:
            from .claim_handoff import claim_binding
            by_id = {row["check_id"]: row for row in plan["checks"]}
            if any(parent["checkId"] not in by_id or claim_binding(plan, by_id[parent["checkId"]]) != parent["binding"] for parent in operation["parents"]):
                raise ValueError("人工编辑依据已变化")
            plan, _ = apply_edit(plan, operation, independent=witnesses)
            # 同一原文范围由律师重新确认后，历史悬置记录继续留在审计中。
            scope = {fingerprint(row) for row in operation.get("parentAnchors", [])}
            ids = {row["checkId"] for row in operation["parents"]}
            pending = [old for old in pending if old["action"] != operation["action"] or not (
                ids == {row["checkId"] for row in old["parents"]} or scope and scope == {fingerprint(row) for row in old.get("parentAnchors", [])})]
        except (ValueError, KeyError, TypeError):
            pending.append(operation)
    plan["manual_edits"] = {**edit_identity(ledger), "pending_edit_ids": [row["editId"] for row in pending],
                            **({"original_only_check_ids": sorted(original_only_ids(plan))} if original_only_ids(plan) else {})}
    if pending and plan["review"]["state"] == "VERIFIED":
        plan["review"]["state"] = "PARTIAL"
    plan["plan_digest"] = fingerprint({k: v for k, v in plan.items() if k != "plan_digest"})
    return plan
