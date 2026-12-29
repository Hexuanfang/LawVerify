from collections import Counter
from hashlib import sha256
import json
import os
import sqlite3
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic

from harness.evidence_harness.runtime.tasks import TaskGraph, TaskSpec
from .association import get_json, json_bytes, source_catalog
from .coverage import coverage_report, validate_anchors
from .review_plan import report_plan


MAX_RESPONSE = 16 * 1024 * 1024
BATCH_SIZE = 4
HEAVY_FRAGMENT_CHARS = 180
MAX_BATCH_FRAGMENT_CHARS = 300
DESKTOP_BATCH_TIMEOUT = 120
DESKTOP_PROCESS_GRACE = 60


def review_batches(items):
    """复杂片段独享 Harness 的运行期限，短片段仍按原文顺序合批。"""
    current, length = [], 0
    for item in items:
        size = len(item.get("fragment", item.get("text", "")))
        if size >= HEAVY_FRAGMENT_CHARS:
            if current:
                yield current
                current, length = [], 0
            yield [item]
            continue
        if current and (len(current) >= BATCH_SIZE or length + size > MAX_BATCH_FRAGMENT_CHARS):
            yield current
            current, length = [], 0
        current.append(item)
        length += size
    if current:
        yield current


def desktop_document_timeout(fragments):
    batches = ((fragments + BATCH_SIZE - 1) // BATCH_SIZE if isinstance(fragments, int)
               else sum(1 for _ in review_batches(fragments)))
    return max(275, batches * DESKTOP_BATCH_TIMEOUT + 60)


def response_object(raw):
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("INVALID_HARNESS_RESPONSE")
    return value


def response_error(value, status):
    code = value.get("error", "")
    if isinstance(code, str) and code.isascii() and code.replace("_", "").isalnum() and len(code) <= 80:
        return ValueError(code)
    return ValueError(f"HARNESS_HTTP_{status}")


def stream_result(response, progress):
    event, data, size = "", [], 0
    while line := response.readline(MAX_RESPONSE + 1):
        if len(line) > MAX_RESPONSE:
            raise ValueError("HARNESS_RESPONSE_TOO_LARGE")
        line = line.rstrip(b"\r\n")
        if line.startswith(b"event:"):
            event = line[6:].strip().decode("ascii")
        elif line.startswith(b"data:"):
            size += len(line) + 1
            if size > MAX_RESPONSE:
                raise ValueError("HARNESS_RESPONSE_TOO_LARGE")
            data.append(line[5:].removeprefix(b" "))
        elif not line:
            if data:
                frame = response_object(b"\n".join(data))
                if event == "progress":
                    progress(frame)
                elif event == "result":
                    result = frame.get("result")
                    run_id = frame.get("run_id")
                    if not isinstance(run_id, str) or not run_id or not isinstance(result, dict) or result.get("run_id") != run_id:
                        raise ValueError("INVALID_HARNESS_RESPONSE")
                    return result
                elif event == "error":
                    raise response_error(frame, frame.get("http_status", 500))
            event, data, size = "", [], 0
    raise ValueError("HARNESS_STREAM_INTERRUPTED")


def request_review(port, token, timeout, payload, *, progress=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        if progress is not None:
            headers["Accept"] = "text/event-stream"
            headers["X-Harness-Model-Output"] = "1"
        connection.request("POST", "/v2/verify", json_bytes(payload), headers)
        response = connection.getresponse()
        media_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        if progress is not None and response.status == 200 and media_type == "text/event-stream":
            return stream_result(response, progress)
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ValueError("HARNESS_RESPONSE_TOO_LARGE")
        value = response_object(raw)
        if response.status != 200:
            raise response_error(value, response.status)
        return value
    except (OSError, HTTPException) as error:
        raise ValueError("HARNESS_UNAVAILABLE") from error
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("INVALID_HARNESS_RESPONSE") from error
    finally:
        connection.close()


def failed(fragment_id, reason, status="INCOMPLETE"):
    return {"fragment_id": fragment_id, "conclusion": {"status": status}, "error": reason}


def make_receipt(connections, scope, results, batch_runs, inventory, text, review_mapping, draft, *, partial=False):
    blocks = connections["blocks"]
    snapshot = connections["snapshot"]
    completed = {block["id"]: results.get(block["id"], failed(block["id"], "DOCUMENT_REVIEW_INTERRUPTED"))
                 for block in blocks}
    items = [{"fragment_id": block["id"], "text": block["text"], "position": block["segments"][0],
              "result": completed[block["id"]]} for block in blocks]
    counts = dict(Counter(item["result"]["conclusion"]["status"] for item in items))
    incomplete = (partial or bool(inventory and inventory.get("blocked_reason"))
                  or bool({"INCOMPLETE", "INVALID_INPUT"} & counts.keys()))
    result = {"document": {"name": connections["file"], "sha256": connections["sha256"]},
              "procedure": connections["procedure"], "snapshot": snapshot, "scope": scope,
              "summary": {"total": len(items), "counts": counts, "complete": not incomplete}, "batches": batch_runs,
              "items": items, "limitations": connections["limitations"]}
    if draft is not None or review_mapping is not None:
        result["review_plan"] = report_plan(review_mapping, draft, snapshot, completed)
    if inventory is not None or draft is not None:
        result["coverage"] = coverage_report(inventory, text, completed, result.get("review_plan"))
    return result, incomplete


def publish_receipt(path, value, *, replace_existing=False, compact=False):
    staged = None
    try:
        with NamedTemporaryFile(prefix=".verification-", dir=path.parent, delete=False) as temporary:
            staged = Path(temporary.name)
            temporary.write(json_bytes(value, compact=compact))
            temporary.flush()
            os.fsync(temporary.fileno())
        if replace_existing:
            os.replace(staged, path)
        elif os.name == "nt":
            staged.rename(path)
        else:
            os.link(staged, path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def finish(work, port, token, timeout, output=None, transport=request_review, *, progress=None, review_mapping=None,
           document_timeout=None, case_aggregate=None, reused_results=None, reuse_report=None, batch_workers=1,
           on_checkpoint=None, dispatch_guard=None, shared_audit=False, on_published=None,
           defer_checkpoint_audit=None, research=None, completion=None):
    if len(token) < 24 or any(not 33 <= ord(character) <= 126 for character in token):
        raise ValueError("请设置至少 24 个可见 ASCII 字符的 HARNESS_SERVICE_TOKEN。")
    work = work.resolve(strict=True)
    output = output or work / "final.json"
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError("请为核验结果指定一个尚不存在的文件。")
    connections = get_json(work / "associated" / "connections.json")
    scope, _ = source_catalog(work / "index.sqlite")
    if connections["scope"] != scope:
        raise ValueError("当前索引代次与关联结果不符，请重新关联。")
    snapshot = connections["snapshot"]
    inventory_path = work / "associated" / "coverage-inventory.json"
    inventory = get_json(inventory_path) if inventory_path.is_file() else None
    blocked = bool(inventory and inventory.get("blocked_reason"))
    text = "" if blocked or inventory is None else get_json(work / "associated" / "case.snapshot.json")["text"]
    anchors = validate_anchors(inventory, snapshot, text, connections["blocks"])
    deadline = monotonic() + document_timeout if document_timeout is not None else None
    plan_path = work / "associated" / "review-plan.json"
    draft = get_json(plan_path) if plan_path.is_file() else None
    from .decomposition import PLAN_FILE
    from .decomposition_association import verify_association_sources
    from .claim_handoff import validate_draft_binding
    from harness.evidence_harness.runtime.skill_runtime import invoke_skill

    decomposition_path = work / "associated" / PLAN_FILE
    decomposition = get_json(decomposition_path) if decomposition_path.is_file() else None
    authority_path = work / "associated" / "case.snapshot.json"
    authority_data = get_json(authority_path) if authority_path.is_file() else None
    if decomposition is not None:
        if decomposition["snapshot"] != snapshot or decomposition["input_identity"]["document_version"] != connections["sha256"]:
            raise ValueError("主张拆解与核验稿件身份不一致。")
        if "association" in decomposition:
            verify_association_sources(decomposition, scope, work / "index.sqlite", authority_data)
            validate_draft_binding(decomposition, draft)
    checkpoint = work / ".verification-partial.json" if deadline is not None else None
    if checkpoint is not None and (checkpoint.exists() or checkpoint.is_symlink()):
        raise ValueError("当前核验已有检查点，请使用独立运行目录。")
    envelope = {"schema_version": 2, **connections["procedure"], "snapshot": snapshot}
    if connections["event_date"]:
        envelope["event_date"] = connections["event_date"]
    results, pending, batch_runs = {}, [], []
    blocks = connections["blocks"]
    for index, block in enumerate(blocks, 1):
        fragment_id = block["id"]
        if progress is not None:
            progress({"kind": "fragment", "id": fragment_id, "number": index, "total": len(blocks),
                      "bodyIndex": block["segments"][0]["body_index"], "text": block["text"][:120]})
        if block.get("verification_error"):
            results[fragment_id] = failed(fragment_id, block["verification_error"], "INVALID_INPUT")
            if progress is not None:
                report_result(progress, results[fragment_id])
            continue
        if reused_results and fragment_id in reused_results:
            results[fragment_id] = reused_results[fragment_id]
            if progress is not None:
                report_result(progress, results[fragment_id])
            continue
        selected = (review_mapping or {}).get("items", {}).get(fragment_id)
        evidence_ids = block["initial_evidence_ids"]
        if selected:
            evidence_ids = list(dict.fromkeys([*selected["evidence_ids"], *evidence_ids]))[:20]
        item = {"fragment_id": fragment_id, "fragment": block["text"],
                "initial_evidence": [{"evidence_id": item} for item in evidence_ids]}
        if selected:
            item["review_check_ids"] = selected["review_check_ids"]
        if fragment_id in anchors:
            item["fragment_anchor"] = anchors[fragment_id]
        pending.append(item)
    progress_lock = Lock()

    def emit(event, number):
        if progress is not None:
            with progress_lock:
                progress({**event, "batch": number} if batch_workers > 1 else event)

    def execute(number, items):
        ids = [item["fragment_id"] for item in items]
        options = {}
        if progress is not None:
            emit({"kind": "batch", "number": number}, number)
            options["progress"] = lambda frame: report_progress(lambda event: emit(event, number), ids, frame)
        receipt = None
        try:
            budget = timeout if deadline is None else min(timeout, deadline - monotonic())
            if budget <= 0:
                raise ValueError("DOCUMENT_REVIEW_DEADLINE")
            payload = {**envelope, "items": items}
            if dispatch_guard is not None:
                dispatch_guard.begin(number, ids, flow.batch_identity(payload) if flow and flow.audit else None)
            answer = transport(port, token, budget, payload, **options)
            if answer.get("schema_version") != 2 or answer.get("snapshot") != snapshot:
                raise ValueError("HARNESS_SNAPSHOT_MISMATCH")
            returned = answer.get("items")
            if (not isinstance(returned, list) or any(not isinstance(item, dict) for item in returned)
                    or [item.get("fragment_id") for item in returned] != ids
                    or any(not isinstance(item.get("conclusion"), dict)
                           or not isinstance(item["conclusion"].get("status"), str) for item in returned)):
                raise ValueError("INVALID_HARNESS_ITEMS")
        except ValueError as error:
            returned = [failed(item, str(error)) for item in ids]
        else:
            receipt = {"run_id": answer.get("run_id"), "fragment_ids": ids}
        return number, ids, returned, receipt

    completed_batches = {}

    def current_reuse():
        if reuse_report is None or "claimSelection" not in reuse_report:
            return reuse_report
        selection = reuse_report["claimSelection"]
        executed = [fid for batch in batch_runs for fid in batch["fragment_ids"]]
        return {**reuse_report, "claimSelection": {**selection, "executed_fragment_ids": executed,
                "pending_fragment_ids": [fid for fid in selection["rerun_fragment_ids"] if fid not in executed]}}

    def aggregate(receipt, *, final=False):
        # 独立于签发者，从当前索引读取一次。主张和全案各自核验权限及引用关系。
        sources = None
        if shared_audit and decomposition is not None and authority_data:
            from .case_sources import receipt_references

            try:
                sources = invoke_skill("F9", "audit", work / "index.sqlite", scope, receipt_references(receipt))
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                from .case_pipeline import unavailable_case_review

                sources = {}
                if case_aggregate is not None:
                    receipt["case_review"] = unavailable_case_review(receipt, "CASE_SOURCE_INDEX_UNAVAILABLE")
        if case_aggregate is not None and "case_review" not in receipt:
            receipt["case_review"] = case_aggregate(receipt, draft, sources) if shared_audit else case_aggregate(receipt, draft)
        if decomposition is not None:
            action = "ledger" if final and shared_audit else "claims"
            options = {}
            if action == "ledger" and completion and receipt.get("case_review", {}).get("status") != "INVALID":
                # 中断时仍允许本地关联，保留未尝试的比对任务供续跑，不能触发新请求。
                options["completion"] = completion if receipt["summary"]["complete"] else (completion[0], None)
            result = invoke_skill("F9", action, decomposition, receipt, review_mapping, work / "index.sqlite",
                                  authority_data, sources=sources, **options)
            if action == "ledger":
                receipt["claim_review"] = result["review"]
                if result["recheck"] or result["uncovered"]:
                    receipt["recheck"] = {"tasks": result["recheck"], "uncovered": result["uncovered"]}
            else:
                receipt["claim_review"] = result
        elif final and shared_audit:
            tasks = invoke_skill("F9", "recheck", {}, receipt)
            if tasks:
                receipt["recheck"] = {"tasks": tasks, "uncovered": []}

    def consume(batch):
        number, ids, returned, receipt = batch
        if receipt is not None:
            completed_batches[number] = receipt
            batch_runs[:] = [completed_batches[key] for key in sorted(completed_batches)]
        results.update(zip(ids, returned, strict=True))
        if checkpoint is not None or on_checkpoint is not None:
            partial, _ = make_receipt(connections, scope, results, batch_runs, inventory, text, review_mapping, draft, partial=True)
            if defer_checkpoint_audit and defer_checkpoint_audit(results):
                from .case_pipeline import unavailable_case_review

                # 中断时只保留可恢复的片段，最终回执仍须通过完整 F9 审计。
                partial["case_review"] = unavailable_case_review(partial, "CASE_AUDIT_PENDING")
            else:
                aggregate(partial)
            if reuse_report is not None:
                partial["reuse"] = current_reuse()
            if checkpoint is not None:
                publish_receipt(checkpoint, partial, replace_existing=True, compact=True)
            if on_checkpoint is not None:
                on_checkpoint(partial)
            if dispatch_guard is not None and receipt is not None and (dispatch_guard.unsent(ids) or all(
                    item["conclusion"]["status"] in {"ALL_CHECKED_SUPPORTED", "REVIEW_REQUIRED", "NO_VERIFIABLE_CONTENT"}
                    for item in returned)):
                dispatch_guard.complete(number)
        if progress is not None:
            for item in returned:
                report_result(lambda event: emit(event, number), item)

    from .task_flow import current, digest
    flow = current()
    batches = enumerate(review_batches(pending), 1)
    if batch_workers == 1 and flow is None:
        for number, items in batches:
            consume(execute(number, items))
    else:
        # 任务身份绑定完整请求，完成回调在调度线程串行写入现有检查点。
        requests, tasks = {}, {}
        for number, items in batches:
            payload = {**envelope, "items": items}
            spec = flow.batch_spec(payload) if flow else TaskSpec("D7", digest(payload))
            requests[spec.value] = (number, items)
            tasks[spec.value] = spec
        actions = {"D7": lambda key, _: execute(*requests[key])}
        graph = (flow.graph(actions, after=("D6",), workers=batch_workers) if flow else
                 TaskGraph(sha256(json_bytes([scope, snapshot, str(work)])).hexdigest(), actions, workers=batch_workers))
        def accept(key, batch):
            # 只把本轮已合入回执的批次加入检查点依赖，排除尚在等待消费的并发回包。
            if flow:
                flow.accepted_result(graph.identities[key])
            consume(batch)

        graph.run(tasks, on_result=accept)
    result, incomplete = make_receipt(connections, scope, results, batch_runs, inventory, text, review_mapping, draft)
    if flow and flow.mode == "candidate":
        # 独立审计依赖原件回查和全部片段，不能以模型成功代替。
        audit = flow.graph({"F9.audit": lambda _, inputs: aggregate(result, final=True)}, upstream=flow.parents())
        audit.run({"audit": TaskSpec("F9.audit", digest(result))})
        flow.stage("F9.audit", audit.identities["audit"])
    else:
        aggregate(result, final=True)
    # Research uses audited claims. Partial checkpoints must never start paid searches.
    if research is not None and not incomplete and "case_review" in result:
        research(result)
    if reuse_report is not None:
        result["reuse"] = current_reuse()
    publish_receipt(output, result)
    if flow:
        flow.checkpoint("D7.publish", sha256(json_bytes(result)).hexdigest(), "partial" if incomplete else "completed")
    if on_published is not None:
        on_published(result)
    return result["summary"], output, incomplete


def report_progress(progress, ids, frame):
    stages = ("accepted", "fragment", "model_split", "model_initial", "model_reassess", "recall", "legal_sources")
    states = ("started", "completed", "failed", "invalid")
    fragment = frame.get("fragment_id")
    stage, state = frame.get("stage"), frame.get("state")
    if fragment is not None and fragment not in ids:
        return
    if stage == "stream_gap" and type(frame.get("dropped_count")) is int and frame["dropped_count"] > 0:
        progress({"kind": "gap", "count": frame["dropped_count"]})
        return
    if stage == "model_output":
        call_id, model, phase, offset = (frame.get(key) for key in ("call_id", "model_id", "model_stage", "offset"))
        if (not isinstance(call_id, str) or len(call_id) != 32 or any(c not in "0123456789abcdef" for c in call_id)
                or not isinstance(model, str) or not 0 < len(model) <= 160
                or phase not in ("model_split", "model_initial", "model_reassess")
                or type(offset) is not int or not 0 <= offset <= 4_000_000
                or state not in ("started", "streaming", "completed", "failed")):
            return
        text = frame.get("text", "")
        if not isinstance(text, str) or len(text) > 512 or (state == "streaming") != bool(text):
            return
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            return
        progress({"kind": "model_output", "id": fragment, "callId": call_id, "model": model,
                  "stage": phase, "state": state, "offset": offset, "text": text})
        return
    if stage not in stages or state not in states:
        return
    metrics = {key: frame[key] for key in ("round", "query_count", "new_evidence_count", "affected_claim_count",
                                         "reference_count", "fragment_count", "claim_count", "duration_ms", "elapsed_ms")
               if type(frame.get(key)) is int and 0 <= frame[key] <= 10_000_000}
    if frame.get("scope") in ("facts", "reviewed"):
        metrics["scope"] = frame["scope"]
    progress({"kind": "progress", "id": fragment, "stage": stage, "state": state, **metrics})


def report_result(progress, item):
    reason = next((claim["reason"] for claim in item.get("evidence", {}).get("claims", ())
                   if claim.get("verdict") != "SUPPORTED" and claim.get("reason")), "")
    error = item.get("error") or next((issue.get("code") for issue in item.get("evidence", {}).get("issues", ())
                                      if issue.get("code")), None)
    progress({"kind": "result", "id": item["fragment_id"], "status": item["conclusion"]["status"],
              "reason": reason[:200], "error": error})
