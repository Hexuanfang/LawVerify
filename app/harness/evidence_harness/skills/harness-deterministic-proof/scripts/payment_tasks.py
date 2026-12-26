"""桌面 D7 单笔交易预核。仅从已放行主张和同代授权索引构造可回查的证明。"""
from collections import defaultdict
from dataclasses import asdict
from importlib import import_module

from ....core.payment_records import PAYMENT_SOURCE_KINDS, payment_record
from ....runtime.tasks import TaskGraph, TaskSpec

from document_review.indexing import get_json
from ....runtime.skill_runtime import invoke_skill
from document_review.claim_handoff import validate_draft_binding
from document_review.decomposition import PLAN_FILE, fingerprint
from document_review.decomposition_association import ordinary_allowed, ordinary_guard, verify_association_sources


_lookup = import_module("...harness-evidence-retrieval.scripts.transactions", __package__)
scan_payment_rows = _lookup.scan_payment_rows
unique_payment_row = _lookup.unique_payment_row
payment_retrieval = _lookup.payment_retrieval


def payment_tasks(work, connections, authority, catalog, profile, anchors):
    """只处理一段一项、完整原文锚点和唯一已确认原件。其他任务继续走常规核验。"""
    folder = work / "associated"
    path = folder / PLAN_FILE
    if not path.is_file() or "facts" not in (profile or {}).get("review_categories", ["facts"]):
        return {}
    plan = get_json(path)
    association = plan.get("association")
    if not association or association["state"] == "UNAVAILABLE" or plan["review"].get("unresolved_ranges"):
        return {}
    source = get_json(folder / "case.snapshot.json")
    scope = connections["scope"]
    if source["snapshot"] != asdict(authority.snapshot) or plan["snapshot"] != source["snapshot"]:
        return {}
    index = work / "index.sqlite"
    verify_association_sources(plan, scope, index, source)
    validate_draft_binding(plan, get_json(folder / "review-plan.json"))
    blocks = {row["id"]: row for row in connections["blocks"]}
    checks = {row["check_id"]: row for row in plan["checks"]}
    requirements = {row["requirement_id"]: row for row in plan["source_requirements"]}
    counts = defaultdict(int)
    for mapping in plan["dispatch_mapping"]:
        counts[mapping["fragment_id"]] += 1
    selected = {}
    for mapping in plan["dispatch_mapping"]:
        fid = mapping["fragment_id"]
        if fid not in anchors or counts[fid] != 1 or mapping["mapping_state"] != "EXACT":
            continue
        block = blocks[fid]
        check = checks[mapping["check_id"]]
        if (block.get("initial_evidence_omitted") or block.get("verification_error")
                or check["state"] != "VERIFIED" or check["element_type"] != "E-FACT"
                or check["polarity"] != "AFFIRM" or check["modality"] != "ASSERTED"
                or check["group_ids"] or check["relations"] or len(check["anchors"]) != 1):
            continue
        required = [requirements[key] for key in check["source_requirements"]]
        if (len(required) != 2 or {row["source_kind"] for row in required} != {"DOCUMENT", "CASE_EVIDENCE"}
                or any(row["missing_inputs"] or row["account"] or row["channel"] for row in required)):
            continue
        text = block["text"]
        target = payment_record(text)
        if (not target or check["anchors"][0]["quote"].rstrip("。.") != text.rstrip("。.")
                or check["statement"].rstrip("。.") != text.rstrip("。.")):
            continue
        selected[fid] = (target, block, check["check_id"])
    if not selected:
        return {}
    documents = {row["path"]: row for row in plan["input_identity"]["materials"]}
    banned, excluded = ordinary_guard(index, scope, documents, plan["input_identity"], source,
                                     association["input_identity"]["retrieval"].get("own_cases", {}))

    def scan(_, inputs):
        return scan_payment_rows(index, scope, (target for target, _, _ in selected.values()))

    def prove(fid, inputs):
        target, block, check_id = selected[fid]
        row = unique_payment_row(target, inputs[0])
        if row is None:
            return None
        path, position, body = row["source"], row["position"], row["body"]
        doc = catalog.by_path.get(path)
        material = authority.materials.get(doc.document_id) if doc else None
        if (not material or material.document != doc or material.kind not in PAYMENT_SOURCE_KINDS
                or material.subject and material.subject != target.identity[0]):
            return None
        candidates = [row for row in block["citations"]["evidence"]
                      if row["evidence_id"] in block["initial_evidence_ids"] and row["path"] == path
                      and row["locator"]["location"]["position"] == position and row["text"] == body]
        if len(candidates) != 1 or not ordinary_allowed(candidates[0], banned, excluded):
            return None
        item = catalog.initial.get(candidates[0]["evidence_id"])
        if not item or item.document != doc or item.text != body or item.locator != candidates[0]["locator"]:
            return None
        return check_id, block["text"], item

    from document_review.task_flow import current
    flow = current()
    actions = {"F5.scan": scan, "F6.prove": prove}
    graph = (flow.graph(actions, after=("D6",)) if flow else
             TaskGraph(fingerprint([association["run_key"], profile, scope]), actions))
    tasks = {"index": TaskSpec("F5.scan", fingerprint([scope, association["run_key"], sorted(selected)]))}
    tasks.update({fid: TaskSpec("F6.prove", fid, ("index",)) for fid in selected})
    results = graph.run(tasks)
    proofs = {fid: results[fid] for fid in selected if results[fid] is not None}
    sources = invoke_skill("F9", "audit", index, scope, (value[2].public() for value in proofs.values()))
    verified = {fid: proof for fid, proof in proofs.items()
                if sources.get(proof[2].evidence_id, {}).get("evidence") == {**proof[2].public(), "path": proof[2].document.path}}
    if flow:
        flow.verified_inputs({fid: graph.identities[fid] for fid in verified})
    return verified
