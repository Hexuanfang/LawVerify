"""当前准备缓存的分页读取、预览和原子编辑提交。"""

from copy import deepcopy
from collections import defaultdict
from datetime import datetime, timezone
from threading import Event

from document_review.claim_edits import apply_edit, claim_closure, claim_fragments, original_only_ids, plan_binding, validate_ledger
from document_review.claim_handoff import approved_choice, claim_binding, draft_claims, original_scope_blocks
from document_review.decomposition import PLAN_FILE, fingerprint, rebind_decomposition

from . import preparation
from .files import RequestError, encode, is_id


def unresolved_range_count(ranges):
    """同一原文内重叠或相接的待解析区间只计算一次，保留原始诊断记录。"""
    intervals = defaultdict(list)
    for row in ranges:
        key = (row["origin"], row.get("attachment_id"), row["block_id"])
        intervals[key].append((row["start"], row["end"]))
    count = 0
    for spans in intervals.values():
        end = None
        for left, right in sorted(spans):
            if end is None or left > end:
                count += 1
                end = right
            else:
                end = max(end, right)
    return count


def summary_binding(doc):
    upstream = doc[1].get("summary", {}).get("upstream") or {}
    return (upstream.get("decomposition") or {}).get("planBinding")


def saved_plan(workspace, request, upstream, restrictions, binding=None):
    """只读回看当前回执对应的拆解。新发现和运行时升级会改变下轮准备键。"""
    case_id, review = request["caseId"], request["review"]
    snapshot = workspace.latest(case_id)["snapshot"]
    document = next(row for row in snapshot["documents"] if row["id"] == review["documentId"])
    receipt = snapshot.get("harnessReceipts", {}).get(document["id"]) or {}
    saved = (receipt.get("claimReview") or {}).get("binding") or {}
    confirmed = upstream.get("confirmed") or {}
    generation = saved.get("index_generation")
    if (not generation or not saved.get("association_run_key") or saved.get("document_version") != review["hash"]
            or not confirmed or confirmed.get("claimConfirmationPending") or document.get("evidenceScopeStale")
            or confirmed.get("sourceInputsKey") != upstream.get("sourceInputsKey")
            or not confirmed.get("sourceInputsKey")):
        return None
    root = workspace.root / "cases" / case_id / "prepared"
    try:
        indexes = preparation.directory(root / "indexes")
        documents = preparation.directory(root / "documents")
    except (OSError, ValueError):
        return None
    index = next((item for path in indexes.iterdir() if preparation.is_digest(path.name)
                  and (item := preparation.cached(workspace, case_id, "indexes", path.name))
                  and item[1]["generation"] == generation), None)
    if not index:
        return None
    for path in documents.iterdir():
        if not preparation.is_digest(path.name):
            continue
        doc = preparation.cached(workspace, case_id, "documents", path.name)
        if not doc or doc[1].get("generation") != generation:
            continue
        cached_binding = summary_binding(doc)
        if not cached_binding or binding is not None and binding != cached_binding:
            continue
        associated = doc[0] / "associated"
        plan = preparation.read_json(associated / PLAN_FILE)
        identity = plan["input_identity"]
        if (plan.get("association", {}).get("run_key") != saved["association_run_key"]
                or identity.get("confirmed_context_digest") != fingerprint(confirmed)
                or identity.get("source_key") != upstream["sourceKey"]
                or identity.get("stage") != review["stage"] or identity.get("material_restrictions") != restrictions
                or identity.get("document_id") != document["id"] or identity.get("document_version") != review["hash"]
                or identity.get("case_id") != case_id or identity.get("index_generation") != generation
                or plan_binding(plan) != cached_binding):
            continue
        connections = preparation.read_json(associated / "connections.json")
        rebind_decomposition(plan, connections["snapshot"], connections["snapshot"], connections["scope"])
        return plan, associated, doc[1]["summary"]
    return None


def current_plan(workspace, request, *, read_only=False):
    _, _, _, index_key, doc_key, _, restrictions, upstream = preparation.inputs(workspace, request, Event())
    with workspace.lock():
        preparation.check_current(workspace, request, Event())
        index = preparation.cached(workspace, request["caseId"], "indexes", index_key)
        doc = preparation.cached(workspace, request["caseId"], "documents", doc_key) if doc_key else None
        query = request.get("claimPage") or {}
        readable = read_only and query.get("planBinding") and not any(k in query for k in ("targets", "editRevision", "supplementTaskIds"))
        current = doc and index and doc[1]["generation"] == index[1]["generation"]
        if readable and (not current or query["planBinding"] != summary_binding(doc)):
            saved = saved_plan(workspace, request, upstream, restrictions, query["planBinding"])
            if saved:
                return saved[:2]
        if not current:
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


def scope_claims(plan, ids):
    selected = set(ids)
    fragments = claim_fragments(plan)
    original_only = original_only_ids(plan)
    return [{"checkId": row["check_id"], "statement": row["statement"][:160], "truncated": len(row["statement"]) > 160,
             "state": row["state"], "originalOnly": row["check_id"] in original_only,
             "fragmentIds": sorted(fragments.get(row["check_id"], set()))} for row in plan["checks"] if row["check_id"] in selected]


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
            "unmapped_check_ids": sorted(cid for cid in closure if not mappings.get(cid)), "allow_expansion": allow_expansion,
            "affected_claims": scope_claims(plan, closure)}


def pending_edit_review(document, receipt):
    ledger = document.get("claimEdits") or {}
    binding = (receipt.get("claimReview") or {}).get("binding", {})
    scope = (receipt.get("reuse") or {}).get("claimSelection", {})
    return bool(ledger.get("revision") and receipt and (binding.get("edit_digest") != ledger.get("digest")
                or document.get("phase") == "awaiting" and scope.get("edit_revision") == ledger["revision"]))


def supplement_binding(snapshot, task):
    materials = {row.get('id'): row for row in snapshot['materials']}
    return [[key, (materials[key].get('file') or {}).get('hash', ''), materials[key].get('parseRevision') or 0,
             materials[key].get('evidenceScope') or 'auto', sorted(materials[key].get('evidenceExcludedPages') or [])]
            for key in sorted(task.get('attachments') or []) if key in materials]


def supplement_checked(snapshot, task, document_id):
    checked = (task.get("checked") or {}).get(document_id, {})
    return is_id(checked.get("runId")) and checked.get("binding") == supplement_binding(snapshot, task)


def pending_supplements(snapshot, document, receipt):
    if not receipt.get('historyRunId'):
        return []
    return [task for task in snapshot.get('supplementTasks', []) if task.get('attachments')
            and document['id'] in task.get('affectedDocuments', [])
            and not supplement_checked(snapshot, task, document['id'])]


def filing_supplement_sources(plan, document, task):
    """一审文书只在同一主张已批准的专项原件中查找，不放入普通证据索引。"""
    if task.get("documentId") != document["id"] or plan["input_identity"].get("stage") != "first_instance":
        return {}
    matches = [row for row in plan["checks"] if task.get("anchors") and row.get("anchors") == task["anchors"]]
    if len(matches) != 1:
        return {}
    check = matches[0]
    choice = (document.get("reviewContext") or {}).get("checks", {}).get(check["check_id"], {})
    draft = draft_claims(plan, {"candidates": []}, None)
    candidate = next((row for row in draft["candidates"] if row["candidate_id"] == check["check_id"]), None)
    if not candidate or not approved_choice(candidate, choice):
        return {}
    mapping = next((row for row in plan["dispatch_mapping"] if row["check_id"] == check["check_id"]), {})
    permitted = set(mapping.get("procedure_candidate_ids", ())).intersection(choice.get("procedureSourceIds", ()))
    sources = {}
    for row in plan.get("association", {}).get("candidate_catalog", []):
        if (row["source_channel"] == "PROCEDURE_AUTHORITY" and row["evidence_id"] in permitted
                and row["document_id"] in task["attachments"] and row["kind"] in ("民事起诉状", "证据清单")):
            sources.setdefault(row["document_id"], []).append(row["evidence_id"])
    return sources


def supplement_selection_scope(plan, document, receipt, snapshot, tasks, task_ids, max_fragments, manifest, *, allow_expansion=False, base=None, history=None):
    expected = sorted(task['id'] for task in tasks)
    if not isinstance(task_ids, list) or not expected or any(not is_id(key) for key in task_ids) or sorted(task_ids) != expected:
        raise RequestError('补证待办范围已变化，请重新确认定向重核。')
    materials = {row.get('id'): row for row in snapshot['materials']}
    included = {row['document_id'] for row in manifest['documents']}
    filings = {}
    for task in tasks:
        if not set(task["attachments"]).issubset(included):
            sources = filing_supplement_sources(plan, document, task)
            if sources:
                filings[task["id"]] = sources
        for key in task['attachments']:
            material = materials.get(key, {})
            if ((key not in included and key not in filings.get(task["id"], {}))
                    or material.get("evidenceScope") == "exclude" or material.get('status') not in {'ready', 'error'}
                    or not any(row.get('text', '').strip() for row in material.get('regions', []))):
                raise RequestError('补充凭证尚待解析或纳入证据范围，请先整理材料。')
    by_id = {row['check_id']: row for row in plan['checks']}
    mappings = {row['check_id']: row.get('fragment_id') for row in plan['dispatch_mapping']}
    # 原文或历史身份无法唯一绑定时，必须重新确认本份文书的完整范围。
    identity = plan['input_identity']
    selected = set()
    full = receipt.get('document', {}).get('sha256') != identity['document_version']
    if receipt.get('scope', {}).get('index_generation') != identity['index_generation']:
        # 只把有完整历史依赖的片段列为候选。执行前仍须重新匹配指纹和当前原件。
        previous = (history or {}).get('receipt', {})
        dependencies = (history or {}).get('dependencies', {}).get('fragments', {})
        full = full or not (history and history.get('status') in ('COMPLETE', 'PARTIAL')
                            and history.get('run_id') == receipt.get('historyRunId')
                            and history.get('document_id') == document['id']
                            and previous.get('claim_review') == receipt.get('claimReview')
                            and previous.get('scope') == receipt.get('scope')
                            and any(row.get('eligible') and (history['status'] == 'COMPLETE' or row.get('payment_source'))
                                    for row in dependencies.values()))
        selected.update(cid for cid, fid in mappings.items() if not dependencies.get(fid, {}).get('eligible')
                        or history and history.get('status') == 'PARTIAL' and not dependencies[fid].get('payment_source'))
    requested = set()
    for task in tasks:
        matches = [row['check_id'] for row in plan['checks'] if task.get('anchors') and row.get('anchors') == task['anchors']]
        if task.get('documentId') != document['id'] or len(matches) != 1 or not mappings.get(matches[0]):
            full = True
        else:
            requested.add(matches[0])
    selected.update(requested)
    affected = set(by_id) if full else claim_closure(plan, selected)
    fragments = claim_fragments(plan)
    required = set(max_fragments) if full else {fid for cid in affected for fid in fragments.get(cid, set())}
    required |= {mappings[cid] for cid in affected if mappings.get(cid)}
    if base:
        affected.update(base['affected_check_ids'])
        required.update(base['required_fragment_ids'])
        full = full or base.get('full_scope_required', False)
    if not required or not required <= set(max_fragments):
        full, required, affected = True, set(max_fragments), set(by_id)
    if not required:
        raise RequestError('当前文书没有可重核片段。')
    return {**(base or {}), 'requested_check_ids': sorted(requested | set((base or {}).get('requested_check_ids', []))),
            'affected_check_ids': sorted(affected), 'required_fragment_ids': sorted(required), 'max_fragment_ids': sorted(max_fragments),
            'unmapped_check_ids': sorted(cid for cid in affected if not mappings.get(cid)), 'full_scope_required': full,
            'allow_expansion': allow_expansion, 'affected_claims': scope_claims(plan, affected),
            'supplement_task_ids': expected, 'supplement_bindings': {task['id']: supplement_binding(snapshot, task) for task in tasks},
            **({'filing_supplements': filings} if filings else {})}


def supplement_history(workspace, case_id, receipt):
    from .review_history import ReviewHistory
    try:
        return ReviewHistory(workspace).read(case_id, receipt.get('historyRunId'))
    except RequestError:
        return None


def edit_selection_scope(plan, document, receipt, revision, max_fragments, *, allow_expansion=False):
    ledger = document.get("claimEdits") or {}
    if type(revision) is not int or revision != ledger.get("revision") or not receipt:
        raise RequestError("本轮主张调整身份已变化，请重新确认。")
    validate_ledger(ledger)
    binding = (receipt.get("claimReview") or {}).get("binding", {})
    base = binding.get("edit_revision", 0)
    if binding.get("edit_digest") == ledger["digest"]:
        previous = (receipt.get("reuse") or {}).get("claimSelection", {})
        if document.get("phase") != "awaiting" or previous.get("edit_revision") != revision:
            raise RequestError("本轮主张调整已经完成核验。")
        base = previous.get("base_edit_revision", 0)
    if type(base) is not int or not 0 <= base < revision:
        base = 0
    prefix = {"schemaVersion": 1, "revision": base, "operations": ledger["operations"][:base]}
    previous_binding_valid = (binding.get("edit_digest") == ledger["digest"] or not base and not binding.get("edit_digest")
                              or base > 0 and binding.get("edit_digest") == fingerprint(prefix))
    operations = ledger["operations"][base:]
    by_id = {row["check_id"]: row for row in plan["checks"]}
    affected = {cid for op in operations for cid in op.get("affectedCheckIds", [])}
    if not affected:
        affected = {row["checkId"] for op in operations for row in op.get("parents", [])}
    identity = plan["input_identity"]
    anchors = [anchor for op in operations for parent in op.get("parentAnchors", []) for anchor in parent["anchors"]]
    prior_rows = [row for row in (receipt.get("claimReview") or {}).get("checks", []) if row.get("check_id") in affected]
    anchors += [anchor for row in prior_rows for anchor in row.get("anchors", []) if isinstance(anchor, dict)
                and type(anchor.get("start")) is int and type(anchor.get("end")) is int]
    # 当前片段的真实原文交叠覆盖被移除、合并及已无法映射的旧主张。
    def overlaps(fragment, anchor):
        return (anchor.get("origin") == "WORKING_DOCUMENT" and anchor.get("block_id") == fragment.get("block_id")
                and anchor["start"] < fragment["end"] and fragment["start"] < anchor["end"])
    fragments = plan.get("association", {}).get("fragments", [])
    required = {fragment["fragment_id"] for fragment in fragments if any(overlaps(fragment, a) for a in anchors)}
    by_fragment = claim_fragments(plan)
    affected |= {cid for cid, ids in by_fragment.items() if required & ids}
    current_affected = claim_closure(plan, affected & by_id.keys())
    required |= {fid for cid in current_affected for fid in by_fragment.get(cid, set())}
    current = set(max_fragments)
    required |= {row["fragment_id"] for row in prior_rows if row.get("fragment_id") in current}
    stale = (not previous_binding_valid or receipt.get("document", {}).get("sha256") != identity["document_version"]
             or receipt.get("scope", {}).get("index_generation") != identity["index_generation"]
             or any(op["documentVersion"] != identity["document_version"] or op["indexGeneration"] != identity["index_generation"]
                    or op["editId"] in plan.get("manual_edits", {}).get("pending_edit_ids", []) for op in operations))
    full_scope = stale or not required or not required <= current
    if full_scope:
        required = current
        current_affected = set(by_id)
    if not required:
        raise RequestError("当前文书没有可重核的原文片段，请先重新准备。")
    mappings = {row["check_id"]: row.get("fragment_id") for row in plan["dispatch_mapping"]}
    decision_cache = receipt.get("claimDecisions") or {}
    if not isinstance(decision_cache, dict):
        decision_cache = {}
    reusable_decisions = [cid for cid, value in decision_cache.items() if not full_scope and cid in by_id and cid not in current_affected
                          and isinstance(value, dict) and value.get("decision") == "CONFIRMED" and value.get("claimBinding") == claim_binding(plan, by_id[cid])]
    return {"edit_revision": revision, "base_edit_revision": base, "requested_check_ids": sorted(affected & by_id.keys()),
            "affected_check_ids": sorted(current_affected), "required_fragment_ids": sorted(required),
            "unmapped_check_ids": sorted(cid for cid in current_affected if not mappings.get(cid)),
            "max_fragment_ids": sorted(current), "full_scope_required": bool(full_scope), "allow_expansion": allow_expansion,
            "affected_claims": scope_claims(plan, current_affected), "potential_reuse_decisions": len(reusable_decisions)}


def page(workspace, request):
    from document_review.upstream import check_candidates

    plan, associated = current_plan(workspace, request, read_only=True)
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
        snapshot = workspace.latest(request["caseId"])["snapshot"]
        document = next(row for row in snapshot["documents"] if row["id"] == request["review"]["documentId"])
        operations = (document.get("claimEdits") or {}).get("operations", [])
        receipt = workspace.latest(request["caseId"])["snapshot"].get("harnessReceipts", {}).get(document["id"], {})
    audits = {row["editId"]: {key: row[key] for key in ("editId", "action", "reason", "reviewer", "createdAt", "documentVersion", "indexGeneration")}
              for row in operations}
    scope = None
    if query.get("editRevision") is not None:
        scope = edit_selection_scope(plan, document, receipt, query["editRevision"],
                                     [row["id"] for row in preparation.read_json(associated / "connections.json")["blocks"]])
    elif query.get("targets") is not None:
        scope = selection_scope(plan, query["targets"])
        scope["max_fragment_ids"] = [row["id"] for row in preparation.read_json(associated / "connections.json")["blocks"]]
    if query.get('supplementTaskIds') is not None:
        manifest = preparation.inputs(workspace, request, Event())[0]
        scope = supplement_selection_scope(plan, document, receipt, snapshot, pending_supplements(snapshot, document, receipt),
                                           query['supplementTaskIds'], [row['id'] for row in preparation.read_json(associated / 'connections.json')['blocks']], manifest, base=scope,
                                           history=supplement_history(workspace, request['caseId'], receipt))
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
                   **({"originalScope": True} if row["check_id"] not in candidates and original_scope_blocks(plan, row["anchors"]) else {}),
                   **({"originalOnly": True} if row["check_id"] in original_only_ids(plan) else {}),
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
            "total": len(rows), "rows": result, "unresolvedRangeCount": unresolved_range_count(plan["review"].get("unresolved_ranges", [])),
            **({"selectionScope": scope} if scope else {})}


def preview(plan, request):
    edit = request.get("claimEdit", {})
    if edit.get("planBinding") != plan_binding(plan):
        raise RequestError("拆解预览已经过期，请刷新。")
    action, reason, reviewer = edit.get("action"), edit.get("reason"), edit.get("reviewer")
    if (action not in {"SPLIT", "MERGE", "ATTRIBUTION", "RENAME", "REMOVE", "RESTORE", "CONFIGURE"} or any(not isinstance(value, str) or not value.strip() or len(value) > limit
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
    elif action == "RENAME":
        title = raw_outputs[0].get("title") if len(raw_outputs) == 1 else None
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 160:
            raise RequestError("请填写有效的主张显示标题（最多 160 字）。")
        outputs = [{"title": title.strip()}]
    elif action == "CONFIGURE":
        from document_review.claim_handoff import approved_choice
        choice = raw_outputs[0].get("choice") if len(raw_outputs) == 1 else None
        target = targets[0]
        mapping = next((row for row in plan["dispatch_mapping"] if row["check_id"] == target["check_id"]), {})
        anchors = [{key: anchor[key] for key in ("start", "end", "quote")} for anchor in mapping.get("primary_anchor_refs", [])]
        candidate = {"anchors": anchors, "claim": {"binding": claim_binding(plan, target)}}
        if (target["state"] != "VERIFIED" or not anchors or not isinstance(choice, dict) or type(choice.get("approved")) is not bool
                or len(encode(choice)) > 32768 or choice.get("approved") and not approved_choice(candidate, choice)):
            raise RequestError("请核对当前主张的必要来源及原文绑定后再提交。")
        outputs = [{"choice": choice}]
    if "approveOutputs" in edit and type(edit["approveOutputs"]) is not bool:
        raise RequestError("主张批准方式无效。")
    identity = plan["input_identity"]
    operation = {"action": action, "reason": reason.strip(), "reviewer": reviewer.strip(),
                 "parents": [{"checkId": row["check_id"], "binding": claim_binding(plan, row)} for row in targets],
                 "outputs": outputs, "documentVersion": identity["document_version"],
                 "indexGeneration": identity["index_generation"], "basePlanDigest": plan["plan_digest"], "baseRevision": request["revision"],
                 "parentAnchors": [{"elementType": row["element_type"], "anchors": row["anchors"]} for row in targets],
                 **({"approveOutputs": True} if edit.get("approveOutputs") is True else {})}
    operation["editId"] = fingerprint(operation)
    try:
        if action == "RENAME":
            rebuilt, details = plan, {"affectedCheckIds": [], "outputs": targets, "displayOnly": True, "title": outputs[0]["title"]}
        else:
            rebuilt, details = apply_edit(plan, operation)
    except (ValueError, KeyError, TypeError, IndexError) as error:
        raise RequestError(str(error) if isinstance(error, ValueError) else "主张编辑选区无效。") from error
    details["outputs"] = [{**row, "binding": claim_binding(rebuilt, row)} for row in details["outputs"]]
    fragments = claim_fragments(plan)
    details["requiredFragmentIds"] = sorted({fid for cid in details["affectedCheckIds"] for fid in fragments.get(cid, set())})
    details["affectedClaims"] = list({row["checkId"]: row for row in [*scope_claims(plan, details["affectedCheckIds"]),
                                          *scope_claims(rebuilt, details["affectedCheckIds"])]}.values())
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
            if current and current["revision"] == request["revision"] + 1 and any(
                    entry.get("previewDigest") == request.get("claimEdit", {}).get("previewDigest") and entry.get("baseRevision") == request["revision"]
                    for entry in (doc.get("claimTitles") or {}).values()):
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
        if operation["action"] == "RENAME":
            target = operation["parents"][0]
            doc.setdefault("claimTitles", {})[target["checkId"]] = {"title": details["title"], "binding": target["binding"],
                "reason": operation["reason"], "reviewer": operation["reviewer"], "baseRevision": request["revision"],
                "previewDigest": details["previewDigest"], "createdAt": datetime.now(timezone.utc).isoformat()}
            workspace.save(request["caseId"], request["revision"], snapshot, current)
            return workspace.latest(request["caseId"])
        prior = doc.get("claimEdits") or {"operations": []}
        context = doc.get("reviewContext") or {}
        if context.get("confirmed") is not True:
            raise RequestError("请先确认本份文书核验方案。")
        approved_outputs = [{"checkId": row["check_id"], "binding": row["binding"],
                             **({"choice": operation["outputs"][0]["choice"]} if operation["action"] == "CONFIGURE" else {})} for row in details["outputs"]
                            if operation.get("approveOutputs") and row["state"] == "VERIFIED"]
        ledger = {"schemaVersion": 1, "revision": len(prior["operations"]) + 1,
                  "operations": [*prior["operations"], {**operation, "previewDigest": details["previewDigest"],
                  "createdAt": datetime.now(timezone.utc).isoformat(), "affectedCheckIds": details["affectedCheckIds"],
                  **({"approvedOutputs": approved_outputs} if approved_outputs else {})}]}
        ledger["digest"] = fingerprint(ledger)
        validate_ledger(ledger)
        doc["claimEdits"] = ledger
        if operation["action"] in {"REMOVE", "RESTORE", "CONFIGURE"}:
            titles = doc.get("claimTitles") or {}
            for row in details["outputs"]:
                prior_title = titles.get(row["check_id"])
                if prior_title and prior_title.get("binding") == operation["parents"][0]["binding"]:
                    prior_title["binding"] = row["binding"]
        doc["phase"] = "awaiting"
        prior_approval = context.get("claimApproval")
        if context.get("claimConfirmationPending") is not True:
            context["claimEditApprovalRevision"] = len(prior["operations"])
            if not isinstance(prior_approval, dict):
                prior_approval = {row["check_id"]: {"binding": claim_binding(plan, row), "decision": "confirmed"}
                                  for row in plan["checks"] if row["state"] == "VERIFIED"}
        context["claimConfirmationPending"] = True
        context["claimApproval"] = {key: value for key, value in (prior_approval or {}).items() if key not in details["affectedCheckIds"]}
        context["checks"] = {key: value for key, value in context.get("checks", {}).items() if key not in details["affectedCheckIds"]}
        context["specialties"] = {
            key: value for key, value in context.get("specialties", {}).items()
            if value.get("checkId") not in details["affectedCheckIds"]
            and not any(check in details["affectedCheckIds"] for check in value.get("requiredCheckIds") or [])
        }
        # 规则主张变更时，同一争点的涵摄及类案授权不能沿用。
        for key, value in list(context["specialties"].items()):
            params = value.get("parameters") or value.get("comparison")
            rule = params.get("ruleSpecialtyId") if isinstance(params, dict) else None
            if isinstance(rule, str) and rule and rule not in context["specialties"]:
                del context["specialties"][key]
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
