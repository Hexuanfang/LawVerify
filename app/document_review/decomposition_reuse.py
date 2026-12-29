"""从已发布的独立复核成果重绑定当前准备快照。"""

from copy import deepcopy

from .decomposition import fingerprint
from .decomposition_claims import RULE_VERSION as CLAIM_RULE_VERSION, PROMPT_VERSION as CLAIM_PROMPT_VERSION, claim_source_blocks
from .decomposition_review import REVIEW_RULE_VERSION, REVIEW_PROMPT_VERSION, REPAIR_PROMPT_VERSION, validate_final_graph
from .decomposition_review_rules import expected_check_id, original_semantics_supported, source_index, validate_anchor, validate_structure


REVIEWED_FILE = "decomposition-reviewed.json"
BINDING_FIELDS = {"snapshot_id", "save_revision", "confirmed_context_digest", "source_key", "confirmed_type"}
VERSION_FIELDS = {"claim_rule_version": CLAIM_RULE_VERSION, "prompt_version": CLAIM_PROMPT_VERSION,
                  "review_rule_version": REVIEW_RULE_VERSION, "review_prompt_version": REVIEW_PROMPT_VERSION,
                  "repair_prompt_version": REPAIR_PROMPT_VERSION}


def semantic_identity(identity):
    value = {key: item for key, item in identity.items() if key not in BINDING_FIELDS and key not in VERSION_FIELDS}
    value["document_purpose"] = value.get("document_purpose") or "review"
    return value


def region_semantics(regions):
    return [{key: value for key, value in region.items() if key not in {"candidates", "reasons"}} for region in regions]


def reuse_reviewed(structure, previous):
    return _reviewed(structure, previous, proofs_only=False)


def _reviewed(structure, previous, *, proofs_only):
    """只复用同原文、同有效区域及来源规则的已独立复核清单，按现有回切校验重新绑定。"""
    if not previous:
        return None
    try:
        validate_structure(structure)
        validate_structure(previous)
        identity = previous["input_identity"]
        review = previous["review"]
        old, current = semantic_identity(identity), semantic_identity(structure["input_identity"])
        if proofs_only:
            # 新线索仍须独立拆解。仅逐条回查旧证明时，允许线索集合有变化。
            old.pop("harness_discoveries", None)
            current.pop("harness_discoveries", None)
        if (any(identity.get(key) != value for key, value in VERSION_FIELDS.items())
                or old != current
                or previous.get("manual_edits") or previous.get("association") or previous["dispatch_mapping"]
                or review.get("bound_snapshot") != previous["snapshot"] or review.get("bound_run_key") != previous["run_key"]
                or review.get("state") not in {"VERIFIED", "PARTIAL", "UNAVAILABLE"}
                or not review.get("first_pass") or not review.get("independent_pass")
                or structure["coverage"]["blocked_reason"]
                or region_semantics(previous["regions"]) != region_semantics(structure["regions"])
                or any(previous[key] != structure[key] for key in ("blocks", "structure", "argument_units", "attachment_blocks", "classification"))
                or any(previous["coverage"].get(key) != value for key, value in structure["coverage"].items() if key != "unresolved_block_ids")):
            return None
        validate_final_graph(previous)
        blocks, regions = claim_source_blocks(structure)
        indexed = source_index(blocks)
        for row in previous["checks"]:
            if row["state"] != "VERIFIED":
                continue
            if (row["element_type"] not in regions[row["region_id"]]["allowed_elements"] or not row["anchors"]
                    or row["check_id"] != expected_check_id(structure, row)
                    or not original_semantics_supported({**row, "state": "CANDIDATE"}, indexed, regions)):
                return None
            for source in row["anchors"]:
                validate_anchor(source, indexed, allowed_region=row["region_id"], element=row["element_type"])
            for field in row["fields"]:
                validate_anchor(field["anchor"], indexed, allowed_region=row["region_id"])
        if proofs_only:
            return previous
        current_identity = {**structure["input_identity"], **VERSION_FIELDS}
        result = deepcopy(previous)
        result.update(snapshot=structure["snapshot"], input_identity=current_identity, run_key=fingerprint(current_identity),
                      regions=structure["regions"])
        result["review"].update(bound_snapshot=structure["snapshot"], bound_run_key=result["run_key"],
                                reused_from_plan_digest=previous["plan_digest"])
        result["plan_digest"] = fingerprint({key: value for key, value in result.items() if key != "plan_digest"})
        validate_structure(result)
        validate_final_graph(result)
        return result
    except (KeyError, ValueError, IndexError, TypeError, RecursionError):
        return None


def preserve_approved(structure, plan, prior, approvals):
    """仅继承本轮仍逐字存在、获批且来源要求不变的独立证明，不继承整段或核验结论。"""
    from .claim_handoff import claim_binding
    from .decomposition_review import anchor_key, key_overlap

    if (not approvals or not prior or plan["review"].get("state") != "PARTIAL"
            or not _reviewed(structure, prior, proofs_only=True)):
        return plan
    previous = {row["check_id"]: row for row in prior["checks"] if row["state"] == "VERIFIED"}
    result = deepcopy(plan)
    released = set(plan["review"]["released_check_ids"])
    recovered = set()
    for row in result["checks"]:
        cid = row["check_id"]
        approved = approvals.get(cid) or {}
        old = previous.get(cid)
        if (not old or not old.get("review_basis") or approved.get("decision") not in {"approved", "confirmed"}
                or row.get("reason") != "INDEPENDENT_REVIEW_OR_DEPENDENCY_UNRESOLVED"
                or row.get("relations") or old.get("relations") or row["anchors"] != old["anchors"]
                or claim_binding(prior, old) != approved.get("binding")
                or any(other["check_id"] in released and key_overlap(row, other) for other in result["checks"])):
            continue
        candidate = deepcopy(row)
        candidate.pop("reason", None)
        candidate.update(state="VERIFIED", review_basis=old["review_basis"])
        for field in candidate["fields"]:
            field["state"] = "VERIFIED"
        if candidate != old:
            continue
        requirements = [req for req in result["source_requirements"] if req["check_id"] == cid]
        original = [req for req in prior["source_requirements"] if req["check_id"] == cid]
        if [{**req, "review_state": "VERIFIED"} for req in requirements] != original:
            continue
        for req in requirements:
            req["review_state"] = "VERIFIED"
        row.clear()
        row.update(candidate)
        released.add(cid)
        recovered.add(cid)
    if not recovered:
        return plan
    result["review"]["released_check_ids"] = [row["check_id"] for row in result["checks"] if row["check_id"] in released]
    result["review"]["reused_check_proofs"] = {cid: prior["plan_digest"] for cid in sorted(recovered)}
    restored = {anchor_key(a) for row in result["checks"] if row["check_id"] in recovered for a in row["anchors"]}
    restored.difference_update(anchor_key(a) for row in result["checks"] if row["check_id"] not in released for a in row["anchors"])
    pending = [gap for gap in result["review"]["unresolved_ranges"]
               if gap.get("reason") != "INDEPENDENT_REVIEW_OR_DEPENDENCY_UNRESOLVED" or anchor_key(gap) not in restored]
    result["review"]["unresolved_ranges"] = pending
    result["coverage"]["unresolved_block_ids"] = sorted({gap["block_id"] for gap in pending if gap["origin"] == "WORKING_DOCUMENT"})
    for group in result["groups"]:
        if recovered.intersection(group["member_check_ids"]) and set(group["member_check_ids"]) <= released:
            group["state"] = "VERIFIED"
    for span in result["coverage"]["claim_ranges"]:
        if (span.get("reason") == "INDEPENDENT_REVIEW_NOT_CLOSED" and recovered.intersection(span["check_ids"])
                and set(span["check_ids"]) <= released):
            span.update(disposition="VERIFIED")
            span.pop("reason")
    result["plan_digest"] = fingerprint({k: v for k, v in result.items() if k != "plan_digest"})
    validate_structure(result)
    validate_final_graph(result)
    return result
