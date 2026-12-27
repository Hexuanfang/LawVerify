"""D7 准备交接，独立主张草案与当前证据目录使用同一个 D6 放行映射。"""

from .decomposition import fingerprint
from .decomposition_association import ordinary_allowed, ordinary_guard, ordinary_row, validate_association_binding


PREVIEW_LIMIT = 200


def original_scope_blocks(plan, anchors):
    """人工只批准可逐字回查的工作稿范围，独立主张的复核状态仍由 D5 决定。"""
    blocks = {row["block_id"]: row for row in plan["blocks"]}
    if not isinstance(anchors, list) or not anchors:
        return []
    selected = []
    for anchor in anchors:
        try:
            block = blocks[anchor["block_id"]]
            start = anchor["start"] - block["snapshot_anchor"]["start"]
            end = anchor["end"] - block["snapshot_anchor"]["start"]
            raw = block["text"].encode("utf-16-le")
            if (anchor["origin"] != "WORKING_DOCUMENT" or not block["in_scope"] or block["quality"] != "READABLE"
                    or block["kind"] == "heading" or not 0 <= start < end <= len(raw) // 2
                    or raw[start*2:end*2].decode("utf-16-le") != anchor["quote"] or not anchor["quote"].strip()):
                return []
            selected.append(block["block_id"])
        except (KeyError, TypeError, UnicodeError, AttributeError):
            return []
    return list(dict.fromkeys(selected))


def claim_binding(plan, check):
    identity = plan["input_identity"]
    keys = ("case_id", "document_id", "document_version", "index_generation", "materials", "material_restrictions",
            "procedure_sources", "stage", "track", "scope", "rule_version", "type_rule_version", "review_rule_version",
            "authority_rule_version", "legal_permissions", "attachments")
    requirements = [row for row in plan["source_requirements"] if row["check_id"] == check["check_id"]]
    from harness.evidence_harness.runtime.skill_runtime import invoke_skill
    semantics = invoke_skill("F3", "claim", check)
    return fingerprint({"identity": {key: identity.get(key) for key in keys}, "check": semantics, "requirements": requirements})


def claim_metadata(plan, check):
    return {"check_id": check["check_id"], "binding": claim_binding(plan, check), "element_type": check["element_type"],
            "speaker": check["speaker"], "polarity": check["polarity"], "modality": check["modality"],
            "group_ids": check["group_ids"], "required_source_ids": [row["requirement_id"] for row in plan["source_requirements"]
            if row["check_id"] == check["check_id"] and row["required"]]}


def draft_claims(plan, legacy, upstream, *, blocks=None):
    association = plan.get("association")
    if association:
        validate_association_binding(plan, association["input_identity"]["scope"])
        mappings = plan["dispatch_mapping"]
    elif blocks is not None:
        from .decomposition_queries import fragment_ranges, map_check

        fragments = fragment_ranges(plan, blocks)
        mappings = [map_check(row, fragments) for row in plan["checks"] if row["state"] == "VERIFIED"]
    else:
        return legacy
    checks = {row["check_id"]: row for row in plan["checks"]}
    candidates = []
    kind_labels = {"E-SUBJ": "主体", "E-CLAIM": "诉请", "E-FACT": "事实", "E-CALC": "计算", "E-EVID": "证据提及",
                   "E-PURP": "证明目的", "E-LAW": "法律提及", "E-CASE": "案例提及", "E-FOCUS": "争点",
                   "E-PROC": "程序事项", "E-CROSS": "专项文书对照", "E-ERR": "原审判项及请求"}
    from .statement_patterns import EVENT_PATTERNS
    for mapping in mappings:
        fragment = mapping["fragment_id"]
        if not fragment or not mapping["primary_anchor_refs"] or len(mapping["primary_anchor_refs"]) > 20:
            continue
        check = checks[mapping["check_id"]]
        if len(check["statement"]) > 4000:
            continue
        anchors = [{key: a[key] for key in ("start", "end", "quote")} for a in mapping["primary_anchor_refs"]]
        kind = kind_labels[check["element_type"]]
        if check["element_type"] == "E-FACT":
            kind = next((name for name, pattern in EVENT_PATTERNS if pattern.search(check["statement"])), kind)
        candidates.append({"candidate_id": check["check_id"], "fragment_id": fragment, "kind": kind,
                           "statement": check["statement"], "anchors": anchors, "suggested_kinds": [],
                           "status": "UNREVIEWED", "claim": claim_metadata(plan, check)})
    # 旧批准项仍可通过原有契约执行；其身份与独立候选保持独立。
    candidates.extend(legacy["candidates"])
    return {**legacy, "candidates": candidates, "decomposition": {"schema_version": 1,
            "document_version": plan["input_identity"]["document_version"], "index_generation": plan["input_identity"]["index_generation"],
            "claim_count": len(plan["review"]["released_check_ids"]), "mapped_count": sum("claim" in row for row in candidates),
            "unmapped_count": len(plan["review"]["released_check_ids"]) - sum("claim" in row for row in candidates)}}


def preview_summary(plan, draft):
    meta = draft.get("decomposition")
    if not meta:
        return None
    from .claim_edits import plan_binding
    return {"schemaVersion": 1, "documentVersion": meta["document_version"], "indexGeneration": meta["index_generation"],
            "planBinding": plan_binding(plan), "stages": {"D3": "COMPLETE" if plan.get("extraction") else "UNAVAILABLE", "D4": "COMPLETE" if plan.get("extraction") else "UNAVAILABLE", "D5": plan["review"]["state"]},
            "state": plan["association"]["state"], "releasedCount": meta["claim_count"], "mappedCount": meta["mapped_count"],
            "unmappedCount": meta["unmapped_count"], "previewCount": min(len(draft["candidates"]), PREVIEW_LIMIT),
            "previewOmittedCount": max(0, len(draft["candidates"]) - PREVIEW_LIMIT),
            "unresolvedCount": len(plan["review"].get("unresolved_ranges", [])), "missingFieldCount": len(plan["missing_fields"])}


def validate_draft_binding(plan, draft):
    if not draft or "decomposition" not in draft:
        if "association" in plan:
            raise ValueError("D7 独立主张草案缺失，请重新准备。")
        return
    if draft.get("snapshot") != plan["snapshot"]:
        raise ValueError("D7 检查项草案快照不符。")
    legacy = {"schema_version": 1, "snapshot": plan["snapshot"], "candidates": [row for row in draft["candidates"] if "claim" not in row]}
    expected = draft_claims(plan, legacy, None)
    if expected != draft or len({row["candidate_id"] for row in draft["candidates"]}) != len(draft["candidates"]):
        raise ValueError("D7 独立主张草案与当前放行映射不符。")


def merge_claim_evidence(plan, blocks, catalog, initial, index, scope, documents, authority, own_cases, *, ordinary_base_limit=None):
    association = plan.get("association")
    if not association:
        return initial
    from .association import json_bytes, MAX_CATALOG, MAX_INITIAL

    validate_association_binding(plan, scope)
    banned, excluded_pages = ordinary_guard(index, scope, documents, plan["input_identity"], authority, own_cases)
    raw = {row["evidence_id"]: row for row in initial}
    raw.update({row["evidence_id"]: ordinary_row(row) for row in association["candidate_catalog"]
                if row["source_channel"] in {"ORDINARY_INDEX", "AUTHORIZED_INDEX_PROCEDURE"} and not row.get("reference_only")})
    by_fragment = {row["fragment_id"]: row["initial_evidence_ids"] for row in association["fragment_allocations"]}
    ordinary_ids = {eid for block in blocks for eid in block["initial_evidence_ids"]}
    reserved = {row["evidence_id"] for row in initial if row["evidence_id"] not in ordinary_ids or row["document_id"] in (own_cases or {})}
    reserved.update(row["evidence_id"] for row in authority.get("complete_periods", []))
    procedural = [row["evidence_id"] for row in association["candidate_catalog"] if row["source_channel"] == "AUTHORIZED_INDEX_PROCEDURE"]
    chosen = {}
    size = len(json_bytes({**catalog, "initial_evidence": []}))

    def keep(eid):
        nonlocal size
        if eid in chosen:
            return True
        row = raw.get(eid)
        if row is None or len(chosen) >= MAX_CATALOG:
            return False
        cost = len(json_bytes({key: value for key, value in row.items() if key != "path"})) + 128
        if size + cost > 2_000_000:
            return False
        chosen[eid] = row
        size += cost
        return True

    # 已有受信期间与专项来源先占目录，再分配 D6 必要候选和旧原段候选。
    for row in authority.get("complete_periods", []):
        if not keep(row["evidence_id"]):
            return initial
    for eid in raw:
        if eid in reserved:
            keep(eid)
    for eid in association["initial_evidence_ids"]:
        keep(eid)
    for eid in procedural:
        keep(eid)
    allocations = []
    def select(ids, selected):
        for eid in ids:
            if len(selected) == MAX_INITIAL:
                break
            if eid not in selected and eid in raw and ordinary_allowed(raw[eid], banned, excluded_pages) and keep(eid):
                selected.append(eid)

    for block in blocks:
        # 受限专项原件从普通召回中剔除，不能当作普通候选预算溢出。
        old = [eid for eid in block["initial_evidence_ids"]
               if eid not in raw or ordinary_allowed(raw[eid], banned, excluded_pages)]
        claim_ids = by_fragment.get(block["id"], [])
        ids = list(dict.fromkeys([*claim_ids, *old]))
        selected = []
        base_ids = ids if ordinary_base_limit is None else list(dict.fromkeys([*claim_ids, *old[:ordinary_base_limit]]))
        select(base_ids, selected)
        allocations.append((block, ids, selected))
    for block, ids, selected in allocations:
        # 在 D6 必要来源和所有原段基础预算之后，再使用剩余目录容量。
        if ordinary_base_limit is not None:
            select(ids, selected)
        block["initial_evidence_ids"] = selected
        block["initial_evidence_omitted"] = block.get("initial_evidence_omitted", 0) + len(set(ids) - set(selected))
        old_citations = block["citations"]["evidence"]
        existing = {row["evidence_id"] for row in old_citations}
        old_citations.extend(raw[eid] for eid in selected if eid not in existing)
    return list(chosen.values())


def approved_choice(candidate, choice):
    return (isinstance(choice, dict) and choice.get("approved") is True and choice.get("anchors") == candidate["anchors"]
            and ("claim" not in candidate or choice.get("claimBinding") == candidate["claim"]["binding"]))
