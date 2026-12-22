"""案卷内持久化索引及文书关联，核验时只读取已经发布的准备版本。"""

import json
import os
import shutil
import sqlite3
import sys
import tomllib
from contextlib import closing
from functools import lru_cache
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .files import MAX_MESSAGE, RequestError, directory, encode, is_digest, read_file
from .runtime import ROOT, python_module


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


@lru_cache(maxsize=3)
def recipe(kind):
    # 随包代码和模型在进程生命周期内固定；软件升级后重新计算版本。
    folders = ((ROOT / "retrieval" / "doclingrag", ROOT / "parsing" / "adapter")
               if kind in {"index", "raw"} else (ROOT / "document_review",))
    files = [path for folder in folders for path in folder.rglob("*")
             if path.suffix in {".py", ".pyc"} and path.is_file()
             and not {"tests", "__pycache__"}.intersection(path.parts)]
    if kind in {"index", "raw"}:
        files.extend((ROOT / "parsing" / "adapter").glob("*VERSION.json"))
    if kind == "index":
        entries = [ROOT / "document_review" / "desktop.py", ROOT / "document_review" / "association.py",
                   ROOT / "document_review" / "docx.py", ROOT / "desktop_backend" / "material_scope.py",
                   ROOT / "desktop_backend" / "review.py", Path(__file__)]
        files.extend(path if path.is_file() else path.with_suffix(".pyc") for path in entries)
    if kind != "raw":
        model = "e5" if kind == "index" else "rerank"
        model_root = Path(os.environ.get("LAWVERIFY_MODEL_ROOT", ROOT))
        model_directory = model_root / "retrieval" / "models" / model
        model_files = [(str(path.relative_to(model_root)), file_hash(path))
                       for path in sorted(model_directory.rglob("*"))
                       if path.is_file() and path.name in {"model.onnx", "tokenizer.json"}]
    else:
        model_files = []
    return digest(sorted([(str(path.relative_to(ROOT)), file_hash(path)) for path in files] + model_files))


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


def inputs(workspace, request, cancelled):
    from .review import page_filters, review_inputs
    from document_review.upstream import CASE_FIELDS, context_input

    case_id, revision, review = request["caseId"], request["revision"], request["review"]
    manifest, projected, omitted, restrictions = review_inputs(workspace, case_id, revision, review, cancelled)
    filters = page_filters(manifest, restrictions)
    index_key = digest({"recipe": recipe("index"), "materials": manifest["documents"], "projections": projected, "excludedPages": filters})
    policy = policy_identity(case_id, revision, review)
    upstream = None
    if review.get("documentId"):
        from .procedure_sources import source_rows
        with workspace.lock():
            check_current(workspace, request, cancelled)
            snapshot = workspace.latest(case_id)["snapshot"]
            document = next(row for row in snapshot["documents"] if row["id"] == review["documentId"])
            sources = source_rows(workspace, snapshot, manifest, restrictions, document["id"], review["hash"])
            source_key = digest({"document": review["hash"], "index": index_key,
                                 "procedureSources": sources,
                                 "case": {key: snapshot.get(key) for key in CASE_FIELDS},
                                 "document_type": document.get("documentType")})
        page_by_id = {row["materialId"]: set(row["pages"]) for row in restrictions if row["pages"] and not row["excluded"]}
        if page_by_id:
            snapshot = {**snapshot, "materials": [
                {**row, "parsedText": "", "regions": [region for region in row.get("regions", [])
                    if (region.get("locator") or {}).get("page") not in page_by_id[row["id"]]
                    and (region.get("locator") or {}).get("page")]}
                if row.get("id") in page_by_id else row for row in snapshot["materials"]]}
        upstream = context_input(snapshot, document, manifest, source_key, review["stage"])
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
            if discovered:
                upstream["decompositionContext"]["harness_discoveries"] = list({digest(row):row for row in discovered}.values())
        upstream["procedureSources"] = sources
        upstream["managedPolicy"] = policy["mode"] == "external"
        confirmed_stage = upstream["confirmed"].get("stage")
        if confirmed_stage is not None and confirmed_stage != review["stage"]:
            raise RequestError("本轮程序阶段与已确认信息不一致，请重新确认。")
    document_key = digest({"index": index_key, "recipe": recipe("document"), "document": review.get("documentId"), "hash": review.get("hash"),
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
    online = (policy["mode"] == "online" and not upstream.get("modelDisabled", False)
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
        from .gateway import gateway_token
        marker = {"mode": "online", "model": policy["model"], "gateway": policy["gateway"],
                  "authorization": sha256(gateway_token().encode("utf-8")).hexdigest()}
    return digest({"case": case_id, "document": review["documentId"], "index_generation": generation,
                   "recipe": recipe("document"), "marker": marker})


def reusable_reviewed(workspace, case_id, reuse_key):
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
    for _, (path, meta) in candidates:
        if reviewed is None:
            reviewed = path / "associated" / REVIEWED_FILE
        batch_key = digest({"document": meta["key"], "index_generation": meta["generation"]})
        try:
            batch_directory = directory(cache_path(workspace, case_id, "claim-batches", batch_key))
        except (OSError, ValueError):
            continue
        checkpoint_paths.append({"path": str(batch_directory.resolve()), "generation": meta.get("retryGeneration", 0)})
    return reviewed, checkpoint_paths


def reusable_sources(workspace, case_id, manifest, projected, filters):
    from retrieval.doclingrag.index import STRUCTURED_INDEX_VERSION, open_index

    needed = {row["path"]: tuple(row[field] for field in ("document_id", "document_version", "sha256"))
              for row in manifest["documents"] if row["path"] not in projected}
    if not needed:
        return {}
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
        if meta.get("rawRecipe") not in (None, recipe("raw")):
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


def status(workspace, request, cancelled):
    manifest, projected, omitted, index_key, document_key, policy, restrictions, upstream = inputs(workspace, request, cancelled)
    with workspace.lock():
        check_current(workspace, request, cancelled)
        index = cached(workspace, request["caseId"], "indexes", index_key)
        document = cached(workspace, request["caseId"], "documents", document_key) if document_key else None
    if document and (not index or document[1].get("generation") != index[1].get("generation")):
        document = None
    return {"ready": bool(index and (not document_key or document)), "indexReady": bool(index),
            "revision": request["revision"], "documentId": request["review"].get("documentId"),
            "indexGeneration": index[1]["generation"] if index else None,
            "online": policy["mode"] != "local", "index": index[1].get("summary") if index else None,
            "document": document[1].get("summary") if document else None, "omittedMaterials": omitted,
            "materialScope": restrictions}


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


def prepare(workspace, request, job):
    from .review import page_filters, stage_review

    manifest, projected, omitted, index_key, document_key, policy, restrictions, upstream = inputs(workspace, request, job["cancelled"])
    case_id, review = request["caseId"], request["review"]
    association_key = ordinary_key(index_key, review, policy, upstream)
    cancelled = job["cancelled"]
    progress = job["progress"]
    retry = review.get("retryDecomposition") is True
    progress.update({"kind": "phase", "stage": "staging", "done": 0, "total": 0})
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
        with path.open("rb") as stream:
            collect = lambda: progress.collect(stream)
            if index is None:
                stage_review(workspace, folder, case_id, request["revision"], review, cancelled)
                filters = page_filters(manifest, restrictions)
                with workspace.lock():
                    check_current(workspace, request, cancelled)
                    reused = reusable_sources(workspace, case_id, manifest, projected, filters)
                if reused:
                    write_json(folder / "reused-sources.json", reused)
                job["step"] = 1
                visual_options = ["--allow-visual-ocr"] if review.get("allowOnline") is True else []
                python_module(sys.executable, ROOT, "document_review.desktop", "index", folder,
                              "--progress", *visual_options, timeout=1500, cancelled=cancelled, on_progress=collect)
                built = read_json(work / "build.json")
                index = publish_cache(workspace, request, cancelled, "indexes", index_key, work,
                                      ("index.sqlite", "build.json"), {"generation": built["scope"]["index_generation"],
                                      "rawRecipe": recipe("raw"), "excludedPages": filters,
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
                    reviewed, prior_paths = reusable_reviewed(workspace, case_id, reuse_key) if not defer_decomposition else (None, [])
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
                        write_json(folder / "claim-batch-cache.json", {"path": str(batch_dir.resolve()), "prior_paths": prior_paths,
                                                                        "retry": retry, **checkpoint})
                if prior is not None:
                    write_json(folder / "reusable-association.json", prior)
                options = policy_options(folder, policy, upstream=upstream)
                job["step"] = 2
                python_module(sys.executable, ROOT, "document_review.desktop", "associate", folder,
                              "--stage", review["stage"], "--progress", *options, timeout=1500,
                              cancelled=cancelled, on_progress=collect, renew_on_progress=True)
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
                    decomposition_meta = {"decompositionVersion": plan["schema_version"]}
                    if (work / "associated" / REVIEWED_FILE).is_file():
                        decomposition_meta.update(reviewedDecomposition=True, claimReuseKey=reuse_key)
                    if retry:
                        decomposition_meta["retryGeneration"] = checkpoint["generation"]
                    if "association" in plan:
                        decomposition_meta["decompositionAssociationVersion"] = plan["association"]["schema_version"]
                publish_cache(workspace, request, cancelled, "documents", document_key, work,
                              ("associated", "review-profile.json"), {"generation": index[1]["generation"], "summary": summary,
                              "policy": policy["mode"], "ordinaryKey": association_key,
                              "awaitingSettings": defer_decomposition, **decomposition_meta}, replace=retry)
    progress.update({"kind": "phase", "stage": "prepared", "done": 1, "total": 1})
    result = status(workspace, request, cancelled)
    if not result["ready"]:
        raise RequestError("准备结果未能发布，请重试。")
    return result


def restore(workspace, request, folder, cancelled):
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
        options = policy_options(folder, policy, cached_document=doc[0], upstream=upstream)
        if projected:
            write_json(folder / "projected-materials.json", projected)
    return manifest, omitted, options
