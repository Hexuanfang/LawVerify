"""案卷内持久化索引及文书关联，核验时只读取已经发布的准备版本。"""

import json
import os
import shutil
import sqlite3
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, ExitStack
from threading import Event
from functools import lru_cache
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .files import MAX_MESSAGE, RequestError, directory, encode, extended_path, is_digest, read_file
from .runtime import ROOT, python_module


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


@lru_cache(maxsize=2)
def compatible_files():
    """仅对已核实的 D7 补丁沿用原准备配方。补丁外文件仍按实际内容计算。"""
    path = ROOT / "review-upgrade.json"
    if not path.is_file():
        return {}
    changes = read_json(path)
    if not isinstance(changes, dict) or not all(
            isinstance(row, dict) and is_digest(row.get("prior")) and is_digest(row.get("current"))
            for row in changes.values()):
        raise ValueError("核验升级清单无效。")
    return changes


def recipe_hash(path):
    actual = file_hash(path)
    change = compatible_files().get(path.relative_to(ROOT).as_posix())
    return change["prior"] if change and change["current"] == actual else actual


@lru_cache(maxsize=8)
def recipe(kind, include_ocr=True):
    # 随包代码和模型在进程生命周期内固定；软件升级后重新计算版本。
    raw = kind in {"raw", "visual_raw"}
    folders = ((ROOT / "retrieval" / "doclingrag", ROOT / "parsing" / "adapter")
               if kind == "index" or raw else (ROOT / "document_review",))
    files = [path for folder in folders for path in folder.rglob("*")
             if path.suffix in {".py", ".pyc"} and path.is_file()
             and not {"tests", "__pycache__"}.intersection(path.relative_to(folder).parts)]
    if kind != "index" and not raw:
        # document_review 的兼容入口委托 F2/F3 执行。规则升级须使旧拆解失效，材料索引可复用。
        skills = ROOT / "harness" / "evidence_harness" / "skills"
        for skill in ("harness-document-coverage", "harness-claim-normalization"):
            scripts = skills / skill / "scripts"
            files.extend(path for path in scripts.glob("*") if path.is_file() and path.suffix in {".py", ".pyc"})
    if kind == "index" or raw:
        adapter = ROOT / "parsing" / "adapter"
        if kind == "raw":
            files.extend(path for path in (ROOT / "document_review").glob("desktop.py*")
                         if path.is_file() and path.suffix in {".py", ".pyc"})
        if not include_ocr:
            # 纯 Word 原件走原生段落或 Word 转换器，均不调用视觉识别。
            files = [path for path in files if path.parent != adapter or path.stem != "document_ocr"]
        files.extend(adapter.glob("*VERSION.json"))
    if kind == "index":
        entries = [ROOT / "document_review" / "desktop.py", ROOT / "document_review" / "association.py",
                   ROOT / "document_review" / "indexing.py",
                   ROOT / "document_review" / "docx.py", ROOT / "desktop_backend" / "material_scope.py",
                   ROOT / "desktop_backend" / "review.py", Path(__file__)]
        files.extend(path if path.is_file() else path.with_suffix(".pyc") for path in entries)
    if not raw:
        model = "e5" if kind == "index" else "rerank"
        model_root = Path(os.environ.get("LAWVERIFY_MODEL_ROOT", ROOT))
        model_directory = model_root / "retrieval" / "models" / model
        model_files = [(str(path.relative_to(model_root)), file_hash(path))
                       for path in sorted(model_directory.rglob("*"))
                       if path.is_file() and path.name in {"model.onnx", "tokenizer.json"}]
    else:
        model_files = []
    return digest(sorted([(str(path.relative_to(ROOT)), recipe_hash(path)) for path in files] + model_files))


def read_json(path):
    return json.loads(read_file(path, MAX_MESSAGE))


def write_json(path, value):
    path.write_bytes(encode(value))


def policy_identity(case_id, revision, review):
    configured = os.environ.get("LAWVERIFY_EVIDENCE_POLICY_DIR", "").strip()
    if configured and review.get("documentId"):
        path = Path(configured) / f"{case_id}.toml"
        if not path.is_absolute() or path.is_symlink():
            raise RequestError("案卷核验授权配置路径无效。")
        if path.is_file():
            service = tomllib.loads(path.read_text(encoding="utf-8")).get("service", {})
            dependencies = []
            for name in ("snapshot", "review_profile"):
                if isinstance(service.get(name), str):
                    source = path.parent / service[name]
                    dependencies.append((name, file_hash(source) if source.is_file() else None))
            return {"mode": "external", "policy": str(path), "digest": file_hash(path),
                    "dependencies": dependencies, "revision": revision}
    if review.get("documentId") and review.get("allowOnline", False):
        if os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") != "1" or not os.environ.get("LAWVERIFY_CLOUD_TOKEN"):
            raise RequestError("在线准备需要登录 LawVerify 账号，请重新登录。")
        from .gateway import gateway_origin
        return {"mode": "online", "model": "qwen3.8-flash", "gateway": gateway_origin()}
    return {"mode": "local"}


def saved_source_key(workspace, case_id, snapshot, document, source_key, legacy_key):
    """旧版把构建代码摘要混入方案身份。实际案卷输入相同才延续原批准身份。"""
    from document_review.upstream import CASE_FIELDS

    context = document.get("reviewContext") or {}
    prior_key = context.get("sourceKey")
    if context.get("confirmed") is not True or not is_digest(prior_key) or prior_key == source_key:
        return source_key
    if is_digest(context.get("sourceInputsKey")):
        return prior_key if context["sourceInputsKey"] == source_key else source_key
    if prior_key == legacy_key:
        return prior_key

    def case_inputs(value):
        return {"case": {key: value.get(key) for key in CASE_FIELDS}, "materials": value["materials"],
                "documents": [{"id": row["id"], "file": row.get("workingFile") or row.get("file"),
                               "documentType": row.get("documentType")} for row in value["documents"]]}

    folder = directory(workspace.root / "cases" / case_id)
    original = None
    for version in reversed(workspace.versions(folder)):
        previous = workspace.read_version(folder, version)["snapshot"]
        row = next((item for item in previous["documents"] if item["id"] == document["id"]), None)
        selection = (row or {}).get("reviewContext") or {}
        if selection.get("confirmed") is not True or selection.get("sourceKey") != prior_key:
            break
        original = previous
    return prior_key if original is not None and case_inputs(original) == case_inputs(snapshot) else source_key


def needs_ocr_recipe(manifest):
    # 混合案卷、未知格式及旧版投影沿用完整依赖校验。
    return any(Path(row["path"]).suffix.lower() != ".docx" for row in manifest["documents"])


def ocr_refunds(workspace, case_id, manifest, review):
    from .review import VISUAL_FORMATS
    from .task_cost import refunded_ocr_requests

    if (review.get("allowOnline") is not True or os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") != "1"
            or not os.environ.get("LAWVERIFY_CLOUD_TOKEN")
            or not any(Path(row["path"]).suffix.lower() in VISUAL_FORMATS for row in manifest["documents"])):
        return set()
    return refunded_ocr_requests(directory(workspace.root / "cases" / case_id) / "task-audit-v1.sqlite")


def retry_discoveries(workspace, case_id, review, receipt):
    """回到原回执对应的关联清单。只还原其输入线索，缓存键仍用本次文书、材料和授权重算。"""
    from document_review.decomposition import PLAN_FILE, rebind_decomposition

    binding = (receipt.get("claimReview") or {}).get("binding") or {}
    expected = binding.get("association_run_key")
    if (not is_digest(expected) or not review.get("retryIncomplete")
            or receipt.get("historyRunId") != review["retryIncomplete"]
            or binding.get("document_version") != review["hash"]):
        return None
    try:
        root = directory(workspace.root / "cases" / case_id / "prepared" / "documents")
        keys = [path.name for path in root.iterdir() if is_digest(path.name)]
    except (OSError, ValueError):
        return None
    for key in keys:
        try:
            entry = cached(workspace, case_id, "documents", key)
            if not entry or entry[1].get("generation") != binding.get("index_generation"):
                continue
            plan = read_json(entry[0] / "associated" / PLAN_FILE)
            identity = plan["input_identity"]
            if (identity["document_id"] != review["documentId"] or identity["document_version"] != review["hash"]
                    or not identity.get("harness_discoveries")):
                continue
            bound = rebind_decomposition(plan, plan["snapshot"], receipt["snapshot"], receipt["scope"])
            if bound["association"]["run_key"] == expected:
                return identity["harness_discoveries"]
        except (KeyError, TypeError, AttributeError, ValueError, OSError, RequestError):
            continue
    return None


def inputs(workspace, request, cancelled):
    from .review import page_filters, review_inputs
    from document_review.upstream import CASE_FIELDS, context_input

    case_id, revision, review = request["caseId"], request["revision"], request["review"]
    manifest, projected, omitted, restrictions = review_inputs(workspace, case_id, revision, review, cancelled)
    filters = page_filters(manifest, restrictions)
    index_inputs = {"materials": manifest["documents"], "projections": projected, "excludedPages": filters}
    include_ocr = needs_ocr_recipe(manifest)
    # 两份独立模型各约 120 MB，冷启动时并行校验。缓存键仍包含全部文件内容摘要。
    if review.get("documentId") and recipe.cache_info().currsize == 0:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="review-recipe") as pool:
            index_recipe = pool.submit(recipe, "index", include_ocr)
            recipe("document")
            index_recipe.result()
    index_identity = {"recipe": recipe("index", include_ocr), **index_inputs}
    refunds = ocr_refunds(workspace, case_id, manifest, review)
    if refunds:
        # 账务变化只影响准备缓存，不改变已确认的程序来源。
        index_identity["ocrRefunds"] = sorted(refunds)
    index_key = digest(index_identity)
    policy = policy_identity(case_id, revision, review)
    upstream = None
    if review.get("documentId"):
        from .procedure_sources import source_rows
        with workspace.lock():
            check_current(workspace, request, cancelled)
            snapshot = workspace.latest(case_id)["snapshot"]
            document = next(row for row in snapshot["documents"] if row["id"] == review["documentId"])
            sources = source_rows(workspace, snapshot, manifest, restrictions, document["id"], review["hash"])
            source_inputs = {"document": review["hash"], "procedureSources": sources,
                             "case": {key: snapshot.get(key) for key in CASE_FIELDS}, "document_type": document.get("documentType")}
            source_inputs_key = digest({**source_inputs, "index": digest(index_inputs)})
            source_key = saved_source_key(workspace, case_id, snapshot, document,
                                          source_inputs_key,
                                          digest({**source_inputs, "index": index_key}))
        page_by_id = {row["materialId"]: set(row["pages"]) for row in restrictions if row["pages"] and not row["excluded"]}
        if page_by_id:
            snapshot = {**snapshot, "materials": [
                {**row, "parsedText": "", "regions": [region for region in row.get("regions", [])
                    if (region.get("locator") or {}).get("page") not in page_by_id[row["id"]]
                    and (region.get("locator") or {}).get("page")]}
                if row.get("id") in page_by_id else row for row in snapshot["materials"]]}
        upstream = context_input(snapshot, document, manifest, source_key, review["stage"])
        upstream["sourceInputsKey"] = source_inputs_key
        if document.get("claimEdits"):
            from document_review.claim_edits import validate_ledger
            validate_ledger(document["claimEdits"])
            upstream["decompositionContext"]["claim_edits"] = document["claimEdits"]
        prior_receipt = snapshot.get("harnessReceipts", {}).get(document["id"], {})
        prior_receipt = prior_receipt if isinstance(prior_receipt, dict) else {}
        prior_claims = prior_receipt.get("claimReview") or {}
        if (isinstance(prior_claims, dict) and prior_receipt.get("document", {}).get("sha256") == review["hash"]
                and prior_claims.get("binding", {}).get("document_version") == review["hash"]):
            discovered = []
            for row in prior_claims.get("diagnostics", []):
                if isinstance(row, dict) and row.get("kind") == "HARNESS_DISCOVERED_CLAIM":
                    for anchor in row.get("anchor_refs", []):
                        if (isinstance(anchor, dict) and anchor.get("origin") == "WORKING_DOCUMENT" and isinstance(anchor.get("quote"), str)
                                and 0 < len(anchor["quote"]) <= 4000 and type(anchor.get("start")) is int and type(anchor.get("end")) is int
                                and isinstance(anchor.get("block_id"), str)):
                            discovered.append({key: anchor[key] for key in ("origin", "block_id", "start", "end", "quote")})
            if review.get("retryIncomplete"):
                original = retry_discoveries(workspace, case_id, review, prior_receipt)
                if original:
                    upstream["decompositionContext"]["harness_discoveries"] = original
            elif discovered:
                upstream["decompositionContext"]["harness_discoveries"] = list({digest(row):row for row in discovered}.values())
                # 同一批准范围的证据补核应先完成，避免每次回执中新检出的词句反复重拆原任务。
                approvals = upstream.get("confirmed", {}).get("claimApproval") or {}
                if (not review.get("retryDecomposition") and not document.get("claimEdits")
                        and not document.get("evidenceScopeStale") and any(
                            row.get("reason") == "CLAIM_SCOPE_DIFFERENT" and not row.get("supplement")
                            and (row.get("alignment") or {}).get("relation") == "NONE" and row.get("binding")
                            and (approvals.get(row.get("check_id")) or {}).get("binding") == row["binding"]
                            and (approvals[row["check_id"]].get("decision") in {"approved", "confirmed"})
                            for row in prior_claims.get("checks", []) if isinstance(row, dict))):
                    original = retry_discoveries(workspace, case_id, {**review, "retryIncomplete": prior_receipt.get("historyRunId")}, prior_receipt)
                    if original:
                        upstream["decompositionContext"]["harness_discoveries"] = original
        upstream["procedureSources"] = sources
        upstream["managedPolicy"] = policy["mode"] == "external"
        confirmed_stage = upstream["confirmed"].get("stage")
        if confirmed_stage is not None and confirmed_stage != review["stage"]:
            raise RequestError("本轮程序阶段与已确认信息不一致，请重新确认。")
    from document_review.task_flow import compatibility
    execution = {"execution": "compatibility"} if compatibility() else {}
    if (upstream or {}).get("decompositionContext", {}).get("harness_discoveries"):
        execution["approvedProofVersion"] = 1
    document_key = digest({**execution, "index": index_key, "recipe": recipe("document"), "document": review.get("documentId"), "hash": review.get("hash"),
                           "stage": review["stage"], "policy": policy, "upstream": upstream,
                           "association_material_restrictions": restrictions}) if review.get("documentId") else None
    return manifest, projected, omitted, index_key, document_key, policy, restrictions, upstream


def cache_path(workspace, case_id, kind, key, *, create=False):
    case = directory(workspace.root / "cases" / case_id)
    root = directory(case / "prepared", create=create)
    return directory(root / kind, create=create) / key


def cached(workspace, case_id, kind, key):
    try:
        path = directory(cache_path(workspace, case_id, kind, key))
        meta = read_json(path / "ready.json")
        if meta.get("key") != key or meta.get("kind") != kind:
            return None
        if kind == "indexes":
            required = ("index.sqlite", "build.json")
        else:
            required = ("associated/connections.json", "associated/coverage-inventory.json")
            if meta.get("decompositionVersion") is not None:
                from document_review.decomposition import PLAN_FILE
                required += (f"associated/{PLAN_FILE}",)
            if meta.get("reviewedDecomposition"):
                from document_review.decomposition_reuse import REVIEWED_FILE
                required += (f"associated/{REVIEWED_FILE}",)
            if not meta.get("summary", {}).get("blockedReason"):
                required += ("associated/case.catalog.json", "associated/case.snapshot.json", "associated/review-plan.json")
            if meta.get("summary", {}).get("upstream") is not None:
                required += ("associated/upstream-candidates.json", "review-profile.json")
            elif meta.get("policy") == "online":
                required += ("review-profile.json",)
        if any(not (path / name).is_file() or (path / name).is_symlink() for name in required):
            return None
        if kind == "indexes":
            built = read_json(path / "build.json")
            with closing(sqlite3.connect((path / "index.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute("SELECT case_id,snapshot_id,index_generation FROM index_scope WHERE singleton=1").fetchone()
            scope = built["scope"]
            if row != (case_id, scope["snapshot_id"], meta.get("generation")) or scope["index_generation"] != meta.get("generation"):
                return None
        return path, meta
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return None


def ordinary_key(index_key, review, policy, upstream):
    from document_review.upstream import scope_mode

    if policy["mode"] == "external" or not upstream:
        return None
    online = (policy["mode"] == "online" and bool(upstream.get("confirmed")) and not upstream.get("modelDisabled", False)
              and upstream.get("confirmed", {}).get("modelTransfer", True) is True)
    return digest({"index": index_key, "document": review["documentId"], "hash": review["hash"],
                   "recipe": recipe("document"), "scope": scope_mode(upstream),
                   "marker": policy if online else {"mode": "local"}})


def reusable_association(workspace, case_id, key, generation):
    if key is None:
        return None
    try:
        root = directory(workspace.root / "cases" / case_id / "prepared" / "documents")
    except (OSError, ValueError):
        return None
    for path in sorted(root.iterdir(), key=lambda row: row.name):
        if not is_digest(path.name):
            continue
        previous = cached(workspace, case_id, "documents", path.name)
        if not previous or previous[1].get("ordinaryKey") != key or previous[1].get("generation") != generation:
            continue
        try:
            associated = directory(previous[0] / "associated")
            return {"connections": read_json(associated / "connections.json"),
                    "selection": read_json(associated / "ordinary-selection.json")}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def claim_reuse_key(case_id, review, policy, upstream, generation):
    if policy["mode"] == "external" or not upstream:
        return None
    online = policy["mode"] == "online" and not upstream.get("modelDisabled") and upstream.get("confirmed", {}).get("modelTransfer", True) is True
    marker = {"mode": "local"}
    if online:
        from .gateway import authorization_identity, gateway_token
        marker = {"mode": "online", "model": policy["model"], "gateway": policy["gateway"],
                  "authorization": authorization_identity(gateway_token())}
    return digest({"case": case_id, "document": review["documentId"], "index_generation": generation,
                   "recipe": recipe("document"), "marker": marker})


def reusable_reviewed(workspace, case_id, reuse_key, *, proof_file=None, approvals=None):
    """只取同一复用边界内已发布的 D5 成果及其成功批次检查点。"""
    from document_review.decomposition_reuse import REVIEWED_FILE

    if reuse_key is None:
        return None, []
    try:
        root = directory(workspace.root / "cases" / case_id / "prepared" / "documents")
    except (OSError, ValueError):
        return None, []
    candidates = []
    for path in root.iterdir():
        if not is_digest(path.name):
            continue
        previous = cached(workspace, case_id, "documents", path.name)
        if previous and previous[1].get("claimReuseKey") == reuse_key and previous[1].get("reviewedDecomposition"):
            candidates.append(((previous[0] / "ready.json").stat().st_mtime_ns, previous))
    candidates.sort(key=lambda row: row[0], reverse=True)
    checkpoint_paths = []
    reviewed = None
    best_path, best_count = None, 0
    for _, (path, meta) in candidates:
        if reviewed is None:
            reviewed = path / "associated" / REVIEWED_FILE
        if proof_file and approvals:
            try:
                bindings = read_json(path / "review-profile.json").get("claim_completion", {})
                count = sum(bool(binding) and binding == (approvals.get(cid) or {}).get("binding")
                            for cid, binding in bindings.items())
            except (OSError, ValueError, TypeError, AttributeError):
                count = 0
            if count > best_count:
                best_count, best_path = count, path / "associated" / REVIEWED_FILE
        batch_key = digest({"document": meta["key"], "index_generation": meta["generation"]})
        try:
            batch_directory = directory(cache_path(workspace, case_id, "claim-batches", batch_key))
        except (OSError, ValueError):
            continue
        checkpoint_paths.append({"path": str(batch_directory.resolve()), "generation": meta.get("retryGeneration", 0)})
    if best_path:
        shutil.copy2(best_path, proof_file)
    return reviewed, checkpoint_paths


def reusable_sources(workspace, case_id, manifest, projected, filters):
    from .review import VISUAL_FORMATS
    from retrieval.doclingrag.index import STRUCTURED_INDEX_VERSION, open_index

    needed = {row["path"]: tuple(row[field] for field in ("document_id", "document_version", "sha256"))
              for row in manifest["documents"] if row["path"] not in projected}
    if not needed:
        return {}
    raw_recipe = recipe("raw", needs_ocr_recipe(manifest))
    try:
        root = directory(workspace.root / "cases" / case_id / "prepared" / "indexes")
    except (OSError, ValueError):
        return {}
    reused = {}
    for candidate in sorted(root.iterdir(), key=lambda path: path.name):
        if not is_digest(candidate.name):
            continue
        previous = cached(workspace, case_id, "indexes", candidate.name)
        if not previous:
            continue
        meta = previous[1]
        # Word 段落合并升级前的视觉原件仍可按原始解析配方复用，Word 必须重新解析。
        visual_only = meta.get("rawRecipe") not in (None, raw_recipe)
        if visual_only and meta["rawRecipe"] != recipe("visual_raw", needs_ocr_recipe(manifest)):
            continue
        # 旧版已发布索引没有排除页记录，结构化原始行仍可按材料版本复用。
        prior_filters = meta.get("excludedPages", {})
        path = previous[0] / "index.sqlite"
        try:
            with open_index(path) as db:
                if db.execute("PRAGMA user_version").fetchone()[0] != STRUCTURED_INDEX_VERSION:
                    continue
                for row in db.execute("SELECT path,document_id,document_version,sha256 FROM index_documents"):
                    name = row["path"]
                    if visual_only and Path(name).suffix.lower() not in VISUAL_FORMATS:
                        continue
                    if (name in needed and needed[name] == tuple(row)[1:]
                            and set(prior_filters.get(name, ())) <= set(filters.get(name, ()))):
                        reused[name] = str(path)
                        del needed[name]
        except (OSError, ValueError, sqlite3.Error):
            continue
        if not needed:
            break
    return reused


def check_current(workspace, request, cancelled):
    current = workspace.latest(request["caseId"])
    if cancelled.is_set():
        raise RequestError("准备已取消。")
    if not current or current["revision"] != request["revision"]:
        raise RequestError("案卷已更新，请用当前版本重新准备。")


def publish_cache(workspace, request, cancelled, kind, key, source, names, info, *, replace=False):
    with workspace.lock():
        check_current(workspace, request, cancelled)
        existing = cached(workspace, request["caseId"], kind, key)
        if not replace and existing and (kind == "indexes" or existing[1].get("generation") == info.get("generation")):
            return existing
        target = cache_path(workspace, request["caseId"], kind, key, create=True)
        # 先在案卷同一磁盘完成临时目录，再原子发布。
        with TemporaryDirectory(prefix=".prepare-", dir=target.parent) as temporary:
            staged = Path(temporary) / "ready"
            staged.mkdir()
            for name in names:
                path = source / name
                if path.is_dir():
                    shutil.copytree(path, staged / name)
                elif path.is_file():
                    shutil.copy2(path, staged / name)
            meta = {"kind": kind, "key": key, **info}
            write_json(staged / "ready.json", meta)
            previous = None
            if target.exists():
                # 无有效标记的派生产物不可使用，保留供排查。
                from uuid import uuid4
                previous = target.with_name(f".superseded-{uuid4().hex}" if replace else f".invalid-{uuid4().hex}")
                target.rename(previous)
            try:
                staged.rename(target)
            except OSError:
                if previous is not None:
                    previous.rename(target)
                raise
        return target, meta


def bind_index(source, work, manifest, corpus):
    work.mkdir(exist_ok=True)
    shutil.copy2(source / "index.sqlite", work / "index.sqlite")
    built = read_json(source / "build.json")
    scope = built["scope"]
    with closing(sqlite3.connect(work / "index.sqlite")) as db, db:
        row = db.execute("SELECT case_id,snapshot_id,index_generation FROM index_scope WHERE singleton=1").fetchone()
        if row != (scope["case_id"], scope["snapshot_id"], scope["index_generation"]) or scope["case_id"] != manifest["case_id"]:
            raise RequestError("准备索引的来源版本无效，请重新准备。")
        rows = db.execute("SELECT path,document_id,document_version,sha256 FROM index_documents ORDER BY path").fetchall()
        expected = sorted(tuple(item[field] for field in ("path", "document_id", "document_version", "sha256"))
                          for item in manifest["documents"])
        if rows != expected:
            raise RequestError("准备索引与当前材料不符，请重新准备。")
        db.execute("UPDATE index_scope SET snapshot_id=? WHERE singleton=1", (manifest["snapshot_id"],))
    scope["snapshot_id"] = manifest["snapshot_id"]
    write_json(work / "build.json", {**built, "corpus": str(corpus)})
    return scope


def bind_document(source, work, scope, review):
    associated = work / "associated"
    shutil.copytree(source / "associated", associated)
    connections = read_json(associated / "connections.json")
    previous_scope = connections["scope"]
    if (previous_scope["case_id"] != scope["case_id"] or previous_scope["index_generation"] != scope["index_generation"]
            or connections["sha256"] != review["hash"]):
        raise RequestError("文书准备产物与当前索引或文书不符，请重新准备。")
    previous = connections["snapshot"]
    identity = {**previous, "snapshot_id": scope["snapshot_id"]}
    for name in ("connections.json", "case.snapshot.json", "review-plan.json", "coverage-inventory.json"):
        path = associated / name
        if not path.exists():
            continue  # 无法提取正文的文书仍有覆盖清单。
        data = read_json(path)
        if data.get("snapshot") != previous:
            raise RequestError("文书准备快照不一致，请重新准备。")
        data["snapshot"] = identity
        if name == "connections.json":
            data["scope"] = scope
        write_json(path, data)
    from document_review.decomposition import PLAN_FILE, rebind_decomposition
    plan_path = associated / PLAN_FILE
    if plan_path.is_file():
        try:
            plan = read_json(plan_path)
            ready = read_json(source / "ready.json") if (source / "ready.json").is_file() else {}
            association_version = ready.get("decompositionAssociationVersion")
            if association_version is not None and plan.get("association", {}).get("schema_version") != association_version:
                raise ValueError("主张关联缓存版本无效。")
            if (plan["input_identity"]["document_version"] != review["hash"]
                    or review.get("documentId") is not None
                    and plan["input_identity"]["document_id"] != review["documentId"]):
                raise ValueError("文书拆解稿件身份与当前请求不一致。")
            plan = rebind_decomposition(plan, previous, identity, scope)
            if "association" in plan and (associated / "case.snapshot.json").is_file():
                from document_review.decomposition_association import verify_association_sources
                from document_review.claim_handoff import validate_draft_binding

                verify_association_sources(plan, scope, work / "index.sqlite", read_json(associated / "case.snapshot.json"))
                if (associated / "review-plan.json").is_file():
                    validate_draft_binding(plan, read_json(associated / "review-plan.json"))
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
            raise RequestError("文书拆解准备产物无效，请重新准备。") from error
        write_json(plan_path, plan)


def material_inventory(snapshot, index, manifest, restrictions, cancelled):
    """仅材料案卷的准备成果。原文线索只供定位，待律师确认后才能进入核验。"""
    from retrieval.doclingrag.index import open_index
    from retrieval.doclingrag.provenance import index_scope
    from harness.evidence_harness.core.payment_records import payment_records

    sources = {row["document_id"]: row for row in manifest["documents"]}
    excluded = {row["materialId"] for row in restrictions if row["excluded"]}
    items = []
    with open_index(index[0] / "index.sqlite") as db:
        db.execute("BEGIN")
        scope = index_scope(db)
        if (not scope or scope["case_id"] != manifest["case_id"]
                or scope["index_generation"] != index[1]["generation"]):
            raise RequestError("材料索引与案卷不符，请重新准备。")
        documents = {row["document_id"]: dict(row) for row in db.execute("SELECT * FROM index_documents")}
        if documents != sources:
            raise RequestError("材料索引原件或版本已变化，请重新准备。")
        counts = {row["source"]: (row["total"], row["first_id"]) for row in db.execute(
            "SELECT source, count(*) AS total, min(id) AS first_id FROM evidence GROUP BY source")}
        if not counts.keys() <= {row["path"] for row in sources.values()}:
            raise RequestError("材料索引包含未授权来源。")
        # 保留原始片段和定位。每份材料最多展示三条，完整计数单列。
        facts = {}
        for row in db.execute("SELECT id,source,position,body FROM evidence ORDER BY id"):
            if cancelled.is_set():
                raise RequestError("准备已取消。")
            if not row["position"] or "编号" not in row["body"]:
                continue
            for record in payment_records(row["body"], path=row["source"]):
                entry = facts.setdefault(row["source"], {"count": 0, "examples": []})
                entry["count"] += 1
                if len(entry["examples"]) < 3:
                    start, end = record.span
                    entry["examples"].append({"position": row["position"], "text": row["body"][start:end],
                                              "fragmentId": row["id"], "span": [start, end]})
        for material in snapshot["materials"]:
            if cancelled.is_set():
                raise RequestError("准备已取消。")
            material_id = material.get("id")
            source = sources.get(material_id)
            count, first = counts.get(source["path"], (0, None)) if source else (0, None)
            quality = "excluded" if material_id in excluded else "missing"
            if count:
                incomplete = (material.get("requiresManualInput") or material.get("unparsedRegions")
                              or material.get("status") == "error")
                quality = "partial" if incomplete else "indexed"
            item = {"materialId": material_id, "quality": quality, "fragments": count,
                    "sha256": (material.get("file") or {}).get("hash")}
            if source and source["path"] in facts:
                item["paymentFacts"] = facts[source["path"]]
            if first is not None:
                clue = db.execute("SELECT position, substr(body,1,160) FROM evidence WHERE id=?", (first,)).fetchone()
                if clue and clue[0] and clue[1].strip():
                    item["lead"] = {"position": clue[0], "text": clue[1], "fragmentId": first}
            items.append(item)
    return items


def status(workspace, request, cancelled):
    manifest, projected, omitted, index_key, document_key, policy, restrictions, upstream = inputs(workspace, request, cancelled)
    with workspace.lock():
        check_current(workspace, request, cancelled)
        index = cached(workspace, request["caseId"], "indexes", index_key)
        document = cached(workspace, request["caseId"], "documents", document_key) if document_key else None
        if request["review"].get("viewSaved") and document_key:
            from .claim_operations import saved_plan
            saved = saved_plan(workspace, request, upstream, restrictions)
            if saved:
                return {"ready": True, "viewSaved": True, "revision": request["revision"],
                        "documentId": request["review"]["documentId"], "document": saved[2],
                        "materialScope": restrictions, "omittedMaterials": omitted}
        snapshot = workspace.latest(request["caseId"])["snapshot"] if index and not document_key else None
    inventory = None
    if snapshot is not None and not snapshot["documents"]:
        inventory = material_inventory(snapshot, index, manifest, restrictions, cancelled)
        with workspace.lock():
            check_current(workspace, request, cancelled)
    if document and (not index or document[1].get("generation") != index[1].get("generation")):
        document = None
    if request["review"].get("retryIncomplete") and not document:
        raise RequestError("原核验准备产物已变化，已停止本次定向重试。")
    return {"ready": bool(index and (not document_key or document)), "indexReady": bool(index),
            "revision": request["revision"], "documentId": request["review"].get("documentId"),
            "indexGeneration": index[1]["generation"] if index else None,
            "online": policy["mode"] != "local", "index": index[1].get("summary") if index else None,
            "document": document[1].get("summary") if document else None, "omittedMaterials": omitted,
            "materialScope": restrictions, "materialInventory": inventory}


def policy_options(folder, policy, *, cached_document=None, upstream=None):
    from .review import online_review_policy

    if policy["mode"] == "external":
        return ["--config", Path(policy["policy"])]
    allow_model = policy["mode"] == "online" and not (upstream or {}).get("modelDisabled", False)
    allow_model = allow_model and (upstream or {}).get("confirmed", {}).get("modelTransfer", True) is True
    if cached_document and (cached_document / "review-profile.json").is_file():
        profile = read_json(cached_document / "review-profile.json")
        identity = read_json(folder / "review" / "associated" / "connections.json")["snapshot"]
        for section in ("direction_review", "case_events", "case_calculations", "first_instance", "appeal_comparison", "arbitration"):
            if section in profile:
                profile[section]["snapshot"] = identity
        return ["--config", online_review_policy(folder, profile=profile, allow_model=allow_model)]
    if policy["mode"] == "online":
        return ["--config", online_review_policy(folder, profile={}, allow_model=allow_model)]
    return []


def document_summary(work, connections, inventory):
    blocks = {block["id"]: block for block in connections["blocks"]}
    units = inventory["units"]
    snapshot = work / "associated" / "case.snapshot.json"
    text = read_json(snapshot).get("text", "") if snapshot.is_file() else ""
    details = []
    for unit in units[:500]:
        ids = unit.get("fragment_ids", [])
        anchor = unit.get("snapshot_anchor", {})
        excerpt = text[anchor.get("start", 0):anchor.get("end", 0)][:160]
        details.append({"id": unit["unit_id"], "status": unit["status"], "reason": unit.get("reason"),
                        "text": excerpt, "fragments": len(ids),
                        "candidates": sum(len(blocks[key]["citations"]["evidence"]) for key in ids if key in blocks)})
    upstream_path = work / "associated" / "upstream-candidates.json"
    upstream = read_json(upstream_path) if upstream_path.is_file() else None
    return {"blocks": len(blocks), "units": len(units),
            "candidates": sum(len(block["citations"]["evidence"]) for block in blocks.values()),
            "selection": connections.get("paragraph_selection"), "blockedReason": inventory.get("blocked_reason"),
            "skipped": sum(unit.get("status") == "SKIPPED_CONFIRMED" for unit in units),
            "unselected": sum(unit.get("status") == "NEEDS_REVIEW" for unit in units),
            "details": details, "upstream": upstream}


def retry_checkpoint(workspace, request, document, index, policy, upstream):
    from document_review.decomposition import PLAN_FILE
    from document_review.decomposition_normalization import overlaps

    if (policy["mode"] != "online" or not document or not index
            or document[1].get("generation") != index[1]["generation"]
            or upstream.get("modelDisabled") or upstream.get("confirmed", {}).get("modelTransfer", True) is not True):
        raise RequestError("当前文书没有可在线重试的准备产物。")
    snapshot = workspace.latest(request["caseId"])["snapshot"]
    doc_id = request["review"]["documentId"]
    doc = next(row for row in snapshot["documents"] if row["id"] == doc_id)
    if snapshot.get("harnessReceipts", {}).get(doc_id) and not (doc.get("phase") == "awaiting" and doc.get("evidenceScopeStale") is True):
        raise RequestError("请先将已有核验回执标记为待重核，再重试未闭合批次。")
    plan = read_json(document[0] / "associated" / PLAN_FILE)
    review = plan["review"]
    if (plan["input_identity"]["model_transfer_allowed"] is not True or review["state"] not in ("PARTIAL", "UNAVAILABLE")
            or not review.get("unresolved_ranges")):
        raise RequestError("当前拆解没有可重试的未闭合原文范围。")
    calls = list(plan.get("extraction", {}).get("model_batches", []))
    calls.extend((review.get("independent_pass") or {}).get("calls", []))
    for repair in review.get("repair_history", []):
        calls.extend(repair.get("calls", []))
    ids = {input_id for call in calls for input_id, source in zip(call["input_ids"], call["ranges"])
           if any(overlaps(source, gap) for gap in review["unresolved_ranges"])}
    if not ids:
        raise RequestError("未闭合范围没有可重试的模型批次，请人工复核。")
    return {"generation": document[1].get("retryGeneration", 0) + 1, "refresh_ids": sorted(ids)}


@contextmanager
def online_slot(slots, cancelled):
    """等待时不持工作区锁。取消或异常均释放已经取得的名额。"""
    if slots is not None:
        while not slots.acquire(timeout=0.05):
            if cancelled.is_set():
                raise RequestError("准备已取消。")
    try:
        if cancelled.is_set():
            raise RequestError("准备已取消。")
        yield
    finally:
        if slots is not None:
            slots.release()


def check_claim_requests(batch_dir, audit):
    """在同案作业锁内恢复当前及旧版本的主张批次，兼容已有的待确认标记。"""
    from .association_errors import UNCONFIRMED_REQUEST
    from .task_cost import claim_request_retryable

    batch_dir = extended_path(batch_dir)
    for marker in batch_dir.parent.glob("*/*.pending"):
        if audit and is_digest(marker.parent.name) and is_digest(marker.stem):
            try:
                directory(marker.parent)
                data = json.loads(read_file(marker, 1024))
            except (OSError, ValueError, RecursionError):
                raise RequestError(UNCONFIRMED_REQUEST) from None
            if (isinstance(data, dict) and data.get("key") == marker.stem
                    and claim_request_retryable(audit, data.get("request_id"))):
                marker.unlink()
                continue
        # 当前目录由批次缓存先校验可复用回执，再决定是否阻止发送。
        if marker.parent != batch_dir:
            raise RequestError(UNCONFIRMED_REQUEST)


def prepare(workspace, request, job, *, model_host=None, online_slots=None):
    from .review import VISUAL_FORMATS, page_filters, stage_review
    from document_review.task_flow import compatibility, current as current_flow

    case_id, review = request["caseId"], request["review"]
    cancelled = job["cancelled"]
    progress = job["progress"]
    retry = review.get("retryDecomposition") is True
    progress.update({"kind": "phase", "stage": "staging", "done": 0, "total": 0})
    if review.get("documentId"):
        from document_review.risk_preview import risk_leads

        with workspace.lock():
            check_current(workspace, request, cancelled)
            current = workspace.latest(case_id)["snapshot"]
            document = next((row for row in current["documents"] if row["id"] == review["documentId"]), None)
            working = (document or {}).get("workingFile") or (document or {}).get("file") or {}
            context = (document or {}).get("reviewContext") or {}
            purpose = (context.get("caseDetails") or {}).get("documentPurpose")
            preview_source = (workspace.blob(working["hash"]) if working.get("hash") == review["hash"]
                              and purpose not in {"historical", "opponent"} else None)
        if preview_source is not None:
            try:
                items = risk_leads(preview_source, working["name"])
            except (ValueError, OSError):
                items = []
            if items and not cancelled.is_set():
                progress.update({"kind": "risk_preview", "documentId": review["documentId"],
                                 "documentVersion": review["hash"], "items": items})
    manifest, projected, omitted, index_key, document_key, policy, restrictions, upstream = inputs(workspace, request, cancelled)
    association_key = ordinary_key(index_key, review, policy, upstream)
    with TemporaryDirectory(prefix="prepare-", dir=workspace.staging) as temporary:
        folder = Path(temporary)
        work = folder / "review"
        with workspace.lock():
            check_current(workspace, request, cancelled)
            index = cached(workspace, case_id, "indexes", index_key)
            document = cached(workspace, case_id, "documents", document_key) if document_key else None
            checkpoint = retry_checkpoint(workspace, request, document, index, policy, upstream) if retry else {}
        path = folder / "progress.jsonl"
        path.touch()
        with path.open("rb") as stream, ExitStack() as workers:
            collect = lambda: progress.collect(stream)
            preloaded = None
            options = None
            if index is None:
                stage_review(workspace, folder, case_id, request["revision"], review, cancelled,
                             validated_inputs=(manifest, projected, omitted, restrictions))
                filters = page_filters(manifest, restrictions)
                with workspace.lock():
                    check_current(workspace, request, cancelled)
                    reused = reusable_sources(workspace, case_id, manifest, projected, filters)
                    if ocr_refunds(workspace, case_id, manifest, review):
                        # 视觉材料交给分段缓存判断，已成功的区域仍可复用。
                        reused = {name: path for name, path in reused.items()
                                  if Path(name).suffix.lower() not in VISUAL_FORMATS}
                if reused:
                    write_json(folder / "reused-sources.json", reused)
                job["step"] = 1
                visual_options = ["--allow-visual-ocr"] if review.get("allowOnline") is True else []
                if document_key and model_host is not None and len(manifest["documents"]) > 1:
                    # 预读只依赖已暂存的工作稿。收到宿主放行信号后才访问已发布索引和审核策略。
                    options = policy_options(folder, policy, upstream=upstream)
                    ready, stopped = Event(), Event()
                    pool = workers.enter_context(ThreadPoolExecutor(max_workers=1))
                    workers.callback(stopped.set)
                    preloaded = pool.submit(python_module, sys.executable, ROOT, "document_review.desktop",
                                            "associate", folder, "--stage", review["stage"], "--progress",
                                            "--preload-draft", *options, timeout=1500, cancelled=cancelled,
                                            on_progress=collect, renew_on_progress=True, model_host=model_host,
                                            ready=ready, stopped=stopped, audit=job.get("audit"))
                visual = bool(visual_options) and any(Path(row["path"]).suffix.lower() in VISUAL_FORMATS
                                                     for row in manifest["documents"])
                with online_slot(online_slots if visual else None, cancelled):
                    if visual:
                        with workspace.lock():
                            check_current(workspace, request, cancelled)
                    python_module(sys.executable, ROOT, "document_review.desktop", "index", folder,
                                  "--progress", *visual_options, timeout=1500, cancelled=cancelled, on_progress=collect,
                                  model_host=model_host, audit=job.get("audit"))
                built = read_json(work / "build.json")
                index = publish_cache(workspace, request, cancelled, "indexes", index_key, work,
                                      ("index.sqlite", "build.json"), {"generation": built["scope"]["index_generation"],
                                      "rawRecipe": recipe("raw", needs_ocr_recipe(manifest)), "excludedPages": filters,
                                      "summary": {key: built[key] for key in ("files", "fragments")}})
            else:
                progress.update({"kind": "phase", "stage": "index_reused", "done": 1, "total": 1})
            if document_key and (retry or not document or document[1].get("generation") != index[1]["generation"]):
                if not work.exists():
                    with workspace.lock():
                        check_current(workspace, request, cancelled)
                        (folder / "document.docx").write_bytes(workspace.blob(review["hash"]))
                        scope = bind_index(index[0], work, manifest, folder / "materials")
                elif read_json(work / "build.json")["scope"]["index_generation"] != index[1]["generation"]:
                    scope = bind_index(index[0], work, manifest, folder / "materials")
                else:
                    scope = read_json(work / "build.json")["scope"]
                if policy["mode"] != "external":
                    write_json(folder / "upstream.json", {**upstream, "online": policy["mode"] == "online"})
                write_json(folder / "procedure-sources.json", (upstream or {}).get("procedureSources", []))
                defer_decomposition = policy["mode"] != "external" and not upstream.get("confirmed")
                reuse_key = claim_reuse_key(case_id, review, policy, upstream, index[1]["generation"])
                if compatibility():
                    association_key = reuse_key = None
                write_json(folder / "decomposition-input.json", {**upstream["decompositionContext"],
                           "policy_mode": policy["mode"], "policy_digest": policy.get("digest"),
                           "defer_decomposition": defer_decomposition, "persist_reviewed": reuse_key is not None,
                           "retry_decomposition": retry,
                           "material_restrictions": restrictions,
                           "procedure_sources": [{key: row[key] for key in ("evidence_id", "document_id", "document_version", "kind")}
                                                 for row in upstream.get("procedureSources", [])]})
                with workspace.lock():
                    check_current(workspace, request, cancelled)
                    prior = reusable_association(workspace, case_id, association_key, index[1]["generation"])
                    context = upstream["decompositionContext"]
                    proofs = context.get("harness_discoveries") and not context.get("claim_edits")
                    reviewed, prior_paths = reusable_reviewed(
                        workspace, case_id, reuse_key, proof_file=folder / "approved-proofs.json" if proofs else None,
                        approvals=upstream.get("confirmed", {}).get("claimApproval")) if not defer_decomposition else (None, [])
                    if reviewed is not None:
                        shutil.copy2(reviewed, folder / "reusable-decomposition.json")
                    batch_key = digest({"document": document_key, "index_generation": index[1]["generation"]})
                    try:
                        rerank_dir = directory(cache_path(workspace, case_id, "rerank-batches", batch_key, create=True), create=True)
                    except (OSError, ValueError):
                        pass
                    else:
                        write_json(folder / "rerank-cache.json", {"path": str(rerank_dir.resolve())})
                    if policy["mode"] != "local":
                        batch_dir = directory(cache_path(workspace, case_id, "claim-batches", batch_key, create=True), create=True)
                        # 回滚也须保护已发出但结果未知的请求。
                        check_claim_requests(batch_dir, job.get("audit"))
                        write_json(folder / "claim-batch-cache.json", {"path": str(batch_dir.resolve()), "prior_paths": prior_paths,
                                                                        "retry": retry, **checkpoint})
                if prior is not None:
                    write_json(folder / "reusable-association.json", prior)
                if options is None:
                    options = policy_options(folder, policy, upstream=upstream)
                job["step"] = 2
                refreshed = False
                materials = (upstream or {}).get("confirmed", {}).get("materials") or {}
                payment_only = isinstance(materials, dict) and materials and all(
                    isinstance(row, dict) and row.get("kind") in {"银行回单", "银行流水", "货款分配流水"}
                    for row in materials.values())
                if not compatibility() and not retry and policy["mode"] == "online" and (payment_only or (prior is not None and reviewed is not None)):
                    # 首次准备也可在宿主完成已逐项证明的单笔支付。其他情况回到可取消的工作进程。
                    from document_review.association import PreparationCacheMiss
                    from document_review.desktop import prepare_document

                    try:
                        prepare_document(folder, review["stage"], options[1], cache_only=True)
                    except PreparationCacheMiss:
                        pass
                    else:
                        refreshed = True
                if not refreshed:
                    online = policy["mode"] != "local"
                    with online_slot(online_slots if online else None, cancelled):
                        if online:
                            with workspace.lock():
                                check_current(workspace, request, cancelled)
                        if preloaded is not None:
                            ready.set()
                            preloaded.result()
                        else:
                            python_module(sys.executable, ROOT, "document_review.desktop", "associate", folder,
                                          "--stage", review["stage"], "--progress", *options, timeout=1500,
                                          cancelled=cancelled, on_progress=collect, renew_on_progress=True,
                                          model_host=model_host, audit=job.get("audit"))
                connections = read_json(work / "associated" / "connections.json")
                if connections["scope"] != scope or connections["sha256"] != review["hash"]:
                    raise RequestError("文书准备结果与当前版本不符。")
                if (folder / "review-profile.json").is_file():
                    shutil.copy2(folder / "review-profile.json", work / "review-profile.json")
                inventory = read_json(work / "associated" / "coverage-inventory.json")
                summary = document_summary(work, connections, inventory)
                from document_review.decomposition import PLAN_FILE, rebind_decomposition
                from document_review.decomposition_reuse import REVIEWED_FILE
                plan_path = work / "associated" / PLAN_FILE
                decomposition_meta = {}
                if plan_path.is_file():
                    plan = read_json(plan_path)
                    try:
                        rebind_decomposition(plan, connections["snapshot"], connections["snapshot"], scope)
                    except (ValueError, KeyError, TypeError) as error:
                        raise RequestError("文书拆解准备产物无效，请重新准备。") from error
                    if plan["input_identity"]["document_version"] != review["hash"]:
                        raise RequestError("文书拆解准备产物与当前工作稿不符，请重新准备。")
                    if policy["mode"] == "online" and preparation_network_interrupted(plan):
                        raise RequestError(PREPARATION_NETWORK_WAIT)
                    decomposition_meta = {"decompositionVersion": plan["schema_version"]}
                    if (work / "associated" / REVIEWED_FILE).is_file():
                        decomposition_meta.update(reviewedDecomposition=True, claimReuseKey=reuse_key)
                    if retry:
                        decomposition_meta["retryGeneration"] = checkpoint["generation"]
                    if "association" in plan:
                        decomposition_meta["decompositionAssociationVersion"] = plan["association"]["schema_version"]
                if job.get("audit"):
                    decomposition_meta["preparationRun"] = job["run_id"]
                publish_cache(workspace, request, cancelled, "documents", document_key, work,
                              ("associated", "review-profile.json"), {"generation": index[1]["generation"], "summary": summary,
                              "policy": policy["mode"], "ordinaryKey": association_key,
                              "awaitingSettings": defer_decomposition, **decomposition_meta}, replace=retry)
    progress.update({"kind": "phase", "stage": "prepared", "done": 1, "total": 1})
    result = status(workspace, request, cancelled)
    if not result["ready"]:
        raise RequestError("准备结果未能发布，请重试。")
    flow = current_flow()
    if flow is not None:
        audit = job.get("audit")
        flow.checkpoint("prepare.publish", [index_key, document_key, result["indexGeneration"]], "completed",
                        previous=(audit.published("F2.coverage") or audit.published("D6")) if audit else None)
    return result


PREPARATION_NETWORK_WAIT = "云端主张处理暂未完成。已保存完成的批次，服务恢复后可继续办理。"


def preparation_network_interrupted(plan):
    review = plan.get("review", {})
    batches = [plan.get("extraction", {}).get("model_batches", []), review.get("independent_pass", {}).get("calls", [])]
    batches.extend(row.get("calls", []) for row in review.get("repair_history", []))
    for calls in batches:
        if any(row.get("reason") == "MODEL_REQUEST_UNCONFIRMED" for row in calls):
            from .association_errors import UNCONFIRMED_REQUEST
            raise RequestError(UNCONFIRMED_REQUEST)
        reasons = {row.get("reason") for row in calls if not row.get("reused_unresolved")}
        if "MODEL_CIRCUIT_OPEN" in reasons and reasons & {"MODEL_CONNECTION_ERROR", "MODEL_TIMEOUT"}:
            return True
    return False


def restore(workspace, request, folder, cancelled, *, audit=None):
    manifest, projected, omitted, index_key, document_key, policy, restrictions, upstream = inputs(workspace, request, cancelled)
    details = (upstream or {}).get("confirmed", {}).get("caseDetails", {})
    if (upstream or {}).get("referenceOnly") or isinstance(details, dict) and details.get("documentPurpose") in ("historical", "opponent"):
        raise RequestError("该文书已确认仅作专项对照，请先调整核验用途。")
    with workspace.lock():
        check_current(workspace, request, cancelled)
        snapshot = workspace.latest(request["caseId"])["snapshot"]
        working = next(row for row in snapshot["documents"] if row["id"] == request["review"]["documentId"])
        if (working.get("reviewContext") or {}).get("claimConfirmationPending") is True:
            raise RequestError("当前文书尚待主张确认，请完成确认后再启动智能核验。")
        index = cached(workspace, request["caseId"], "indexes", index_key)
        doc = cached(workspace, request["caseId"], "documents", document_key)
        if not index or not doc or doc[1].get("generation") != index[1].get("generation"):
            raise RequestError("当前材料或文书尚未完成准备，请在入卷准备页完成后再开始核验。")
        if doc[1].get("awaitingSettings") is True:
            raise RequestError("当前文书尚待核验设置及主张确认。")
        work = folder / "review"
        scope = bind_index(index[0], work, manifest, folder / "materials")
        bind_document(doc[0], work, scope, request["review"])
        from document_review.task_flow import current
        flow = current()
        if flow is not None:
            prior = doc[1].get("preparationRun")
            flow.restored("D6", [document_key, scope, prior, file_hash(work / "associated" / "connections.json")],
                          previous=audit.published("prepare.publish", prior) if audit and prior else None)
        options = policy_options(folder, policy, cached_document=doc[0], upstream=upstream)
        if projected:
            write_json(folder / "projected-materials.json", projected)
    return manifest, omitted, options
