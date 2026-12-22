"""启动本案的检索和 Harness，执行既有文书核验流程。"""

import argparse
import math
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

from .association import MAX_CATALOG, get_json, indexed_evidence, json_bytes, source_catalog
from .coverage import validate_anchors
from .review import finish, publish_receipt
from .review_plan import build_mapping, procedural_evidence, requested_evidence


ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "harness"
sys.path.insert(0, str(HARNESS))

from evidence_harness import service
from evidence_harness.adapters.qwen import Qwen
from evidence_harness.adapters.retrieval import IndexBinding, LocalSearch
from evidence_harness.core.contracts import HarnessError, get_text, read_json, require
from evidence_harness.core.service_contracts import bounded_int, fields, load_authority
from evidence_harness.legal.legal_mcp import LegalMCP
from evidence_harness.runtime.config import Endpoint, Settings, read_config
from evidence_harness.verify import Verification
from evidence_harness.verification.case_legal import CaseLegalResults
from .case_pipeline import review_case, unavailable_case_review
from .incremental import fragment_dependencies, plan_reuse, plan_resume, finish_dependencies, restrict_claim_reuse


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
    settings = replace(settings, model=replace(settings.model, timeout=min(settings.model.timeout, 30)))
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


def verify(work, config, timeout, output, *, bind_desktop_policy=False, progress=None, document_timeout=None,
           previous=None, dependency_output=None, force_full=False, legal_source_cache=None, legacy_legal_source_cache=None, claim_selection=None):
    work = work.resolve(strict=True)
    started = monotonic()
    inventory_path = work / "associated" / "coverage-inventory.json"
    inventory = get_json(inventory_path) if inventory_path.is_file() else None
    if inventory and inventory.get("blocked_reason"):
        return finish(work, 0, secrets.token_urlsafe(32), timeout, output=output, progress=progress,
                      case_aggregate=lambda receipt, _: unavailable_case_review(receipt, inventory["blocked_reason"]))
    settings, authority, binding, profile, legal, limit = prepare(work, config, bind_desktop_policy=bind_desktop_policy)
    connections = get_json(work / "associated" / "connections.json")
    anchors = validate_anchors(inventory, asdict(authority.snapshot), authority.text, connections["blocks"])
    mapping = build_mapping(connections, authority, settings.catalog, profile, anchors)
    dependencies, reused, reuse_report = None, None, None
    if dependency_output is not None or previous is not None or claim_selection is not None:
        dependencies = fragment_dependencies(work, authority, settings, legal, profile, connections, mapping, anchors)
        if not force_full and previous and previous.get("status") == "PARTIAL":
            reused, reuse_report = plan_resume(work, authority, settings, dependencies, connections, previous)
        else:
            reused, reuse_report = plan_reuse(work, authority, settings, profile or {}, dependencies, anchors, None if force_full else previous)
            if not force_full and previous and previous.get("status") == "COMPLETE":
                exact, exact_report = plan_resume(work, authority, settings, dependencies, connections, previous)
                reused.update(exact)
                reuse_report["reasons"].update({key: exact_report["reasons"][key] for key in exact})
                reuse_report["reused_fragment_ids"] = [key for key in dependencies["fragments"] if key in reused]
                reuse_report["rerun_fragment_ids"] = [key for key in dependencies["fragments"] if key not in reused]
        if force_full:
            reuse_report["reasons"] = {key: "FORCE_FULL" for key in dependencies["fragments"]}
        if claim_selection is not None:
            if restrict_claim_reuse(dependencies, reused, reuse_report, claim_selection):
                publish_receipt(work.parent / "claim-selection-blocked.json", reuse_report["claimSelection"])
                raise ValueError("指定主张重核需要扩大范围")
        if dependency_output is not None:
            publish_receipt(dependency_output, dependencies)
    search_token, service_token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    secret_names = {settings.model.key_env, *legal.keys.values(), "LAWVERIFY_CLOUD_TOKEN", "DASHSCOPE_API_KEY", "YUANDIAN_MCP_TOKEN",
                    "PKULAW_MCP_TOKEN", "HARNESS_SERVICE_TOKEN", "DOCUMENT_REVIEW_MODEL_TOKEN", "PYTHONPATH"}
    with (legal.document_sources(legal_source_cache, legacy_path=legacy_legal_source_cache, refresh=force_full),
          search_server(work / "index.sqlite", search_token, secret_names) as search_port):
        endpoint = RunEndpoint(f"http://127.0.0.1:{search_port}/search", "LOCAL_SEARCH_TOKEN",
                               settings.retrieval.timeout, search_token)
        settings = replace(settings, retrieval=endpoint)
        verifier = Verification(settings, Qwen(settings), LocalSearch(settings, binding=binding))
        legal_results = CaseLegalResults()
        app = service.create_app(verifier, authority, service_token, limit, review_profile=profile, legal_sources=legal,
                                 case_legal_results=legal_results)
        with harness_server(app, limit) as port:
            remaining = None if document_timeout is None else document_timeout - (monotonic() - started)
            result = finish(work, port, service_token, timeout, output=output, progress=progress,
                          review_mapping=mapping, document_timeout=remaining,
                          case_aggregate=lambda receipt, draft: review_case(work, authority, settings.catalog, profile,
                                                                          mapping, anchors, receipt, draft, legal_results),
                          reused_results=reused, reuse_report=reuse_report, batch_workers=min(2, limit))
            if dependency_output is not None:
                publish_receipt(dependency_output, finish_dependencies(dependencies, get_json(result[1])), replace_existing=True)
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
