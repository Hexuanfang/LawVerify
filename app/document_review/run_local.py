"""启动本案的检索和 Harness，执行既有文书核验流程。"""

import argparse
import json
import math
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, contextmanager, nullcontext
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from time import monotonic, sleep

from .association import MAX_CATALOG, get_json, indexed_evidence, json_bytes, source_catalog
from .claim_batches import PriorBatchUnresolved
from .coverage import validate_anchors
from .review import finish, publish_receipt
from .review_plan import build_mapping, procedural_evidence, requested_evidence
from .task_flow import document_execution


ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "harness"
sys.path.insert(0, str(HARNESS))

from evidence_harness import service
from evidence_harness.adapters.qwen import Qwen
from evidence_harness.adapters.retrieval import IndexBinding, LocalSearch
from evidence_harness.core.contracts import HarnessError, get_text, read_json, require
from evidence_harness.core.service_contracts import bounded_int, fields, load_authority
from evidence_harness.legal.legal_mcp import LegalMCP
from evidence_harness.runtime.config import (
    DESKTOP_MODEL_MAX_SECONDS, MODEL_CALL_MAX_SECONDS, Endpoint, Settings, model_call_limit, read_config,
)
from evidence_harness.verify import Verification
from evidence_harness.verification.case_legal import CaseLegalResults
from .case_pipeline import review_case, unavailable_case_review
from .incremental import (audit_targets, closed_result, fragment_dependencies, plan_reuse, plan_resume, runtime_fingerprint,
                          finish_dependencies, restrict_claim_reuse)


class RetryValidationError(ValueError):
    """仅向桌面返回可公开的重试校验类别。"""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def restore_reviewed_citations(results, profile, previous):
    """同一文书复用校验通过后，按已批准窗口和原事实日恢复精确引文的核验摘要。"""
    rules = profile.get("applicability", {})
    for issue in previous["receipt"].get("case_review", {}).get("issues", []):
        for application in issue.get("applicability", []):
            if application.get("status") != "REVIEWED_RULE_MATCH":
                continue
            rule = rules.get(application["rule_id"], {})
            if rule.get("approved") is not True or rule.get("version") != application["rule_version"]:
                continue
            date = application["period"]["first"]
            windows = [window for window in rule["windows"] if window["from"] <= date < window["until"]]
            if len(windows) != 1:
                continue
            window = windows[0]
            request = {**window["citation"], "event_date": date}
            if window.get("version_by_date") is True:
                request.pop("version")
            reference = application["citation"]
            if (request.get("mode") != "quote" or reference.get("citation", {}).get("status") != "VERIFIED_QUOTE"
                    or any(reference.get(field) != request[field] for field in ("law_id", "name", "provision"))
                    or reference.get("source", {}).get("locator") != request["provision"]
                    or ("version" in request and reference["source"]["version"] != request["version"])):
                continue
            results.remember(request, reference)


def was_full_review(previous):
    reasons = previous["receipt"].get("reuse", {}).get("reasons", {})
    return bool(reasons) and all(reason == "FORCE_FULL" for reason in reasons.values())


class DispatchGuard:
    """对跨进程中断的 D7 批次保留发送状态。仅在已有检查点目录内记录摘要。"""

    def __init__(self, path, identity, dependencies, reused, *, defer_until_send=False, audit=None, prior=None):
        from desktop_backend.files import MAX_MESSAGE, read_file
        from evidence_harness.verification.case_review import fingerprint

        self.pending = {}
        self.deferred = {} if defer_until_send else None
        self.attempts = {}
        self.lock = Lock()
        self.path = path.parent
        self.audit = audit
        self.scope = fingerprint([{key: value for key, value in identity.items() if key != "runId"}, dependencies])
        self.document = fingerprint([identity.get(key) for key in ("caseId", "documentId", "hash")])
        resolved = []
        for marker in self.path.glob("*.pending"):
            data = json.loads(read_file(marker, MAX_MESSAGE))
            if data.get("scope") != self.scope and data.get("document") != self.document:
                continue
            if prior and data.get("run_id") == prior["run_id"] and self.published_batch(data, prior, identity, dependencies):
                resolved.append(marker)
                continue
            if data.get("scope") != self.scope or not data.get("fragments"):
                raise PriorBatchUnresolved("MODEL_REQUEST_UNCONFIRMED")
            if not set(data["fragments"]).issubset(reused or {}):
                from desktop_backend.task_cost import batch_refunded

                if not audit or not batch_refunded(audit, data.get("run_id"), data.get("batch_id")):
                    raise PriorBatchUnresolved("MODEL_REQUEST_UNCONFIRMED")
            # 已验证回执落盘或该批次已全部退款后，才允许清理原标记。
            resolved.append(marker)
        # 任一批次仍需确认时，保留整轮标记，防止下次重试丢失核对依据。
        for marker in resolved:
            marker.unlink()

    def published_batch(self, data, prior, identity, dependencies):
        """已发布的部分回执允许明确重试未完成项，仍须核实原批次全部请求已结束。"""
        from desktop_backend.task_cost import account_identity
        from evidence_harness.verification.case_review import fingerprint

        if not self.audit or not data.get("batch_id") or data.get("document") != self.document:
            return False
        # 定向重试使用增量入口，批次身份仍须按原回执的核验模式校验。
        if was_full_review(prior):
            identity = {**identity, "forceFull": True}
        old = {**identity, "revision": prior["revision"]}
        old.pop("runId", None)
        selection = prior["receipt"].get("reuse", {}).get("claimSelection")
        if selection:
            # 原定向范围仅用于校验已结算批次，重试仍由未完成片段决定。
            try:
                checkpoint = get_json(self.path / f"{prior['run_id']}.json")
                original_identity = checkpoint["identity"]
                selected = original_identity["claimSelection"]
                if (selected["requiredFragmentIds"] != selection["required_fragment_ids"]
                        or selected["allowExpansion"] != selection["allow_expansion"]):
                    return False
                old["claimSelection"] = selected
                if original_identity != {**old, "runId": prior["run_id"]}:
                    return False
            except (KeyError, OSError, TypeError, ValueError):
                return False
        # 原发送身份使用独立审计前的依赖，审计后会追加重核原因。
        saved = prior["dependencies"]
        fragments = {key: row.copy() for key, row in dependencies.get("fragments", {}).items()}
        for key, entry in fragments.items():
            if "fingerprint" in entry and "fingerprint" in saved["fragments"][key]:
                entry["fingerprint"] = saved["fragments"][key]["fingerprint"]
        original = {**dependencies, "runtime_sha256": saved["runtime_sha256"],
                    "snapshot": saved["snapshot"], "scope": saved["scope"]}
        if "profile_sha256" in saved:
            original["profile_sha256"] = saved["profile_sha256"]
        if fragments:
            original["fragments"] = fragments
        if (data.get("scope") != fingerprint([old, original])
                and not self.matches_previous_dispatch(data, prior, old, original)):
            return False
        if not any(b["fragment_ids"] == data.get("fragments") for b in prior["receipt"]["batches"]):
            return False
        with self.audit.connect() as db:
            rows = db.execute("""SELECT a.account_sha256,e.state FROM attempts a
                JOIN runs r ON r.run_id=a.run_id AND r.state='partial' AND r.end_ns IS NOT NULL
                JOIN events s ON s.sequence=a.start_event AND s.run_id=a.run_id AND s.task_id=a.task_id
                LEFT JOIN events e ON e.sequence=a.end_event AND e.run_id=a.run_id AND e.task_id=a.task_id
                WHERE a.run_id=? AND a.request_id IS NOT NULL AND s.dependencies=?
                  AND EXISTS (SELECT 1 FROM events d WHERE d.run_id=a.run_id AND d.task_id=?
                              AND d.action='D7' AND d.state='completed')""",
                (prior["run_id"], json.dumps([data["batch_id"]]), data["batch_id"])).fetchall()
            owner = account_identity()
            if not rows:
                return self._published_unsent(db, prior["run_id"], data["batch_id"], owner)
        return all(account == owner and state in {"completed", "refunded", "refund_pending", "not_sent"}
                   for account, state in rows)

    @staticmethod
    def _published_unsent(db, run_id, batch_id, owner):
        """法源本地解析可完成，但同批模型评估均在网关预留前被拦截。"""
        # 无请求记录本身不代表未发送。核对原运行账号、批次发布和全部模型尝试终态。
        owners = {row[0] for row in db.execute(
            "SELECT DISTINCT account_sha256 FROM attempts WHERE run_id=? AND request_id IS NOT NULL",
            (run_id,))}
        if not owner or owners != {owner}:
            return False
        if not db.execute("""SELECT 1 FROM attempts a JOIN runs r ON r.run_id=a.run_id
            JOIN events s ON s.sequence=a.start_event AND s.run_id=a.run_id AND s.task_id=a.task_id
            JOIN events e ON e.sequence=a.end_event AND e.run_id=a.run_id AND e.task_id=a.task_id
            WHERE a.run_id=? AND r.state='partial' AND r.end_ns IS NOT NULL AND a.task_id=?
            AND s.action='D7' AND s.state='started' AND e.action='D7' AND e.state='completed'""",
                          (run_id, batch_id)).fetchone():
            return False
        rows = db.execute("""SELECT s.action, e.state, a.request_id FROM events s
            LEFT JOIN attempts a ON a.start_event=s.sequence AND a.run_id=s.run_id AND a.task_id=s.task_id
            LEFT JOIN events e ON e.sequence=a.end_event AND e.run_id=s.run_id AND e.task_id=s.task_id
                AND e.action=s.action AND e.dependencies=s.dependencies
            WHERE s.run_id=? AND s.dependencies=? AND s.state='started'
                AND (s.action LIKE 'F7.%' OR s.action LIKE 'gateway.%' OR a.request_id IS NOT NULL)""",
                          (run_id, json.dumps([batch_id]))).fetchall()
        return bool(rows) and all(action == "F7.evaluate" and state == "not_sent" and request is None
                                  for action, state, request in rows)

    def matches_previous_dispatch(self, data, prior, identity, original):
        """旧版连续重试用来源轮次的配置和运行摘要登记发送身份。"""
        from desktop_backend.files import is_id
        from evidence_harness.verification.case_review import fingerprint

        source_id = prior["receipt"].get("reuse", {}).get("source_run_id")
        if not is_id(source_id) or source_id == prior["run_id"]:
            return False
        try:
            source = get_json(self.path / f"{source_id}.json")
            previous = source["dependencies"]
            if (source["run_id"] != source_id or source["status"] != "PARTIAL"
                    or source["receipt_sha256"] != fingerprint(source["receipt"])
                    or source["receipt"]["document"] != prior["receipt"]["document"]
                    or previous["materials"] != original["materials"]
                    or previous["projection_sha256"] != original["projection_sha256"]):
                return False
            legacy = {**original, "profile_sha256": previous["profile_sha256"],
                      "runtime_sha256": previous["runtime_sha256"]}
            return data.get("scope") == fingerprint([identity, legacy])
        except (KeyError, OSError, TypeError, ValueError):
            return False

    def begin(self, number, ids, batch_id=None):
        if self.deferred is not None:
            with self.lock:
                self.deferred[tuple(ids)] = (number, batch_id)
            return
        self.mark(number, ids, batch_id)

    def mark(self, number, ids, batch_id):
        from desktop_backend.files import encode, publish

        marker = self.path / f"{self.scope}-{number}.pending"
        data = {"scope": self.scope, "document": self.document, "fragments": ids}
        if self.audit is not None and batch_id:
            data.update(run_id=self.audit.run_id, batch_id=batch_id)
        publish(marker, encode(data))
        self.pending[number] = marker

    def before_send(self, payload):
        if self.deferred is not None:
            ids = tuple(item["fragment_id"] for item in payload["items"])
            with self.lock:
                number, batch_id = self.deferred[ids]
                if number not in self.pending:
                    self.mark(number, ids, batch_id)

    def complete(self, number):
        marker = self.pending.pop(number, None)
        if marker is not None:
            marker.unlink()

    def observe(self, payload, event):
        if not event.action.startswith(("F7.", "F8.")):
            return
        key = tuple(item["fragment_id"] for item in payload["items"])
        with self.lock:
            self.attempts.setdefault(key, {})[event.task_id] = event.state

    def unsent(self, ids):
        with self.lock:
            states = self.attempts.get(tuple(ids), {}).values()
            return bool(states) and all(state == "not_sent" for state in states)


@dataclass(frozen=True)
class RunEndpoint(Endpoint):
    token: str = field(repr=False)

    def key(self):
        return self.token


def prepare(work, config, *, bind_desktop_policy=False):
    catalog = work / "associated" / "case.catalog.json"
    snapshot = work / "associated" / "case.snapshot.json"
    index = work / "index.sqlite"
    connections = get_json(work / "associated" / "connections.json")
    scope, documents = source_catalog(index)
    require(connections["scope"] == scope, "INDEX_PROVENANCE_MISMATCH")
    data, directory = read_config(config or HARNESS / "config.example.toml")
    case = fields(data.get("case"), "INVALID_CONFIG", ("catalog",), ("allow_model_transfer",))
    code = "INVALID_SERVICE_CONFIG"
    options = fields(data.get("service"), code, ("snapshot",),
                     ("port", "api_key_env", "max_concurrent_requests", "review_profile", "index_generation"))
    if bind_desktop_policy:
        case["catalog"] = str(catalog)
    elif config is not None:
        require((directory / get_text(case["catalog"], code, 1024)).resolve() == catalog.resolve()
                and (directory / get_text(options["snapshot"], code, 1024)).resolve() == snapshot.resolve(),
                "HARNESS_CONFIG_WORK_MISMATCH")
    if config is not None:
        require(options.get("index_generation", scope["index_generation"]) == scope["index_generation"],
                "INDEX_PROVENANCE_MISMATCH")
    else:
        case["catalog"] = str(catalog)
        case["allow_model_transfer"] = False
    settings = Settings._from_config(data, directory)
    limit = model_call_limit(settings.model) if bind_desktop_policy else MODEL_CALL_MAX_SECONDS
    settings = replace(settings, model=replace(settings.model, timeout=min(settings.model.timeout, limit)))
    if settings.allow_model_transfer:
        settings.model.key()
    authority = load_authority(snapshot, settings.catalog)
    require(connections["snapshot"] == asdict(authority.snapshot)
            and (authority.snapshot.case_id, authority.snapshot.snapshot_id) == (scope["case_id"], scope["snapshot_id"]),
            "CASE_SCOPE_MISMATCH")
    profile = (read_json(directory / get_text(options["review_profile"], code, 1024), "INVALID_REVIEW_PROFILE")
               if "review_profile" in options else None)
    direction = profile.get("direction_review") if isinstance(profile, dict) else None
    if (isinstance(direction, dict) and direction.get("approved") is True
            and direction.get("snapshot") == asdict(authority.snapshot) and isinstance(direction.get("checks"), dict)):
        # 配置显式指定的候选可以不在首轮召回中；只从本轮同代索引重新取得。
        ids = list(requested_evidence(direction["checks"]))
        for check_id in direction["checks"]:
            ids.extend(procedural_evidence(profile, connections.get("procedure", {}), check_id))
        extra = indexed_evidence(index, scope, documents, set(ids) - settings.catalog.initial.keys() - authority.procedure_sources.keys(),
                                 MAX_CATALOG - len(settings.catalog.initial))
        recovered = {key: settings.catalog.retrieved(row | {"location": row["locator"]["location"]})
                     for key, row in extra.items()}
        require(all(key == row.evidence_id for key, row in recovered.items()), "EVIDENCE_ID_MISMATCH")
        if recovered:
            settings = replace(settings, catalog=replace(settings.catalog, initial=settings.catalog.initial | recovered))
    limit = bounded_int(options.get("max_concurrent_requests", 4), code, 1, 32)
    return settings, authority, IndexBinding(**scope), profile, LegalMCP(data.get("legal_mcp")), limit


@contextmanager
def search_server(index, token, secret_names):
    from retrieval.doclingrag.model_channel import CHANNEL

    if os.environ.get(CHANNEL):
        from retrieval.doclingrag.http_search import create_server

        # 本进程只持有本轮绑定的索引与端口，推理由桌面宿主完成。
        with create_server(index, token, 0) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            try:
                yield server.server_port
            finally:
                server.shutdown()
                thread.join()
        return
    default_python = ROOT / "parsing/docling-cpu/runtime/python.exe" if os.name == "nt" else sys.executable
    python = Path(os.environ.get("LOCAL_EVIDENCE_RETRIEVAL_PYTHON", default_python)).resolve(strict=True)
    excluded = {name.upper() for name in secret_names}
    environment = {key: value for key, value in os.environ.items() if key.upper() not in excluded}
    environment["LOCAL_SEARCH_TOKEN"] = token
    with TemporaryDirectory(prefix=".harness-search-", dir=index.parent) as temporary:
        ready = Path(temporary) / "port"
        worker = ROOT / "document_review" / "_search_worker.py"
        if not worker.is_file():
            worker = worker.with_suffix(".pyc")
        with subprocess.Popen([str(python), "-B", str(worker), str(index), str(ready)],
                              cwd=ROOT, env=environment, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
            try:
                deadline = monotonic() + 30
                while child.poll() is None and monotonic() < deadline:
                    if ready.is_file():
                        yield int(ready.read_text(encoding="ascii"))
                        return
                    sleep(0.05)
                raise ValueError("本地检索服务启动失败。请核对检索 Python、模型及当前索引。")
            finally:
                if child.poll() is None:
                    child.stdin.close()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()


@contextmanager
def harness_server(app, limit):
    server = service.create_server(app, limit)
    server.config.timeout_graceful_shutdown = 5
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((service.HOST, 0))
        port = listener.getsockname()[1]
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.02)
            require(server.started, "HARNESS_START_FAILED")
            yield port
        finally:
            server.should_exit = True
            thread.join(8)
            require(not thread.is_alive(), "HARNESS_SHUTDOWN_FAILED")


@document_execution
def verify(work, config, timeout, output, *, bind_desktop_policy=False, progress=None, document_timeout=None,
           previous=None, dependency_output=None, force_full=False, legal_source_cache=None, legacy_legal_source_cache=None, claim_selection=None,
           checkpoint_path=None, checkpoint_identity=None, on_published=None):
    from .task_flow import compatibility, current
    flow = current()
    legacy = compatibility()
    if legacy and previous and previous.get("status") != "PARTIAL":
        previous = None
    work = work.resolve(strict=True)
    started = monotonic()
    inventory_path = work / "associated" / "coverage-inventory.json"
    inventory = get_json(inventory_path) if inventory_path.is_file() else None
    if inventory and inventory.get("blocked_reason"):
        if not flow.prepared:
            flow.restored("D6", inventory)
        return finish(work, 0, secrets.token_urlsafe(32), timeout, output=output, progress=progress,
                      case_aggregate=lambda receipt, _: unavailable_case_review(receipt, inventory["blocked_reason"]),
                      on_published=on_published)
    settings, authority, binding, profile, legal, limit = prepare(work, config, bind_desktop_policy=bind_desktop_policy)
    connections = get_json(work / "associated" / "connections.json")
    anchors = validate_anchors(inventory, asdict(authority.snapshot), authority.text, connections["blocks"])
    mapping = build_mapping(connections, authority, settings.catalog, profile, anchors)
    if not flow.prepared:
        flow.restored("D6", [connections, profile, asdict(authority.snapshot)])
    retry = get_json(work.parent / "retry-incomplete.json") if (work.parent / "retry-incomplete.json").is_file() else None
    case_number = None
    if bind_desktop_policy:
        case_number_path = work.parent / "current-case-number.json"
        number = get_json(case_number_path) if case_number_path.is_file() else (retry or {}).get("caseNumber")
        if isinstance(number, str) and number.strip():
            case_number = number.strip()
    payment_proofs = {}
    # 普通付款在全量与定向核验中都按本轮索引重新证明。已批准的专项检查
    # 在强制全量时仍须独立评估各项要求，不能由普通交易证明替代。
    # 重试须沿用原批次的证明路径。全量专项原本未启用普通付款证明，
    # 重试时新增证明会改变已落盘批次的依赖指纹，导致无法核对发送状态。
    full_specialty = bool(mapping["items"]) and (force_full or bool(retry and previous and was_full_review(previous)))
    if not legacy and bind_desktop_policy and settings.allow_model_transfer and not full_specialty:
        from harness.evidence_harness.runtime.skill_runtime import invoke_skill
        payment_proofs = invoke_skill("F6", "prove", work, connections, authority, settings.catalog, profile, anchors)
    dependencies, reused, reuse_report = None, None, None
    if dependency_output is not None or previous is not None or claim_selection is not None or checkpoint_path is not None:
        dependencies = fragment_dependencies(work, authority, settings, legal, profile, connections, mapping, anchors,
                                             payment_proofs=payment_proofs)
        if retry:
            audit_only = retry.get("auditOnly", False)
            expected = "COMPLETE" if audit_only else "PARTIAL"
            if (not previous or previous.get("run_id") != retry["runId"] or previous["status"] != expected
                    or force_full or claim_selection is not None or not bind_desktop_policy):
                raise RetryValidationError("RETRY_RECEIPT_MISSING", "定向重试所需的原核验回执不可用。")
            old = previous["dependencies"]
            compatible = dependencies
            if old["profile_sha256"] != dependencies["profile_sha256"] and not authority.procedure_sources:
                # 保存部分回执会推进案卷版本。仅回代当前配置中与本轮完全一致的快照，
                # 其余字段必须逐字匹配原回执的配置摘要。
                from evidence_harness.verification.case_review import fingerprint

                prior_profile = {
                    name: {**section, "snapshot": old["snapshot"]}
                    if isinstance(section, dict) and section.get("snapshot") == dependencies["snapshot"]
                    else section for name, section in (profile or {}).items() if name != "claim_completion"
                }
                compatible = {**compatible, "profile_sha256": fingerprint(prior_profile)}
            if old["runtime_sha256"] != dependencies["runtime_sha256"]:
                # 每次只回代一整套已验收版本，不混用不同版本的模块指纹。
                prior_settings = settings
                if bind_desktop_policy and settings.model.timeout == DESKTOP_MODEL_MAX_SECONDS:
                    # 旧策略的 TOML 时限按浮点数参与指纹。仅回代已知旧策略，不忽略其他配置差异。
                    prior_settings = replace(settings, model=replace(settings.model, timeout=30.0))
                for patch in ("desktop_30s", "portable_042", "release_042", "prior", "previous", "latest"):
                    runtime = runtime_fingerprint(prior_settings, legal, compatible_patch=patch)
                    if runtime == old["runtime_sha256"]:
                        break
                else:
                    raise RetryValidationError("RETRY_RUNTIME_CHANGED", "当前版本与原核验运行环境不匹配。")
                compatible = {**compatible, "runtime_sha256": runtime}
            reused, reuse_report = plan_resume(work, authority, settings, compatible, connections, previous,
                                               incomplete_only=True, profile=profile, anchors=anchors,
                                               current_case_number=case_number)
            targets = [row["fragment_id"] for row in previous["receipt"]["items"]
                       if row["result"]["conclusion"]["status"] in {"INCOMPLETE", "INVALID_INPUT"}]
            if audit_only:
                if targets or reuse_report["rerun_fragment_ids"] or len(reused) != len(connections["blocks"]):
                    raise RetryValidationError("RETRY_DEPENDENCIES_CHANGED", "原回执不能完整复用，已停止本地重审。")
                reuse_report["audit_only"] = True
            elif not targets or reuse_report["rerun_fragment_ids"] != targets:
                raise RetryValidationError("RETRY_DEPENDENCIES_CHANGED", "已完成片段无法安全复用，已停止定向重试。")
        elif not force_full and previous and previous.get("status") == "PARTIAL":
            reused, reuse_report = plan_resume(work, authority, settings, dependencies, connections, previous)
            supplement = bool(claim_selection and claim_selection.get("supplement_task_ids") and payment_proofs
                              and not previous.get("identity"))
            if previous.get("identity") or supplement:
                closed, closed_report = plan_reuse(work, authority, settings, profile or {}, dependencies, anchors,
                                                   previous, allow_partial_checkpoint=True, supplement_payment_only=supplement)
                reused.update(closed)
                reuse_report["reasons"].update({key: closed_report["reasons"][key] for key in closed})
                reuse_report["reused_fragment_ids"] = [key for key in dependencies["fragments"] if key in reused]
                reuse_report["rerun_fragment_ids"] = [key for key in dependencies["fragments"] if key not in reused]
        else:
            reused, reuse_report = plan_reuse(work, authority, settings, profile or {}, dependencies, anchors, None if force_full else previous)
            if not force_full and previous and previous.get("status") == "COMPLETE":
                exact, exact_report = plan_resume(work, authority, settings, dependencies, connections, previous, profile=profile)
                reused.update(exact)
                reuse_report["reasons"].update({key: exact_report["reasons"][key] for key in exact})
                reuse_report["reused_fragment_ids"] = [key for key in dependencies["fragments"] if key in reused]
                reuse_report["rerun_fragment_ids"] = [key for key in dependencies["fragments"] if key not in reused]
        # 只在最近回执没有可复用片段时回查更早的普通付款证明。
        # 保留最近一轮的 F9 重核任务，不从旧回执恢复人工意见或未完成结果。
        if (not reused and not force_full and not legacy and bind_desktop_policy and claim_selection is None
                and payment_proofs and previous and previous.get("status") == "COMPLETE"
                and not previous.get("identity")):
            path = work.parent / "prior-payment.json"
            if path.is_file():
                alternate = get_json(path)
                if alternate.get("status") == "COMPLETE":
                    candidate, report = plan_reuse(work, authority, settings, profile or {}, dependencies, anchors,
                                                  alternate, supplement_payment_only=True)
                    blocked = audit_targets(previous["receipt"])
                    reused = {key: value for key, value in candidate.items() if key not in blocked}
                    if reused:
                        previous = alternate
                        reuse_report["source_run_id"] = report["source_run_id"]
                        reuse_report["reasons"].update({key: report["reasons"][key] for key in reused})
                        reuse_report["reused_fragment_ids"] = list(reused)
                        reuse_report["rerun_fragment_ids"] = [key for key in dependencies["fragments"] if key not in reused]
        if flow and reused:
            task_id = flow.restored("D7.reuse", [previous["run_id"], previous["receipt_sha256"], sorted(reused)],
                                    after=("D6",), previous=flow.resumed)
            flow.accepted_result(task_id)
        if force_full:
            reuse_report["reasons"] = {key: "FORCE_FULL" for key in dependencies["fragments"]}
        if claim_selection is not None:
            if restrict_claim_reuse(dependencies, reused, reuse_report, claim_selection):
                publish_receipt(work.parent / "claim-selection-blocked.json", reuse_report["claimSelection"])
                raise ValueError("指定主张重核需要扩大范围")
        if dependency_output is not None:
            publish_receipt(dependency_output, dependencies)
    def defer_payment_audit(results):
        # 仅限本轮已重新证明、独立批准且绑定唯一原件的付款。恢复时仍按依赖重验。
        entries = dependencies["fragments"]
        if not payment_proofs or entries.keys() != payment_proofs.keys():
            return False
        for key, entry in entries.items():
            check_id, _, source = payment_proofs[key]
            if (not entry["eligible"] or entry["check_ids"] != [check_id]
                    or entry.get("payment_source") != source.evidence_id):
                return False
        return all(closed_result(value, entries[key]["check_ids"]) for key, value in results.items())

    # 在依赖核对之后注入本机案号，兼容旧回执的准备配置摘要。
    if case_number and not (retry and retry.get("auditOnly")):
        profile = {**(profile or {}), "current_case_number": case_number}
    guard = None
    if checkpoint_path is not None and settings.allow_model_transfer and checkpoint_identity.get("allowOnline"):
        # 仅桌面网关的闭合付款批次可延后标记，模型与法源发送均经过计费入口。
        defer_send = (flow.audit is not None and os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") == "1"
                      and settings.model.key_env == "LAWVERIFY_CLOUD_TOKEN" and defer_payment_audit(reused or {}))
        # 发送标记与本轮落盘回执使用同一份依赖。兼容摘要仅用于复用校验。
        guard = DispatchGuard(checkpoint_path, checkpoint_identity, dependencies, reused,
                              defer_until_send=defer_send, audit=flow.audit, prior=previous if retry else None)

    initial = {block["id"]: block["citations"]["evidence"] for block in connections["blocks"]} if checkpoint_path else None

    def save_checkpoint(receipt):
        from evidence_harness.verification.case_review import fingerprint

        receipt = {**receipt, "initial_candidates": initial}
        # 只复制会被 finish_dependencies 修改的片段记录，避免反复深拷贝来源和规则。
        staged = {**dependencies, "fragments": {key: row.copy() for key, row in dependencies["fragments"].items()}}
        record = {"identity": checkpoint_identity, "run_id": checkpoint_identity["runId"], "status": "PARTIAL",
                  "procedure": receipt["procedure"], "receipt": receipt, "receipt_sha256": fingerprint(receipt),
                  "dependencies": finish_dependencies(staged, receipt)}
        publish_receipt(checkpoint_path, record, replace_existing=True, compact=True)
        if flow:
            flow.checkpoint("D7.checkpoint", record["receipt_sha256"], "partial")
    search_token, service_token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    secret_names = {settings.model.key_env, *legal.keys.values(), "LAWVERIFY_CLOUD_TOKEN", "DASHSCOPE_API_KEY", "YUANDIAN_MCP_TOKEN",
                    "PKULAW_MCP_TOKEN", "HARNESS_SERVICE_TOKEN", "DOCUMENT_REVIEW_MODEL_TOKEN", "PYTHONPATH"}
    with (legal.document_sources(legal_source_cache, legacy_path=legacy_legal_source_cache, refresh=force_full),
          ExitStack() as services):
        search_lock = Lock()
        search_ready = None
        search_resources = services.enter_context(ExitStack())
        client = None

        def start_search():
            nonlocal client
            with search_lock:
                if client is None:
                    port = search_resources.enter_context(search_server(work / "index.sqlite", search_token, secret_names))
                    endpoint = RunEndpoint(f"http://127.0.0.1:{port}/search", "LOCAL_SEARCH_TOKEN",
                                           settings.retrieval.timeout, search_token)
                    client = LocalSearch(replace(settings, retrieval=endpoint), binding=binding)
                return client

        class DeferredSearch:
            def search(self, query, timeout):
                service_client = search_ready.result() if search_ready is not None else start_search()
                return service_client.search(query, timeout)

        verifier = Verification(settings, Qwen(settings), DeferredSearch())
        verifier.payment_proofs = payment_proofs
        if retry and retry.get("auditOnly"):
            # 所有片段已通过复用检查，本地审计不启动检索及模型服务。
            verifier = None
        elif not getattr(verifier, "payment_proofs", None):
            verifier.retrieval = start_search()
        elif len(verifier.payment_proofs) < len(connections["blocks"]):
            # 仅有部分原段可本地证明时，补检服务与核验准备重叠启动。
            # 退出时先等启动线程完成，再关闭本轮专用服务。
            pool = services.enter_context(ThreadPoolExecutor(max_workers=1))
            search_ready = pool.submit(start_search)
        legal_results = CaseLegalResults()
        if retry and retry.get("auditOnly"):
            restore_reviewed_citations(legal_results, profile or {}, previous)
        from evidence_harness.runtime.skill_runtime import observe_skills

        def aggregate(receipt, draft, sources=None):
            parents = flow.parents()
            return observe_skills(lambda event: flow.observe_skill(event, parents), review_case, work, authority,
                                  settings.catalog, profile, mapping, anchors, receipt, draft, legal_results,
                                  sources=sources)

        from evidence_harness.verification.case_review import fingerprint
        prior_receipt = None if force_full or not previous else previous.get("receipt")
        if prior_receipt and fingerprint(prior_receipt) != previous.get("receipt_sha256"):
            prior_receipt = None

        def complete_claims(tasks):
            from .claim_completion import pending_on_resume, run_alignment
            if progress:
                progress({"kind": "phase", "stage": "claim_completion", "done": 0, "total": len(tasks)})
            budget = document_timeout - (monotonic() - started) if document_timeout is not None else 90
            allowed = None
            pending = set()
            if claim_selection is not None:
                allowed = set(claim_selection["required_fragment_ids"])
            elif retry:
                allowed = set(reuse_report["rerun_fragment_ids"])
                pending = pending_on_resume(tasks, prior_receipt, reused)
            aligned = run_alignment(tasks, previous=prior_receipt, timeout=budget, flow=flow,
                                    allowed_fragments=allowed, allowed_checks=pending)
            if progress:
                progress({"kind": "phase", "stage": "claim_completion",
                          "done": sum(not r.get("blocked") for r in aligned.values()), "total": len(tasks)})
            return aligned

        completion = None
        if (bind_desktop_policy and settings.allow_model_transfer and (profile or {}).get("claim_completion")
                and os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") == "1" and not legacy and not (retry and retry.get("auditOnly"))):
            completion = (profile["claim_completion"], complete_claims)

        def research(receipt):
            if (not bind_desktop_policy or not settings.allow_model_transfer or not (profile or {}).get("automatic_research")
                    or os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") != "1" or (retry and retry.get("auditOnly"))):
                return
            if any(r.get("alignment", {}).get("blocked") for r in receipt.get("claim_review", {}).get("checks", [])):
                return
            from .automatic_research import run_research
            if progress:
                progress({"kind": "phase", "stage": "legal_research", "done": 0, "total": 1})
            budget = document_timeout - (monotonic() - started) if document_timeout is not None else 150
            run_research(receipt, profile, legal, timeout=budget, previous=prior_receipt, flow=flow)
            if progress:
                progress({"kind": "phase", "stage": "legal_research", "done": 1, "total": 1})

        def batch_observer(payload):
            record = flow.batch_observer(payload)

            def observe(event):
                if guard:
                    guard.observe(payload, event)
                record(event)

            return observe

        @contextmanager
        def request_scope(payload):
            from .task_flow import bind
            from desktop_backend.task_cost import paid_request
            from evidence_harness.runtime.plugins import meter_scope

            def meter(kind, request_id):
                before_send = (lambda: guard.before_send(payload)) if guard is not None else None
                return paid_request(kind, request_id, before_send=before_send, settle_interrupted=True)

            with bind(flow, flow.batch_identity(payload)), meter_scope(meter):
                yield

        server = nullcontext(0)
        if verifier is not None:
            app = service.create_app(verifier, authority, service_token, limit, review_profile=profile, legal_sources=legal,
                                     case_legal_results=legal_results, skill_observer=batch_observer,
                                     request_scope=request_scope, desktop=not legacy)
            server = harness_server(app, limit)
        with server as port:
            published = []
            remaining = None if document_timeout is None else document_timeout - (monotonic() - started)
            result = finish(work, port, service_token, timeout, output=output, progress=progress,
                          review_mapping=mapping, document_timeout=remaining,
                          shared_audit=not legacy,
                          case_aggregate=aggregate, research=research, completion=completion,
                          reused_results=reused, reuse_report=reuse_report, batch_workers=1 if legacy else min(2, limit),
                          on_checkpoint=save_checkpoint if checkpoint_path is not None else None,
                          defer_checkpoint_audit=defer_payment_audit if checkpoint_path is not None else None,
                          dispatch_guard=guard, on_published=published.append)
            if dependency_output is not None:
                publish_receipt(dependency_output, finish_dependencies(dependencies, published[0]), replace_existing=True)
            if on_published is not None:
                on_published(published[0])
            return result


def main():
    os.environ["LAWVERIFY_DESKTOP_GATEWAY"] = "1"
    parser = argparse.ArgumentParser(description="使用随项目交付的检索与 Harness 完成二次核验")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--config", type=Path, help="绑定当前案卷的 Harness 配置")
    parser.add_argument("--result", type=Path)
    parser.add_argument("--timeout", type=float, default=120.0)
    args = parser.parse_args()
    try:
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise ValueError("超时须为有限正数。")
        summary, output, incomplete = verify(args.work, args.config, args.timeout, args.result)
    except (HarnessError, OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        parser.exit(2, f"操作失败。{error}\n")
    sys.stdout.buffer.write(json_bytes({"output": str(output), "summary": summary}))
    return int(incomplete)


if __name__ == "__main__":
    raise SystemExit(main())
