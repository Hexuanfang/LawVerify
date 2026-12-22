import json
import os
import re
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic
from uuid import uuid4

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


def stage_review(workspace, stage, case_id, revision, review, cancelled):
    manifest, projected, omitted, restrictions = review_inputs(workspace, case_id, revision, review, cancelled)
    with workspace.lock():
        current = workspace.latest(case_id)
        if not current or current["revision"] != revision:
            raise RequestError("案卷已更新，请用当前版本重试核验。")
        if review.get("documentId") is not None:
            (stage / "document.docx").write_bytes(workspace.blob(review["hash"]))
        corpus = directory(stage / "materials", create=True)
        by_id = {material.get("id"): material for material in current["snapshot"]["materials"]}
        visual_supplements = [source["path"] for source in manifest["documents"] if source["path"] not in projected
                              and Path(source["path"]).suffix.lower() in VISUAL_FORMATS
                              and by_id[source["document_id"]].get("parserSupplement") is True]
        for source in manifest["documents"]:
            if cancelled.is_set():
                raise RequestError("准备已取消。")
            target = corpus / source["path"]
            directory(target.parent, create=True)
            target.write_bytes(workspace.blob(source["sha256"]))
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
        '[model]\nbase_url = ""\nname = "qwen3.8-flash"\napi_key_env = "LAWVERIFY_CLOUD_TOKEN"\ntimeout_seconds = 30\n'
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
                    "events": [dict(event) for event in self.events if event["seq"] > after],
                    "eventsDropped": after < self.discarded_through}


class Reviews:
    def __init__(self, workspace):
        self.workspace = workspace
        self.history = ReviewHistory(workspace) if isinstance(workspace, Workspace) else None
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.jobs = {}
        self.prepare_lock = Lock()

    def prepare(self, request, job):
        with self.prepare_lock:
            for attempt in range(ASSOCIATION_RECOVERY_LIMIT + 1):
                if job["cancelled"].is_set():
                    raise RequestError("准备已取消。")
                try:
                    return preparation.prepare(self.workspace, request, job)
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
            if supplement_tasks and (not isinstance(selection, dict) or not selection.get('supplementTaskIds')):
                raise RequestError('补证材料尚待确认定向重核。')
            if pending_edit_review(document, receipt) and (not isinstance(selection, dict) or selection.get("editRevision") is None):
                raise RequestError("当前主张调整尚待确认定向重核。")
            if selection is not None:
                from .claim_operations import current_plan, edit_selection_scope, plan_binding, selection_scope, supplement_selection_scope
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
                                                       preparation.inputs(self.workspace, request, job['cancelled'])[0], allow_expansion=selection['allowExpansion'], base=scope)
                if scope is None:
                    raise RequestError('指定主张重核范围无效。')
                if selection.get("requiredFragmentIds") != scope["required_fragment_ids"]:
                    raise RequestError("主张依赖范围已变化，请重新确认。")
                (folder / "claim-selection.json").write_bytes(encode(scope))
            manifest, omitted, options = preparation.restore(self.workspace, request, folder, job["cancelled"])
            connections = json.loads(read_file(folder / "review" / "associated" / "connections.json", MAX_MESSAGE))
            process_timeout = desktop_document_timeout(connections["blocks"]) + DESKTOP_PROCESS_GRACE
            if self.history is not None and not review.get("forceFull", False):
                with self.workspace.lock():
                    prior = self.history.select(case_id, review["documentId"], request["revision"], include_partial=True)
                if prior is not None and ((prior["status"] == "PARTIAL" and prior["receipt"].get("omitted_materials", []) == omitted)
                                          or (prior["status"] == "COMPLETE" and not omitted)):
                    (folder / "prior-review.json").write_bytes(encode(prior))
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
                                           "--progress", *options, *source_options,
                                           *(["--force-full"] if review.get("forceFull") is True else []),
                                           timeout=process_timeout, cancelled=job["cancelled"],
                                           on_progress=collect)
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
                with self.workspace.lock():
                    current = self.workspace.latest(case_id)
                    if current is None or job["cancelled"].is_set():
                        raise RequestError("案卷已撤去或核验已取消。")
                    try:
                        self.history.save(case_id, review["documentId"], request["revision"], run_id, result, dependencies, materials)
                    except (RequestError, OSError, ValueError):
                        result.pop("history_run_id", None)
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
            else:
                with self.workspace.lock():
                    current = self.workspace.latest(case_id)
                    if not current or current["revision"] != request["revision"]:
                        raise RequestError("案卷已更新，请用当前版本重试核验。")
            return result

    def handle(self, request):
        op, review = request["op"], request.get("review", {})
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
                return record | {"decisions": self.history.decisions(case_id, review["runId"])}
        if op in {"startEvidenceReview", "startEvidencePreparation", "getEvidencePreparation", "getClaimDecompositionPage", "previewClaimEdit", "commitClaimEdit"}:
            index_only = op != "startEvidenceReview" and review.get("documentId") is None and review.get("hash") is None
            if (not is_id(request.get("caseId")) or (not index_only and (not is_id(review.get("documentId")) or not is_digest(review.get("hash"))))
                    or review.get("stage") not in STAGES or type(request.get("revision")) is not int or request["revision"] < 1
                    or type(review.get("forceFull", False)) is not bool
                    or type(review.get("allowOnline", False)) is not bool
                    or type(review.get("retryDecomposition", False)) is not bool
                    or review.get("retryDecomposition") and (op != "startEvidencePreparation" or index_only or not review.get("allowOnline"))):
                raise RequestError("本机核验输入无效。")
            if op == "getEvidencePreparation":
                return preparation.status(self.workspace, request, Event())
            if op in {"getClaimDecompositionPage", "previewClaimEdit", "commitClaimEdit"}:
                from .claim_operations import page, edit
                return page(self.workspace, request) if op == "getClaimDecompositionPage" else edit(self.workspace, request)
            if len(self.jobs) >= 32:
                for key, value in list(self.jobs.items()):
                    if value["future"].done() and value.get("read_final"):
                        del self.jobs[key]
                        if len(self.jobs) < 32:
                            break
            if sum(not value["future"].done() for value in self.jobs.values()) >= 4 or len(self.jobs) >= 32:
                raise RequestError("本机核验任务已满，请稍后重试。")
            job_id, job = uuid4().hex, {"cancelled": Event(), "step": 0, "progress": ReviewProgress(), "run_id": uuid4().hex}
            job['identity'] = {'caseId': request['caseId'], 'revision': request['revision'], 'documentId': review.get('documentId'),
                               'hash': review.get('hash'), 'kind': 'review' if op == 'startEvidenceReview' else 'preparation',
                               'stage': review['stage'], 'allowOnline': review.get('allowOnline', False), 'runId': job['run_id'],
                               'forceFull': review.get('forceFull', False), 'claimSelection': review.get('claimSelection'),
                               'retryDecomposition': review.get('retryDecomposition', False)}
            job["future"] = self.pool.submit(self.prepare if op == "startEvidencePreparation" else self.run, request, job)
            self.jobs[job_id] = job
            return {"jobId": job_id, "step": 0, "done": False, 'identity': job['identity']}
        job = self.jobs.get(review.get("jobId"))
        if op == "cancelEvidenceReview":
            if job:
                job["cancelled"].set()
                job["future"].cancel()
                del self.jobs[review["jobId"]]
            return True
        if not job:
            raise RequestError("本机核验任务已失效，请重新核验。")
        result = {"done": job["future"].done(), "step": job["step"]}
        if 'identity' in job:
            result['identity'] = job['identity']
        if result["done"]:
            job["read_final"] = True
            try:
                result["result"] = job["future"].result()
            except RequestError as error:
                result["error"] = str(error)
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
