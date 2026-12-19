"""当前准备缓存的分页读取、预览和原子编辑提交。"""

from copy import deepcopy
from datetime import datetime, timezone
from threading import Event

from document_review.claim_edits import apply_edit, claim_closure, claim_fragments, plan_binding, validate_ledger
from document_review.claim_handoff import claim_binding
from document_review.decomposition import PLAN_FILE, fingerprint, rebind_decomposition

from . import preparation
from .files import RequestError


def current_plan(workspace, request):
    _, _, _, index_key, doc_key, _, _, _ = preparation.inputs(workspace, request, Event())
    with workspace.lock():
        preparation.check_current(workspace, request, Event())
        index = preparation.cached(workspace, request["caseId"], "indexes", index_key)
        doc = preparation.cached(workspace, request["caseId"], "documents", doc_key) if doc_key else None
        if not doc or not index or doc[1]["generation"] != index[1]["generation"]:
            raise RequestError("当前拆解结果尚未准备，请重新准备文书。")
        associated = doc[0] / "associated"
        plan = preparation.read_json(associated / PLAN_FILE)
        connections = preparation.read_json(associated / "connections.json")
        rebind_decomposition(plan, connections["snapshot"], connections["snapshot"], connections["scope"])
        if (plan["input_identity"]["document_version"] != request["review"]["hash"]
                or plan["input_identity"]["document_id"] != request["review"]["documentId"]
                or plan["input_identity"]["case_id"] != request["caseId"]
                or plan["input_identity"]["index_generation"] != index[1]["generation"]):
            raise RequestError("当前文书版本已变化，请重新准备。")
        return plan, associated


def target_rows(plan, targets):
    if not isinstance(targets, list) or not 1 <= len(targets) <= 20:
        raise RequestError("请选择 1 至 20 项当前主张。")
    by_id = {row["check_id"]: row for row in plan["checks"]}
    result = []
    for target in targets:
        row = by_id.get(target.get("checkId")) if isinstance(target, dict) else None
        if not row or target.get("binding") != claim_binding(plan, row) or row in result:
            raise RequestError("主张已变化或重复，请刷新后重新选择。")
        result.append(row)
    return result


def selection_scope(plan, targets, *, allow_expansion=False):
    rows = target_rows(plan, targets)
    selected = {row["check_id"] for row in rows}
    closure = claim_closure(plan, selected)
    mappings = {row["check_id"]: row.get("fragment_id") for row in plan["dispatch_mapping"]}
    if any(not mappings.get(cid) for cid in selected):
        raise RequestError("指定主张尚未放行或无法映射片段，请先完成主张确认。")
    fragments = claim_fragments(plan)
    return {"requested_check_ids": sorted(selected), "affected_check_ids": sorted(closure),
            "required_fragment_ids": sorted({fragment for cid in closure for fragment in fragments.get(cid, set())} |
                                            {mappings[cid] for cid in closure if mappings.get(cid)}),
            "unmapped_check_ids": sorted(cid for cid in closure if not mappings.get(cid)), "allow_expansion": allow_expansion}


def page(workspace, request):
    from document_review.upstream import check_candidates

    plan, associated = current_plan(workspace, request)
    query = request.get("claimPage", {})
    binding = plan_binding(plan)
    if query.get("planBinding") not in (None, binding):
        raise RequestError("拆解清单已更新，请刷新。")
    offset, limit = query.get("offset", 0), query.get("limit", 50)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise RequestError("分页范围无效。")
    kind = query.get("kind", "claims")
    with workspace.lock():
        preparation.check_current(workspace, request, Event())
        document = next(row for row in workspace.latest(request["caseId"])["snapshot"]["documents"] if row["id"] == request["review"]["documentId"])
        operations = (document.get("claimEdits") or {}).get("operations", [])
    audits = {row["editId"]: {key: row[key] for key in ("editId", "action", "reason", "reviewer", "createdAt", "documentVersion", "indexGeneration")}
              for row in operations}
    scope = None
    if query.get("targets") is not None:
        scope = selection_scope(plan, query["targets"])
        scope["max_fragment_ids"] = [row["id"] for row in preparation.read_json(associated / "connections.json")["blocks"]]
    if kind == "claims":
        rows = plan["checks"]
        search = query.get("query", "")
        state = query.get("state", "all")
        if not isinstance(search, str) or len(search) > 300 or state not in {"all", "VERIFIED", "UNRESOLVED"}:
            raise RequestError("主张筛选无效。")
        rows = [row for row in rows if (state == "all" or row["state"] == state) and search.lower() in
                (row["statement"] + " " + str(row.get("speaker") or "") + " " + row["element_type"]).lower()]
        current = rows[offset:offset + limit]
        ids = {row["check_id"] for row in current}
        draft_path = associated / "review-plan.json"
        candidates = {}
        if draft_path.is_file():
            draft = preparation.read_json(draft_path)
            draft["candidates"] = [row for row in draft["candidates"] if row["candidate_id"] in ids]
            catalog = preparation.read_json(associated / "case.catalog.json")
            blocks = preparation.read_json(associated / "connections.json")["blocks"]
            candidates = {row["candidate_id"]: row for row in check_candidates(draft, blocks, decomposition=plan, initial=catalog["initial_evidence"])}
        dispatch = {row["check_id"]: row for row in plan["dispatch_mapping"]}
        result = [{**row, "binding": claim_binding(plan, row), "candidate": candidates.get(row["check_id"]),
                   **({"editAudit": audits[row["manual_edit_id"]]} if row.get("manual_edit_id") in audits else {}),
                   "fragmentId": dispatch.get(row["check_id"], {}).get("fragment_id")} for row in current]
    else:
        sections = {"unresolved": plan["review"].get("unresolved_ranges", []), "missing": plan["missing_fields"],
                    "relations": plan["relations"], "groups": plan["groups"], "sources": plan["source_requirements"],
                    "edits": [audit | {"state": "UNRESOLVED" if audit["editId"] in binding.get("pending_edit_ids", []) else "RECORDED",
                                       "affectedCheckIds": row.get("affectedCheckIds", [])} for row in operations for audit in [audits[row["editId"]]]]}
        if kind not in sections:
            raise RequestError("拆解清单类型无效。")
        rows = sections[kind]
        if query.get("checkId"):
            cid = query["checkId"]
            rows = [row for row in rows if cid in [row.get("check_id"), row.get("source_check_id"), row.get("target_check_id"),
                                                  *row.get("member_check_ids", [])]]
        result = rows[offset:offset + limit]
    return {"revision": request["revision"], "planBinding": binding, "kind": kind, "offset": offset,
            "total": len(rows), "rows": result, **({"selectionScope": scope} if scope else {})}


def preview(plan, request):
    edit = request.get("claimEdit", {})
    if edit.get("planBinding") != plan_binding(plan):
        raise RequestError("拆解预览已经过期，请刷新。")
    action, reason, reviewer = edit.get("action"), edit.get("reason"), edit.get("reviewer")
    if (action not in {"SPLIT", "MERGE", "ATTRIBUTION"} or any(not isinstance(value, str) or not value.strip() or len(value) > limit
            for value, limit in ((reason, 2000), (reviewer, 160)))):
        raise RequestError("请填写有效的编辑方式、理由及复核人。")
    targets = target_rows(plan, edit.get("targets"))
    if (action == "MERGE" and len(targets) < 2) or (action != "MERGE" and len(targets) != 1):
        raise RequestError("拆分、归属纠正请选择一项，合并请选择两项以上。")
    raw_outputs = edit.get("outputs", [])
    if not isinstance(raw_outputs, list) or any(not isinstance(row, dict) for row in raw_outputs):
        raise RequestError("主张编辑输出无效。")
    outputs = []
    if action == "SPLIT":
        allowed_keys = {"origin", "block_id", "start", "end", "quote", "attachment_id", "document_version", "attachment_region_id", "location"}
        for row in raw_outputs:
            anchors = row.get("anchors")
            if not isinstance(anchors, list) or any(not isinstance(a, dict) for a in anchors):
                raise RequestError("主张编辑选区无效。")
            outputs.append({"anchors": [{key: value for key, value in a.items() if key in allowed_keys} for a in anchors]})
    elif action == "ATTRIBUTION":
        outputs = [{"speaker": row.get("speaker")} for row in raw_outputs]
    identity = plan["input_identity"]
    operation = {"action": action, "reason": reason.strip(), "reviewer": reviewer.strip(),
                 "parents": [{"checkId": row["check_id"], "binding": claim_binding(plan, row)} for row in targets],
                 "outputs": outputs, "documentVersion": identity["document_version"],
                 "indexGeneration": identity["index_generation"], "basePlanDigest": plan["plan_digest"], "baseRevision": request["revision"],
                 "parentAnchors": [{"elementType": row["element_type"], "anchors": row["anchors"]} for row in targets]}
    operation["editId"] = fingerprint(operation)
    try:
        rebuilt, details = apply_edit(plan, operation)
    except (ValueError, KeyError, TypeError, IndexError) as error:
        raise RequestError(str(error) if isinstance(error, ValueError) else "主张编辑选区无效。") from error
    details["outputs"] = [{**row, "binding": claim_binding(rebuilt, row)} for row in details["outputs"]]
    details["previewDigest"] = fingerprint({"operation": operation, "result": details})
    return operation, details


def edit(workspace, request):
    if request["op"] == "commitClaimEdit":
        # 成功响应丢失时允许同一预览重试，不能重复追加。
        with workspace.lock():
            current = workspace.latest(request["caseId"])
            doc = next((row for row in current["snapshot"]["documents"] if row["id"] == request["review"]["documentId"]), {}) if current else {}
            latest = (doc.get("claimEdits") or {}).get("operations", [])
            if current and current["revision"] == request["revision"] + 1 and latest and latest[-1].get("previewDigest") == request.get("claimEdit", {}).get("previewDigest") and latest[-1].get("baseRevision") == request["revision"]:
                return current
    plan, _ = current_plan(workspace, request)
    operation, details = preview(plan, request)
    if request["op"] == "previewClaimEdit":
        return details
    if request["claimEdit"].get("previewDigest") != details["previewDigest"]:
        raise RequestError("编辑预览与提交不一致，请重新预览。")
    with workspace.lock():
        preparation.check_current(workspace, request, Event())
        current = workspace.latest(request["caseId"])
        snapshot = deepcopy(current["snapshot"])
        doc = next(row for row in snapshot["documents"] if row["id"] == request["review"]["documentId"])
        prior = doc.get("claimEdits") or {"operations": []}
        ledger = {"schemaVersion": 1, "revision": len(prior["operations"]) + 1,
                  "operations": [*prior["operations"], {**operation, "previewDigest": details["previewDigest"],
                  "createdAt": datetime.now(timezone.utc).isoformat(), "affectedCheckIds": details["affectedCheckIds"]}]}
        ledger["digest"] = fingerprint(ledger)
        validate_ledger(ledger)
        doc["claimEdits"] = ledger
        doc["phase"] = "awaiting"
        context = doc.get("reviewContext") or {}
        context["checks"] = {key: value for key, value in context.get("checks", {}).items() if key not in details["affectedCheckIds"]}
        context["specialties"] = {key: value for key, value in context.get("specialties", {}).items() if value.get("checkId") not in details["affectedCheckIds"]}
        if doc.get("reviewContext") is not None:
            doc["reviewContext"] = context
        receipt = snapshot.get("harnessReceipts", {}).get(doc["id"], {})
        if receipt:
            receipt["claimDecisions"] = {key: value for key, value in receipt.get("claimDecisions", {}).items() if key not in details["affectedCheckIds"]}
        for item in doc["items"]:
            if any(claim.get("check_id") in details["affectedCheckIds"] and claim.get("fragment_id") == item.get("fragmentId")
                   for claim in (receipt.get("claimReview") or {}).get("checks", [])):
                item.update(status="pending", step=None, confirmedRefs=[])
        workspace.save(request["caseId"], request["revision"], snapshot, current, claim_edit=True)
        return workspace.latest(request["caseId"])
