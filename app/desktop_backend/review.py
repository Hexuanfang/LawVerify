import json
import os
import re
from collections import deque
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore, Event, Lock
from time import monotonic
from uuid import uuid4
from weakref import WeakValueDictionary

from .files import MAX_MESSAGE, RequestError, directory, encode, is_digest, is_id, read_file
from .review_history import ReviewHistory
from .runtime import ROOT, AssociationInterrupted, collect_progress, python_module
from .workspace import Workspace
from . import preparation
from .material_scope import decision, known_documents
from document_review.review import DESKTOP_PROCESS_GRACE, desktop_document_timeout


VISUAL_FORMATS = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
FORMATS = VISUAL_FORMATS | {".docx", ".xlsx", ".csv"}
STAGES = {"first_instance", "second_instance", "final_award"}
ASSOCIATION_RECOVERY_LIMIT = 2


def material_filename(name):
    stem, extension = os.path.splitext(name)
    extension = extension.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,12}", extension):
        extension = ""
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem)[:100].strip(" .") or "材料"
    if stem.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(10)), *(f"LPT{n}" for n in range(10))}:
        stem = "材料_" + stem
    return stem + extension, extension


def review_inputs(workspace, case_id, revision, review, cancelled):
    with workspace.lock():
        current = workspace.latest(case_id)
        if not current or current["revision"] != revision:
            raise RequestError("案卷已更新，请用当前版本重试核验。")
        snapshot = current["snapshot"]
        with_owner = workspace.root / "cases" / case_id / "files"
        document = next((item for item in snapshot["documents"] if item["id"] == review.get("documentId")), None)
        if review.get("documentId") is not None:
            if (document is None or (document.get("workingFile") or document.get("file") or {}).get("hash") != review["hash"]
                    or not (directory(with_owner) / review["hash"]).is_file()):
                raise RequestError("当前案卷未授权使用这份稿件。")
        files, known, match_key = known_documents(workspace, case_id, revision)
        materials = snapshot["materials"]
        if len(materials) > 500:
            raise RequestError("案卷材料超过 500 份。")
        sources, projected, omitted, restrictions = [], {}, [], []
        for index, material in enumerate(materials, 1):
            if cancelled.is_set():
                raise RequestError("核验已取消。")
            file, material_id = material.get("file"), material.get("id")
            if not file or not is_id(material_id):
                omitted.append(material.get("name", "未命名材料"))
                continue
            restriction = decision(workspace, material, files, known, match_key)
            if restriction["reason"]:
                restrictions.append(restriction)
            if restriction["excluded"]:
                continue
            name, extension = material_filename(file["name"])
            relative = f"{index}/{name}"
            legacy_visual = (extension in VISUAL_FORMATS and material.get("regions")
                             and material.get("parserVersion") != "glm-document-v1")
            if extension not in FORMATS or legacy_visual or material.get("previousRegions") is not None or material.get("status") == "error":
                relative += ".original"
                regions = [region for region in material.get("regions", []) if region.get("id") and (region.get("text") or "").strip()]
                if not regions:
                    omitted.append(material.get("name", file["name"]))
                    continue
                projected[relative] = regions
            sources.append({"path": relative, "document_id": material_id,
                            "document_version": str(material.get("parseRevision") or 1), "sha256": file["hash"]})
    manifest = {"case_id": case_id, "snapshot_id": f"app-{revision}", "documents": sources}
    return manifest, projected, omitted, restrictions


def page_filters(manifest, restrictions):
    pages = {row["materialId"]: row["pages"] for row in restrictions if row["pages"] and not row["excluded"]}
    return {row["path"]: pages[row["document_id"]] for row in manifest["documents"] if row["document_id"] in pages}


def stage_review(workspace, stage, case_id, revision, review, cancelled, *, validated_inputs=None):
    if validated_inputs is None:
        validated_inputs = review_inputs(workspace, case_id, revision, review, cancelled)
    manifest, projected, omitted, restrictions = validated_inputs
    with workspace.lock():
        current = workspace.latest(case_id)
        if (not current or current["revision"] != revision or manifest["case_id"] != case_id
                or manifest["snapshot_id"] != f"app-{revision}"):
            raise RequestError("案卷已更新，请用当前版本重试核验。")
        if cancelled.is_set():
            raise RequestError("准备已取消。")
        if review.get("documentId") is not None:
            (stage / "document.docx").write_bytes(workspace.blob(review["hash"]))
        corpus = directory(stage / "materials", create=True)
        by_id = {material.get("id"): material for material in current["snapshot"]["materials"]}
        visual_supplements = [source["path"] for source in manifest["documents"] if source["path"] not in projected
                              and Path(source["path"]).suffix.lower() in VISUAL_FORMATS
                              and by_id[source["document_id"]].get("parserSupplement") is True]
        def stage_material(source):
            if cancelled.is_set():
                raise RequestError("准备已取消。")
            target = corpus / source["path"]
            directory(target.parent, create=True)
            target.write_bytes(workspace.blob(source["sha256"]))
        sources = manifest["documents"]
        if len(sources) > 1 and all(Path(row["path"]).suffix.lower() == ".docx" for row in sources):
            # 同一锁内按独立材料目录并发暂存，最多同时读取四份原件。写入失败时先收拢任务再释放锁。
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="stage-material") as pool:
                list(pool.map(stage_material, sources))
        else:
            for source in sources:
                stage_material(source)
    (stage / "manifest.json").write_bytes(encode(manifest))
    if projected:
        (stage / "projected-materials.json").write_bytes(encode(projected))
    if visual_supplements:
        (stage / "visual-supplements.json").write_bytes(encode(visual_supplements))
    if filters := page_filters(manifest, restrictions):
        (stage / "excluded-pages.json").write_bytes(encode(filters))
    return manifest, omitted


def harness_python():
    configured = os.environ.get("LAWVERIFY_EVIDENCE_HARNESS_PYTHON")
    if configured:
        path = Path(configured)
        if path.is_absolute() and path.is_file():
            return path
        raise RequestError("本机 Harness Python 不可用。")
    for relative in ("runtime/python.exe", ".venv/Scripts/python.exe", "runtime/bin/python3", ".venv/bin/python"):
        path = ROOT / "harness" / relative
        if path.is_file():
            return path
    raise RequestError("本机 Harness Python 不可用。")


def confirmed_case_number(document, snapshot, blocks):
    """仅用于本机表头核对。当前文书未填案号时，要求同案同阶段已确认文书佐证。"""
    from .legal_sources import CASE_REFERENCE

    context = document.get("reviewContext") or {}
    if context.get("confirmed") is not True:
        return None

    def number_of(ctx):
        details = ctx.get("caseDetails")
        value = details.get("caseNumber") if isinstance(details, dict) else None
        return value.strip() if isinstance(value, str) else ""

    own = number_of(context)
    if own or not context.get("stage"):
        return own or None
    confirmed = set()
    for row in snapshot.get("documents", []):
        other = row.get("reviewContext") or {}
        if other.get("confirmed") is True and other.get("stage") == context["stage"]:
            number = number_of(other).replace("（", "(").replace("）", ")")
            if CASE_REFERENCE.fullmatch(number):
                confirmed.add(number)
    if len(confirmed) != 1:
        return None
    number, = confirmed
    for block in blocks:
        for match in CASE_REFERENCE.finditer(block["text"]):
            if match.group().replace("（", "(").replace("）", ")") == number:
                # Harness 还会逐条检验完整的案号栏或答辩状首部格式，正文引用不能命中。
                return number
    return None


def online_review_policy(folder, *, profile=None, allow_model=True):
    from document_review.docx import read_document
    from .legal_sources import CASE_REFERENCE

    if profile is None:
        document = read_document(folder / "document.docx")
        numbers = sorted({number for block in document["blocks"] for number in CASE_REFERENCE.findall(block["text"])})
        profile = {"legal_egress": {"statutes": True, "guiding_cases": True, "external_case_numbers": numbers[:500]}}
    (folder / "review-profile.json").write_bytes(encode(profile))
    policy = folder / "review-policy.toml"
    policy.write_text(
        '[model]\nbase_url = ""\nname = "qwen3.8-flash"\napi_key_env = "LAWVERIFY_CLOUD_TOKEN"\ntimeout_seconds = 75\n'
        '[retrieval]\nurl = "http://127.0.0.1:8765/search"\napi_key_env = "LOCAL_SEARCH_TOKEN"\ntimeout_seconds = 5\n'
        '[case]\ncatalog = "review/associated/case.catalog.json"\n'
        f'allow_model_transfer = {str(allow_model).lower()}\n'
        '[service]\nsnapshot = "review/associated/case.snapshot.json"\nreview_profile = "review-profile.json"\n',
        encoding="utf-8",
    )
    return policy


class ReviewProgress:
    def __init__(self):
        self.lock = Lock()
        self.version = 0
        self.total = 0
        self.batch = None
        self.batches = {}
        self.fragments = {}
        self.phase = None
        self.phases = {}
        self.risk_preview = None
        self.events = deque(maxlen=1024)
        self.discarded_through = 0
        self.started = monotonic()

    def collect(self, stream):
        return collect_progress(stream, self.update)

    def update(self, event):
        kind, fragment_id = event["kind"], event.get("id")
        with self.lock:
            if kind == "phase":
                self.phase = {key: event[key] for key in ("stage", "done", "total")}
                self.phases[event["stage"]] = self.phase
            elif kind == "risk_preview":
                self.risk_preview = {key: event[key] for key in ("documentId", "documentVersion", "items")}
            elif kind == "fragment":
                self.phase = {"stage": "verification", "done": 0, "total": 0}
                self.phases["verification"] = self.phase
                self.total = event["total"]
                self.fragments[fragment_id] = {key: event[key] for key in ("id", "number", "bodyIndex", "text")}
                self.fragments[fragment_id]["stages"] = {}
            elif kind == "batch":
                self.batch = {"number": event["number"], "stages": {}}
                self.batches[event["number"]] = self.batch
            elif kind == "progress":
                target = self.fragments.get(fragment_id) if fragment_id is not None else self.batches.get(event.get("batch"), self.batch)
                if target is None:
                    return
                target["stages"][event["stage"]] = event["state"]
            elif kind == "result":
                self.fragments[fragment_id].update(status=event["status"], reason=event["reason"], error=event["error"])
            self.version += 1
            if kind in ("phase", "batch", "progress", "model_output", "result", "gap"):
                if len(self.events) == self.events.maxlen:
                    self.discarded_through = self.events[0]["seq"]
                self.events.append({**event, "seq": self.version, "batch": event.get("batch", self.batch["number"] if self.batch else None),
                                    "elapsedMs": round((monotonic() - self.started) * 1000)})

    def read(self, after):
        with self.lock:
            if self.version <= after:
                return None
            fragments = [{**value, "stages": dict(value["stages"])} for value in self.fragments.values()]
            batch = {**self.batch, "stages": dict(self.batch["stages"])} if self.batch else None
            return {"version": self.version, "total": self.total, "batch": batch, "fragments": fragments,
                    "phase": dict(self.phase) if self.phase else None, "phases": list(self.phases.values()),
                    **({"riskPreview": self.risk_preview} if self.risk_preview is not None else {}),
                    "events": [dict(event) for event in self.events if event["seq"] > after],
                    "eventsDropped": after < self.discarded_through}


class Reviews:
    def __init__(self, workspace):
        from retrieval.doclingrag.model_channel import ModelHost

        # 启动时固定本次桌面会话的执行方式，运行中不切换或重发任务。
        mode = os.environ.get("LAWVERIFY_REVIEW_EXECUTION", "candidate")
        if mode not in {"candidate", "compatibility"}:
            raise RequestError("本机核验执行方式无效。")
        self.model_host = ModelHost() if mode == "candidate" else None
        self.mode = mode
        self.workspace = workspace
        self.history = ReviewHistory(workspace) if isinstance(workspace, Workspace) else None
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.jobs = {}
        self.jobs_lock = Lock()
        self.prepare_locks = WeakValueDictionary()
        self.prepare_locks_guard = Lock()
        # 每份在线准备至多占用三个模型任务。候选流程仅在可能外发时占槽。
        self.prepare_slots = BoundedSemaphore(2)

    def prepare(self, request, job):
        with self.prepare_locks_guard:
            case_lock = self.prepare_locks.setdefault(request["caseId"], Lock())
        legacy = self.mode == "compatibility"
        with case_lock, preparation.online_slot(self.prepare_slots if legacy else None, job["cancelled"]):
            for attempt in range(ASSOCIATION_RECOVERY_LIMIT + 1):
                if job["cancelled"].is_set():
                    raise RequestError("准备已取消。")
                try:
                    return preparation.prepare(self.workspace, request, job, model_host=self.model_host,
                                               online_slots=None if legacy else self.prepare_slots)
                except AssociationInterrupted as error:
                    if job["cancelled"].is_set():
                        raise RequestError("准备已取消。") from error
                    if attempt == ASSOCIATION_RECOVERY_LIMIT:
                        raise RequestError(f"{error}已自动恢复 {attempt} 次仍未完成，请继续核验。") from error
                    # 原准备目录已回收，下一次执行重新校验案卷并读取已保存的批次。
                    if job["cancelled"].wait(1):
                        raise RequestError("准备已取消。") from error

    def run(self, request, job):
        if job["cancelled"].is_set():
            raise RequestError("核验已取消。")
        review, case_id = request["review"], request["caseId"]
        job["progress"].update({"kind": "phase", "stage": "load_prepared", "done": 0, "total": 0})
        with TemporaryDirectory(prefix="evidence-", dir=self.workspace.staging) as temporary:
            folder = Path(temporary)
            selection = review.get("claimSelection")
            from .claim_operations import pending_edit_review, pending_supplements
            with self.workspace.lock():
                current = self.workspace.latest(case_id)
                snapshot = (current or {}).get('snapshot', {})
                document = next((row for row in snapshot.get('documents', []) if row['id'] == review.get('documentId')), {})
                receipt = snapshot.get('harnessReceipts', {}).get(review.get('documentId'), {})
            supplement_tasks = pending_supplements(snapshot, document, receipt)
            retry = review.get("retryIncomplete")
            audit_only = review.get("auditOnly", False)
            if retry and (self.history is None or receipt.get("historyRunId") != retry or selection is not None
                          or review.get("forceFull") or not review.get("allowOnline")):
                raise RequestError("原核验回执已变化，已停止定向重试。")
            if supplement_tasks and (not isinstance(selection, dict) or not selection.get('supplementTaskIds')):
                raise RequestError('补证材料尚待确认定向重核。')
            if pending_edit_review(document, receipt) and (not isinstance(selection, dict) or selection.get("editRevision") is None):
                raise RequestError("当前主张调整尚待确认定向重核。")
            if selection is not None:
                from .claim_operations import current_plan, edit_selection_scope, plan_binding, selection_scope, supplement_history, supplement_selection_scope
                if (not isinstance(selection, dict) or type(selection.get("allowExpansion")) is not bool
                        or review.get("forceFull")):
                    raise RequestError("指定主张重核范围无效。")
                plan, associated = current_plan(self.workspace, request)
                if selection.get("planBinding") != plan_binding(plan):
                    raise RequestError("指定主张的拆解版本已变化，请重新选择重核范围。")
                if selection.get("editRevision") is not None:
                    scope = edit_selection_scope(plan, document, receipt, selection["editRevision"],
                                                 [row["id"] for row in preparation.read_json(associated / "connections.json")["blocks"]],
                                                 allow_expansion=selection["allowExpansion"])
                elif selection.get('targets') is not None:
                    scope = selection_scope(plan, selection.get("targets"), allow_expansion=selection["allowExpansion"])
                else:
                    scope = None
                if selection.get('supplementTaskIds') is not None:
                    scope = supplement_selection_scope(plan, document, receipt, snapshot, supplement_tasks, selection['supplementTaskIds'],
                                                       [row['id'] for row in preparation.read_json(associated / 'connections.json')['blocks']],
                                                       preparation.inputs(self.workspace, request, job['cancelled'])[0], allow_expansion=selection['allowExpansion'], base=scope,
                                                       history=supplement_history(self.workspace, case_id, receipt))
                if scope is None:
                    raise RequestError('指定主张重核范围无效。')
                if selection.get("requiredFragmentIds") != scope["required_fragment_ids"]:
                    raise RequestError("主张依赖范围已变化，请重新确认。")
                (folder / "claim-selection.json").write_bytes(encode(scope))
            audit = job.get("audit")
            manifest, omitted, options = preparation.restore(self.workspace, request, folder, job["cancelled"], audit=audit)
            from document_review.task_flow import current as current_flow
            flow = current_flow()
            prepared = flow.prepared if flow is not None else None
            connections = json.loads(read_file(folder / "review" / "associated" / "connections.json", MAX_MESSAGE))
            number = confirmed_case_number(document, snapshot, connections["blocks"])
            if number:
                (folder / "current-case-number.json").write_bytes(encode(number))
            process_timeout = desktop_document_timeout(connections["blocks"]) + DESKTOP_PROCESS_GRACE
            if self.history is not None and not review.get("forceFull", False):
                with self.workspace.lock():
                    prior = self.history.select(case_id, review["documentId"], request["revision"], include_partial=True)
                if retry:
                    expected = "COMPLETE" if audit_only else "PARTIAL"
                    if not prior or prior["run_id"] != retry or prior["status"] != expected or prior["document_sha256"] != review["hash"]:
                        raise RequestError("找不到当前文书的原部分回执。")
                    # 定向重试也会复用已完成片段。命中准备缓存时仍须回查受管原件，
                    # 避免文件损坏后继续使用旧索引并派发新的请求。
                    with self.workspace.lock():
                        self.history.current_review(prior, snapshot, require_projection=True)
                    (folder / "retry-incomplete.json").write_bytes(encode({"runId": retry,
                                                                            "auditOnly": audit_only}))
                if prior is not None and ((prior["status"] == "PARTIAL" and prior["receipt"].get("omitted_materials", []) == omitted)
                                          or (prior["status"] == "COMPLETE" and not omitted)):
                    (folder / "prior-review.json").write_bytes(encode(prior))
                    if (self.mode == "candidate" and selection is None and not omitted and prior["status"] == "COMPLETE"
                            and prior["document_sha256"] == review["hash"] and prior["revision"] < request["revision"]
                            and any(entry.get("payment_claim") for entry in prior["dependencies"]["fragments"].values())):
                        with self.workspace.lock():
                            alternate = self.history.earlier_payment_review(prior, manifest)
                        if alternate is not None:
                            (folder / "prior-payment.json").write_bytes(encode(alternate))
            checkpoint_options = []
            checkpoint_path = None
            resumed_checkpoint = None
            if self.history is not None and job.get("run_id"):
                from .gateway import authorization_identity

                identity = {"caseId": case_id, "revision": request["revision"], "documentId": review["documentId"],
                            "hash": review["hash"], "stage": review["stage"], "allowOnline": review.get("allowOnline", False),
                            "forceFull": review.get("forceFull", False), "claimSelection": selection,
                            "authorization": authorization_identity(os.environ.get("LAWVERIFY_CLOUD_TOKEN", "")) if review.get("allowOnline") else None,
                            "gateway": os.environ.get("LAWVERIFY_CLOUD_URL", "") if review.get("allowOnline") else None}
                if self.mode == "compatibility":
                    identity["execution"] = self.mode
                with self.workspace.lock():
                    root = directory(self.workspace.root / "cases" / case_id)
                    checkpoints = directory(root / "review-checkpoints", create=True)
                    resume_id = review.get("resumeRunId")
                    checkpoint_path = checkpoints / f"{job['run_id']}.json"
                    candidates = [checkpoints / f"{resume_id}.json"] if resume_id else []
                    if resume_id or not review.get("forceFull", False):
                        candidates.extend(sorted((path for path in checkpoints.glob("*.json") if is_id(path.stem)),
                                                 key=lambda path: path.stat().st_mtime_ns, reverse=True))
                    for candidate in [] if retry else candidates:
                        if any(existing.get("run_id") == candidate.stem and not existing["future"].done()
                               for existing in self.jobs.copy().values()):
                            continue
                        # 完整结果已发布时，必须通过历史登记校验，不能从中断任务的检查点绕过登记。
                        if audit and audit.published("D7.publish", candidate.stem, include_partial=False):
                            continue
                        try:
                            prior = json.loads(read_file(candidate, MAX_MESSAGE))
                        except (OSError, ValueError, TypeError):
                            continue
                        if isinstance(prior, dict) and prior.get("identity") == {**identity, "runId": candidate.stem}:
                            (folder / "resume-review.json").write_bytes(encode(prior))
                            # 新运行由核验进程在首批落盘时创建检查点。启动失败保留原件，避免复制旧进度。
                            resumed_checkpoint = candidate
                            if audit and candidate.stem != job["run_id"]:
                                previous = audit.resume(candidate.stem)
                                flow.checkpoint("D7.resume", candidate.stem, "completed", previous=previous)
                            break
                    (folder / "checkpoint-input.json").write_bytes(encode({**identity, "runId": job["run_id"]}))
                checkpoint_options = ["--checkpoint-path", checkpoint_path]
            progress_path = folder / "progress.jsonl"
            progress_path.touch(exist_ok=False)
            source_options = (["--legal-source-cache", self.workspace.root / "public-legal-sources.sqlite",
                               "--legacy-legal-source-cache", directory(self.workspace.root / "cases" / case_id)
                               / "legal-sources.sqlite"] if self.history is not None else [])
            with progress_path.open("rb") as stream:
                collect = lambda: job["progress"].collect(stream)
                job["step"] = 2
                job["progress"].update({"kind": "phase", "stage": "harness_start", "done": 0, "total": 0})
                try:
                    output = python_module(harness_python(), ROOT, "document_review.desktop", "finish", folder,
                                           "--progress", *options, *source_options, *checkpoint_options,
                                           *(["--force-full"] if review.get("forceFull") is True else []),
                                           timeout=process_timeout, cancelled=job["cancelled"],
                                           on_progress=collect, model_host=self.model_host,
                                           audit=job.get("audit"), prepared=prepared)
                    result = json.loads(output)
                except RequestError:
                    blocked = folder / "claim-selection-blocked.json"
                    if selection is not None and blocked.is_file():
                        scope = json.loads(read_file(blocked, MAX_MESSAGE))
                        raise RequestError(f"原回执无法安全复用，需扩大至 {len(scope['rerun_fragment_ids'])} 个片段。请重新确认扩大范围。")
                    checkpoint = folder / "review" / ".verification-partial.json"
                    if job["cancelled"].is_set() or not checkpoint.is_file():
                        raise
                    result = json.loads(read_file(checkpoint, MAX_MESSAGE))
                    if (result["snapshot"] != connections["snapshot"] or result["scope"] != connections["scope"]
                            or result["summary"]["complete"] or result["document"]["sha256"] != connections["sha256"]):
                        raise RequestError("核验检查点与当前案卷不符。")
                    result["initial_candidates"] = {block["id"]: block["citations"]["evidence"] for block in connections["blocks"]}
            scope = result["scope"]
            candidates = folder / "review" / "associated" / "upstream-candidates.json"
            if candidates.is_file():
                result["specialty_configuration"] = json.loads(read_file(candidates, MAX_MESSAGE)).get("specialtyStatus", [])
            if (scope["case_id"] != manifest["case_id"] or scope["snapshot_id"] != manifest["snapshot_id"]
                    or not scope["index_generation"] or result["document"]["sha256"] != review["hash"]):
                raise RequestError("案卷、稿件或索引版本与核验回执不一致。")
            if omitted:
                result["omitted_materials"] = omitted
                if "claim_review" in result:
                    if result["claim_review"]["status"] == "COMPLETE":
                        result["claim_review"]["status"] = "PARTIAL"
                    result["claim_review"]["diagnostics"].append({"kind":"MATERIAL_NOT_INCLUDED","reason":"MATERIAL_NOT_INCLUDED","anchor_refs":[]})
                if "coverage" in result:
                    result["coverage"]["status"] = "PARTIAL"
                    result["coverage"]["limitations"].extend({"reason": "MATERIAL_NOT_INCLUDED", "material": name}
                                                             for name in omitted)
                if "case_review" in result:
                    if result["case_review"]["status"] == "COMPLETE":
                        result["case_review"]["status"] = "PARTIAL"
                    result["case_review"]["limitations"].extend({"reason": "MATERIAL_NOT_INCLUDED", "material": name}
                                                                 for name in omitted)
            if self.history is not None:
                dependency_path = folder / "review" / "review-dependencies.json"
                dependencies = json.loads(read_file(dependency_path, MAX_MESSAGE)) if dependency_path.is_file() else {}
                if omitted:
                    for row in dependencies.get("fragments", {}).values():
                        row.update(eligible=False, reason="MATERIAL_NOT_INCLUDED")
                materials = dependencies.get("materials", {row["document_id"]: row for row in manifest["documents"]})
                run_id = job.get("run_id") or uuid4().hex
                result["history_run_id"] = run_id
                job["progress"].update({"kind": "phase", "stage": "history_save", "done": 0, "total": 1})
                with self.workspace.lock():
                    current = self.workspace.latest(case_id)
                    if current is None or job["cancelled"].is_set():
                        # 已完成计算但取消交付时，只清理本轮已发布完整结果的检查点。
                        # 未完成批次和上一轮检查点仍可按原规则恢复。
                        if (job["cancelled"].is_set() and checkpoint_path is not None and audit
                                and audit.published("D7.publish", include_partial=False)):
                            checkpoint_path.unlink(missing_ok=True)
                        raise RequestError("案卷已撤去或核验已取消。")
                    try:
                        self.history.save(case_id, review["documentId"], request["revision"], run_id, result, dependencies, materials)
                    except (RequestError, OSError, ValueError):
                        result.pop("history_run_id", None)
                        if "summary" in result:
                            result["summary"]["complete"] = False
                        if "case_review" in result:
                            result["case_review"]["limitations"].append({"reason": "HISTORY_WRITE_FAILED"})
                            if result["case_review"]["status"] == "COMPLETE":
                                result["case_review"]["status"] = "PARTIAL"
                    if current["revision"] != request["revision"]:
                        raise RequestError("案卷已更新，请用当前版本重试核验。")
                    if result.get("history_run_id") and selection is not None:
                        inherited = self.history.inherit_claim_decisions(case_id, review["documentId"], run_id, current["snapshot"], result)
                        if inherited:
                            result["inherited_claim_decisions"] = inherited
                    if result.get("history_run_id") and result.get("summary", {}).get("complete") and checkpoint_path is not None:
                        checkpoint_path.unlink(missing_ok=True)
                        if resumed_checkpoint is not None:
                            resumed_checkpoint.unlink(missing_ok=True)
                    if result.get("history_run_id"):
                        if audit:
                            flow.checkpoint("D7.history", run_id, "completed", previous=audit.published("D7.publish"))
                        job["progress"].update({"kind": "phase", "stage": "history_save", "done": 1, "total": 1})
            else:
                with self.workspace.lock():
                    current = self.workspace.latest(case_id)
                    if not current or current["revision"] != request["revision"]:
                        raise RequestError("案卷已更新，请用当前版本重试核验。")
            return result

    def handle(self, request):
        from document_review.task_flow import DocumentFlow, bind
        with bind(DocumentFlow("session", self.mode)):
            if request["op"] in {"startEvidenceReview", "startEvidencePreparation", "readEvidenceReview", "cancelEvidenceReview"}:
                with self.jobs_lock:
                    return self._handle(request)
            return self._handle(request)

    def _handle(self, request):
        op, review = request["op"], request.get("review", {})
        if op in {"getEvidenceTaskAudit", "reconcileEvidenceTaskCharge"}:
            from .task_audit import TaskAudit

            case_id, run_id = request.get("caseId"), review.get("runId")
            if self.history is None or not is_id(case_id) or not is_id(run_id):
                raise RequestError("案卷任务审计不可用。")
            with self.workspace.lock():
                case = directory(self.workspace.root / "cases" / case_id)
                path = case / "task-audit-v1.sqlite"
                if not path.is_file():
                    raise RequestError("案卷任务审计不可用。")
                audit = TaskAudit(path, run_id, self.mode)
                with audit.connect() as db, db:
                    audit.initialize(db)
                if op == "getEvidenceTaskAudit" and "checkRecovery" not in review:
                    state_only = review.get("stateOnly", False)
                    if type(state_only) is not bool:
                        raise RequestError("任务审计读取参数无效。")
                    result = audit.replay(state_only=state_only)
                    if result["state"] == "running":
                        # 同案锁为非阻塞。实际执行中的作业继续提供只读进度。
                        with ExitStack() as locks:
                            try:
                                locks.enter_context(self.workspace.task_lock(case_id))
                            except RequestError:
                                pass
                            else:
                                audit.recover_abandoned(self.history)
                                result = audit.replay(state_only=state_only)
                    if len(encode(result)) > MAX_MESSAGE - 512:
                        raise RequestError("任务审计记录超过单次读取上限。")
                    return result
            if op == "getEvidenceTaskAudit":
                if review.get("checkRecovery") is not True:
                    raise RequestError("任务恢复参数无效。")
                from .task_cost import recovery_status
                with self.workspace.task_lock(case_id):
                    with self.workspace.lock():
                        current = self.workspace.latest(case_id)
                        if not current or current["revision"] != request.get("revision"):
                            raise RequestError("案卷已更新，请核对当前版本。")
                        if review.get("preparation") is not True:
                            receipt = current["snapshot"].get("harnessReceipts", {}).get(review.get("documentId"), {})
                            if receipt.get("historyRunId") != run_id:
                                raise RequestError("当前核验回执已变化。")
                    return {"state": recovery_status(audit, preparation=review.get("preparation") is True)}
            from .task_cost import reconcile
            with self.workspace.task_lock(case_id):
                with self.workspace.lock():
                    audit.recover_abandoned(self.history)
                return reconcile(audit, review.get("requestId"))
        if op in {"listEvidenceReviews", "getEvidenceReview", "appendEvidenceReviewDecision"}:
            if self.history is None or not is_id(request.get("caseId")):
                raise RequestError("案卷核验历史不可用。")
            case_id = request["caseId"]
            with self.workspace.lock():
                if op == "listEvidenceReviews":
                    return self.history.list(case_id, review.get("documentId"))
                if op == "appendEvidenceReviewDecision":
                    return self.history.append_decision(case_id, review.get("runId"), review.get("decision"))
                record = self.history.read(case_id, review.get("runId"))
                decisions = self.history.decisions(case_id, review["runId"])
                return record | {"decisions": decisions, "decisionConflicts": self.history.decision_conflicts(decisions)}
        if op in {"startEvidenceReview", "startEvidencePreparation", "getEvidencePreparation", "getClaimDecompositionPage", "previewClaimEdit", "commitClaimEdit"}:
            index_only = op != "startEvidenceReview" and review.get("documentId") is None and review.get("hash") is None
            if (not is_id(request.get("caseId")) or (not index_only and (not is_id(review.get("documentId")) or not is_digest(review.get("hash"))))
                    or review.get("stage") not in STAGES or type(request.get("revision")) is not int or request["revision"] < 1
                    or type(review.get("forceFull", False)) is not bool
                    or type(review.get("allowOnline", False)) is not bool
                    or ("viewSaved" in review and (op != "getEvidencePreparation" or index_only
                        or type(review["viewSaved"]) is not bool or "retryIncomplete" in review))
                    or type(review.get("auditOnly", False)) is not bool
                    or review.get("auditOnly") and (op != "startEvidenceReview" or not review.get("retryIncomplete")
                                                      or review.get("resumeRunId") or review.get("claimSelection"))
                    or ("retryIncomplete" in review and (op not in {"startEvidenceReview", "getEvidencePreparation"}
                        or not is_id(review["retryIncomplete"]) or not review.get("allowOnline") or index_only))
                    or (review.get("resumeRunId") is not None and (op != "startEvidenceReview" or not is_id(review["resumeRunId"])))
                    or type(review.get("retryDecomposition", False)) is not bool
                    or review.get("retryDecomposition") and (op != "startEvidencePreparation" or index_only or not review.get("allowOnline"))):
                raise RequestError("本机核验输入无效。")
            if op == "getEvidencePreparation":
                return preparation.status(self.workspace, request, Event())
            lookup = review.get("caseLookup")
            if lookup is not None:
                if (op != "startEvidenceReview" or self.history is None or not review.get("allowOnline")
                        or review.get("retryIncomplete") or review.get("claimSelection") or review.get("forceFull")
                        or not isinstance(lookup, dict) or not is_id(lookup.get("runId"))
                        or not is_id(lookup.get("issueId")) or not isinstance(lookup.get("number"), str)
                        or not re.fullmatch(r"\(\d{4}\)[\u3400-\u9fff0-9]{2,22}\d+号", lookup["number"])):
                    raise RequestError("候选补查范围无效。")
            if op in {"getClaimDecompositionPage", "previewClaimEdit", "commitClaimEdit"}:
                from .claim_operations import page, edit
                return page(self.workspace, request) if op == "getClaimDecompositionPage" else edit(self.workspace, request)
            from document_review.task_flow import digest
            from .gateway import authorization_identity

            scope = None
            if review.get("allowOnline"):
                scope = (os.environ.get("LAWVERIFY_CLOUD_URL", ""),
                         authorization_identity(os.environ.get("LAWVERIFY_CLOUD_TOKEN", "")))
            submission = digest([op, request["caseId"], request["revision"], review, self.mode, scope])
            for key, value in list(self.jobs.items()):
                if value["future"].done():
                    if value["cancelled"].is_set():
                        del self.jobs[key]
                    continue
                if value["identity"]["caseId"] != request["caseId"]:
                    continue
                if value["submission"] == submission and not value["cancelled"].is_set():
                    return {"jobId": key, "step": value["step"], "done": False, "identity": value["identity"]}
                raise RequestError("同一案卷已有任务正在运行或取消中，请等待结束后再提交。")
            if len(self.jobs) >= 32:
                for key, value in list(self.jobs.items()):
                    if value["future"].done() and value.get("read_final"):
                        del self.jobs[key]
                        if len(self.jobs) < 32:
                            break
            if sum(not value["future"].done() for value in self.jobs.values()) >= 4 or len(self.jobs) >= 32:
                raise RequestError("本机核验任务已满，请稍后重试。")
            job_id, job = uuid4().hex, {"cancelled": Event(), "step": 0, "progress": ReviewProgress(), "run_id": uuid4().hex}
            job["submission"] = submission
            job['identity'] = {'caseId': request['caseId'], 'revision': request['revision'], 'documentId': review.get('documentId'),
                               'hash': review.get('hash'), 'kind': 'review' if op == 'startEvidenceReview' else 'preparation',
                               'stage': review['stage'], 'allowOnline': review.get('allowOnline', False), 'runId': job['run_id'],
                               'forceFull': review.get('forceFull', False), 'claimSelection': review.get('claimSelection'),
                               'retryDecomposition': review.get('retryDecomposition', False)}
            action = self.prepare if op == "startEvidencePreparation" else self.run
            if lookup is not None:
                from .case_research import lookup as lookup_case
                job["identity"].update(kind="caseLookup", caseLookup=lookup)
                action = lambda request, job: lookup_case(self.workspace, self.history, request, job)
            if self.history is not None:
                from .task_audit import execute
                job["future"] = self.pool.submit(execute, self.workspace, request, job, self.mode, action)
            else:
                job["future"] = self.pool.submit(action, request, job)
            self.jobs[job_id] = job
            return {"jobId": job_id, "step": 0, "done": False, 'identity': job['identity']}
        job = self.jobs.get(review.get("jobId"))
        if job:
            identity = job["identity"]
            if ("caseId" in request and request["caseId"] != identity["caseId"]
                    or "revision" in request and (type(request["revision"]) is not int
                                                  or request["revision"] != identity["revision"])):
                raise RequestError("后台任务的案卷或输入版本不符，请重新打开任务。")
        if op == "cancelEvidenceReview":
            if job:
                job["cancelled"].set()
                job["future"].cancel()
                if job["future"].done():
                    del self.jobs[review["jobId"]]
            return True
        if not job or job["cancelled"].is_set():
            raise RequestError("本机核验任务已失效，请重新核验。")
        if self.history is not None:
            # 旧客户端只传作业编号。仍按启动时的案卷身份检查当前版本，避免发回过期进度和原文。
            with self.workspace.lock():
                current = self.workspace.latest(identity["caseId"])
                if not current or current["revision"] != identity["revision"]:
                    job["cancelled"].set()
                    job["future"].cancel()
                    raise RequestError("案卷已更新，请用当前版本重新核验。")
        result = {"done": job["future"].done(), "step": job["step"]}
        if 'identity' in job:
            result['identity'] = job['identity']
        if result["done"]:
            job["read_final"] = True
            try:
                result["result"] = job["future"].result()
            except RequestError as error:
                result["error"] = str(error)
                if identity.get("kind") == "preparation" and identity.get("allowOnline"):
                    from .association_errors import _MESSAGES
                    result["recoverable"] = str(error) in {
                        _MESSAGES["MODEL_TIMEOUT"], _MESSAGES["MODEL_CONNECTION_ERROR"],
                        preparation.PREPARATION_NETWORK_WAIT}
            except (OSError, ValueError, KeyError, TypeError):
                result["error"] = "无法读取或处理当前案卷的核验资料。"
        after = review.get("after")
        if type(after) is int and after >= 0:
            progress = job["progress"].read(after)
            # 大篇幅正式回执优先交付，避免附带最后一次流式快照突破工作区消息上限。
            if progress is not None and ("result" not in result or len(encode(result)) + len(encode(progress)) + 512 < MAX_MESSAGE):
                result["progress"] = progress
        return result

    def close(self):
        for job in self.jobs.values():
            job["cancelled"].set()
        self.pool.shutdown(cancel_futures=True)
        if self.model_host is not None:
            self.model_host.close()
