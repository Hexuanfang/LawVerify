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
    """只复用同原文、同有效区域及来源规则的已独立复核清单，按现有回切校验重新绑定。"""
    if not previous:
        return None
    try:
        validate_structure(structure)
        validate_structure(previous)
        identity = previous["input_identity"]
        review = previous["review"]
        if (any(identity.get(key) != value for key, value in VERSION_FIELDS.items())
                or semantic_identity(identity) != semantic_identity(structure["input_identity"])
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
