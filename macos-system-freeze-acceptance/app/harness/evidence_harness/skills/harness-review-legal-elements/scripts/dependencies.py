from graphlib import CycleError, TopologicalSorter

from evidence_harness.core.contracts import get_array, get_text, require
from evidence_harness.core.service_contracts import fields
from evidence_harness.verification.verified_facts import verified_fact


def check_dependencies(context, key, plan, run):
    code = "INVALID_ARGUMENT_PROFILE"
    nodes = {}
    graph = {}
    for row in get_array(plan, code, 120):
        item = fields(row, code, ("id", "kind", "requires"), ("fact_id",))
        node = get_text(item["id"], code, 160)
        kind = get_text(item["kind"], code, 20)
        require(node not in nodes and kind in {"request", "rule", "fact", "evidence", "conclusion", "value"}, code)
        nodes[node] = item
        graph[node] = [get_text(dependency, code, 160) for dependency in get_array(item["requires"], code, 25)]

    issues = []
    fact_status = {}
    for node, item in nodes.items():
        missing = [dependency for dependency in graph[node] if dependency not in nodes]
        if missing:
            issues.append({"node_id": node, "reason": "MISSING_PREMISE", "dependencies": missing})
        if item["kind"] == "fact":
            fact_id = get_text(item.get("fact_id"), code, 160)
            result = verified_fact(context, run, fact_id)
            fact_status[node] = result
            if result["status"] != "VERIFIED":
                issues.append({"node_id": node, "reason": "FACT_NOT_SUPPORTED", "fact": result})
    try:
        order = tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        issues.append({"node_id": error.args[1][0], "reason": "CYCLE_REVIEW_REQUIRED", "dependencies": error.args[1]})
    else:
        blocked = {item["node_id"] for item in issues}
        for node in order:
            if node in nodes and node not in blocked:
                unavailable = [dependency for dependency in graph[node] if dependency in blocked]
                if unavailable:
                    blocked.add(node)
                    issues.append({"node_id": node, "reason": "PREMISE_NOT_READY", "dependencies": unavailable})
    return {"argument_id": key, "status": "REVIEW_REQUIRED" if issues else "NO_CONFIGURED_GAP_FOUND",
            "issues": issues, "facts": fact_status}
