"""现有主张模型回包的严格结构，语义及原文身份仍由拆解校验器核对。"""

STRING = {"type": "string"}
TARGET_DECISIONS = ("CONFIRMED", "CORRECTED", "NOT_INDEPENDENT", "UNCERTAIN")
TARGET_REASONS = ("COMPLETE_ASSERTION", "INCOMPLETE_SCOPE", "WRONG_CATEGORY", "DUPLICATE_OCCURRENCE",
                  "CONTEXT_ONLY", "SEMANTIC_CONFLICT", "INSUFFICIENT_SOURCE", "OTHER")


def fields(**properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def array(items):
    return {"type": "array", "items": items}


def choices(items):
    return {"type": "string", "enum": sorted(set(items))} if items else STRING


def claim_schema(blocks, *, review=False, target_ids=()):
    ids = choices([block["id"] for block in blocks])
    anchor = fields(id=ids, quote=STRING)
    allowed = choices([element for block in blocks for element in block["allowed_elements"]])
    attributes = choices(["speaker", "polarity", "modality", "stance", "condition", "subject", "object"])
    sources = choices(["DOCUMENT", "CASE_EVIDENCE", "PROCEDURE_SOURCE", "STATUTE", "PRECEDENT"])
    relations = choices(["SUPPORTS", "RESPONDS_TO", "REFERS_TO", "CALC_INPUT", "DEPENDS_ON", "ALTERNATIVE_TO", "CONFLICTS_WITH"])
    properties = {
        "blocks": array(fields(id=ids, unresolved=array(STRING))),
        "checks": array(fields(element_type=allowed, anchors=array(anchor),
                              annotations=array(fields(field=attributes, value=STRING, anchor=anchor)),
                              source_kinds=array(sources), relation_hints=array(fields(type=relations, target=anchor)))),
    }
    if review:
        rules = [rule["rule_id"] for block in blocks for rule in block.get("field_rules", [])]
        regions = choices([block["region_id"] for block in blocks])
        observations = array(fields(region_id=regions, rule_id=choices(rules),
                                    state=choices(["PRESENT", "ABSENT", "UNCERTAIN"]), input_ids=array(ids)))
        if not rules:
            observations["maxItems"] = 0
        properties["field_observations"] = observations
    if target_ids:
        properties["target_reviews"] = array(fields(target_id=choices(target_ids), decision=choices(TARGET_DECISIONS),
                                                     reason=choices(TARGET_REASONS)))
    return fields(**properties)
