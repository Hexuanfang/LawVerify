"""独立校验 D5 放行清单、来源授权与关系完整性。"""
from collections import defaultdict


def validate_final_graph(plan):
    from document_review.decomposition_normalization import values

    checks = {row["check_id"]: row for row in plan["checks"]}
    groups = {row["group_id"]: row for row in plan["groups"]}
    relations = {row["relation_id"]: row for row in plan["relations"]}
    requirements = {row["requirement_id"]: row for row in plan["source_requirements"]}
    if any(len(mapping) != len(plan[name]) for mapping, name in ((checks, "checks"), (groups, "groups"), (relations, "relations"), (requirements, "source_requirements"))):
        raise ValueError("D5 派生对象 ID 重复")
    scopes = {"DOCUMENT": "CURRENT_DOCUMENT", "CASE_EVIDENCE": "CURRENT_CASE_EVIDENCE",
              "PROCEDURE_SOURCE": "CURRENT_CASE_PROCEDURE", "STATUTE": "AUTHORIZED_LEGAL_SOURCE", "PRECEDENT": "AUTHORIZED_LEGAL_SOURCE"}
    by_check_requirements, by_check_groups, by_check_relations = defaultdict(set), defaultdict(set), defaultdict(set)
    for rid, requirement in requirements.items():
        by_check_requirements[requirement["check_id"]].add(rid)
    for gid, group in groups.items():
        for cid in group["member_check_ids"]:
            by_check_groups[cid].add(gid)
    for rid, relation in relations.items():
        by_check_relations[relation["source_check_id"]].add(rid)
        by_check_relations[relation["target_check_id"]].add(rid)
    for cid, row in checks.items():
        actual_requirements = by_check_requirements[cid]
        if (set(row["source_requirements"]) != actual_requirements or not any(requirements[rid]["source_kind"] == "DOCUMENT" and requirements[rid]["required"] for rid in actual_requirements) or
                set(row["group_ids"]) != by_check_groups[cid] or set(row["relations"]) != by_check_relations[cid]):
            raise ValueError("D5 主张派生对象引用不闭合")
    for group in groups.values():
        if (not group["member_check_ids"] or len(set(group["member_check_ids"])) != len(group["member_check_ids"]) or
                any(cid not in checks or checks[cid]["region_id"] != group["region_id"] for cid in group["member_check_ids"]) or
                group["target_check_id"] is not None and group["target_check_id"] not in group["member_check_ids"]):
            raise ValueError("D5 主张组成员或目标无效")
    for relation in relations.values():
        a, b = checks.get(relation["source_check_id"]), checks.get(relation["target_check_id"])
        if not a or not b or a is b or a["region_id"] != b["region_id"]:
            raise ValueError("D5 关系目标无效")
    permissions = plan["input_identity"]["legal_permissions"]
    for requirement in requirements.values():
        if (requirement["check_id"] not in checks or scopes.get(requirement["source_kind"]) != requirement["source_scope"] or
                requirement["source_kind"] == "STATUTE" and not permissions["statutes"] and requirement["state"] != "PERMISSION_REQUIRED"):
            raise ValueError("D5 来源计划范围或许可无效")
        if requirement["source_kind"] == "PRECEDENT":
            cases = values(checks[requirement["check_id"]], "case_number")
            authorized = bool(cases) and all(permissions["guiding_cases"] if case.startswith("指导案例") else case in permissions["external_case_numbers"] for case in cases)
            if not authorized and requirement["state"] != "PERMISSION_REQUIRED":
                raise ValueError("D5 案例来源许可无效")
        if requirement["source_kind"] == "PROCEDURE_SOURCE" and not plan["input_identity"]["procedure_sources"] and requirement["state"] != "SOURCE_SCOPE_UNCONFIRMED":
            raise ValueError("D5 专项来源范围未获确认")
    if set(plan["review"]["released_check_ids"]) != {cid for cid, row in checks.items() if row["state"] == "VERIFIED"} or plan["dispatch_mapping"]:
        raise ValueError("D5 放行清单无效")
