import json
import os
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from retrieval.doclingrag.http_search import search_document_batch, search_document_index
from retrieval.doclingrag.rag import citation_rows
from retrieval.doclingrag.index import STRUCTURED_INDEX_VERSION, open_index
from retrieval.doclingrag.provenance import index_scope
from retrieval.doclingrag.rag_priority import COMPLEX_QUERY_LIMIT, TOP_FIVE, ordinary_query_limit
from retrieval.doclingrag.rag_counter_priority import select_ordinary_evidence

from .docx import read_document
from .coverage import include_required, make_inventory
from .review_plan import draft_plan, original_check
from .decomposition import PLAN_FILE, build_decomposition
from .decomposition_claims import extract_decomposition
from .decomposition_review import review_decomposition, unavailable, validate_final_graph
from .decomposition_review_rules import validate_structure
from .decomposition_reuse import REVIEWED_FILE, reuse_reviewed


MAX_FRAGMENT = 4000
MAX_INITIAL = 20
MAX_CATALOG = 500
# 原段检索与独立模型等待重叠须通过真实完整性能及关联等价门禁。
_ENABLE_ORDINARY_RETRIEVAL_OVERLAP = True


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")


def put_json(path, value):
    with path.open("xb") as stream:
        stream.write(json_bytes(value))


def get_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def build(corpus, manifest, work, threads, *, projected_sources=None, reused_sources=None, excluded_pages=None,
          progress=None, model_threads=2, visual_cloud=True, visual_supplements=None):
    from retrieval.doclingrag.build import build_index

    corpus = corpus.resolve(strict=True)
    work = work.resolve()
    if work.is_relative_to(corpus):
        raise ValueError("运行目录须放在原材料目录外。")
    work.mkdir()

    def export(path, document):
        output = work / "parsed" / (path + ".json")
        output.parent.mkdir(parents=True, exist_ok=True)
        put_json(output, document.export_to_dict())

    index = work / "index.sqlite"
    files, fragments = build_index(corpus, index, threads, version=STRUCTURED_INDEX_VERSION,
                                   manifest=manifest, on_parsed=export, projected_sources=projected_sources,
                                   reused_sources=reused_sources, excluded_pages=excluded_pages, visual_cloud=visual_cloud,
                                   progress=progress, model_threads=model_threads, visual_supplements=visual_supplements)
    with open_index(index) as db:
        result = {"files": files, "fragments": fragments, "scope": index_scope(db)}
    put_json(work / "build.json", {**result, "corpus": str(corpus)})
    return result


def source_catalog(index):
    with open_index(index) as db:
        scope = index_scope(db)
        if not scope:
            raise ValueError("原材料索引缺少案卷及版本证明。")
        rows = db.execute("SELECT path, document_id, document_version, sha256 FROM index_documents ORDER BY path")
        documents = {row["path"]: dict(row) for row in rows}
    if len(documents) > MAX_CATALOG:
        raise ValueError("单轮材料数量超过 Harness 案卷上限 500。")
    return scope, documents


def fragment_blocks(block):
    text = block["text"]
    if len(text) <= MAX_FRAGMENT:
        yield block
        return
    start = 0
    part = 0
    while start < len(text):
        end = min(start + MAX_FRAGMENT, len(text))
        if end < len(text):
            tail = text[start + MAX_FRAGMENT // 2:end]
            boundaries = list(re.finditer(r"[。！？；\n]", tail))
            if boundaries:
                end = start + MAX_FRAGMENT // 2 + boundaries[-1].end()
        part += 1
        excerpt = text[start:end]
        if excerpt.strip():
            segments = [{**segment, "start": max(start, segment["start"]), "end": min(end, segment["end"])}
                        for segment in block["segments"] if segment["start"] < end and segment["end"] > start]
            yield {**block, "id": f"{block['id']}.{part}", "parent_id": block["id"], "text": excerpt,
                   "content_start": min(len(excerpt), max(0, block["content_start"] - start)),
                   "segments": segments, "_fragment_start": start}
        start = end


def authority_snapshot(scope, documents, report, approved, *, material_scopes=None, procedure_sources=None):
    text = "\n".join(block["text"] for block in report["blocks"])
    if not text.strip() or len(text) > 100_000:
        raise ValueError("Harness 快照正文须有内容且最多 100000 字符。")
    fields = {"case_id": scope["case_id"], "snapshot_id": scope["snapshot_id"]}
    if approved is not None:
        snapshot = get_json(approved)
        identity = snapshot.get("snapshot", {})
        if any(identity.get(key) != value for key, value in fields.items()) or snapshot.get("text") != text:
            raise ValueError("已授权快照的案卷、快照标识或原文与本轮不符。")
        version = identity.get("document_version", "")
        if isinstance(version, str) and re.fullmatch(r"[0-9a-fA-F]{64}", version) and version.lower() != report["sha256"]:
            raise ValueError("已授权快照的工作稿哈希与本轮不符。")
        materials = [(row["document_id"], row["document_version"]) for row in snapshot["materials"]]
        expected = {(row["document_id"], row["document_version"]) for row in documents.values()}
        if len(materials) != len(expected) or set(materials) != expected:
            raise ValueError("已授权快照的材料 ID 或版本与索引不符。")
        # 专项来源从当前受管原件生成，受管审批仅决定如何引用。
        if procedure_sources is not None:
            snapshot.pop("procedure_sources", None)
            if procedure_sources:
                snapshot["procedure_sources"] = procedure_sources
        return snapshot
    materials = [{"document_id": row["document_id"], "document_version": row["document_version"], "kind": "未分类",
                  **(material_scopes or {}).get(row["document_id"], {})}
                 for row in documents.values()]
    return {"schema_version": 1, "snapshot": snapshot_identity(scope, report),
            "text": text, "materials": materials, **({"procedure_sources": procedure_sources} if procedure_sources else {})}


def snapshot_identity(scope, report):
    return {"case_id": scope["case_id"], "snapshot_id": scope["snapshot_id"], "document_version": report["sha256"],
            "parse_version": "docx-body-v1", "rule_version": "document-chunking-v1"}


def publish_blocked(work, output, report, scope, procedure, event_date, snapshot, reason, decomposition):
    inventory = make_inventory(report, [], snapshot, blocked_reason=reason)
    connections = {"file": report["file"], "sha256": report["sha256"], "scope": scope,
                   "snapshot": snapshot, "procedure": procedure, "event_date": event_date, "blocks": [],
                   "limitations": [*report["limitations"], {"part": "word/document.xml", "reason": reason}]}
    with TemporaryDirectory(prefix=".chunking-", dir=work) as staged:
        folder = Path(staged) / "associated"
        folder.mkdir()
        put_json(folder / "connections.json", connections)
        put_json(folder / "coverage-inventory.json", inventory)
        put_json(folder / PLAN_FILE, decomposition)
        folder.rename(output)
    return {"scope": scope, "fragments": 0, "initial_evidence": 0, "output": str(output)}


def candidate(row, documents, case_id):
    identity = documents.get(row["path"])
    fields = ("document_id", "document_version")
    if (row.get("case_id") != case_id or identity is None
            or any(row[key] != identity[key] for key in fields)):
        raise ValueError("检索证据的案卷、来源或版本与当前索引不符。")
    locator = {"location": row["location"]}
    quote = row["text"]
    key = (row["document_id"], row["document_version"],
           json.dumps(locator, sort_keys=True, ensure_ascii=True, separators=(",", ":")), quote)
    evidence_id = "local-" + sha256(json.dumps(key, ensure_ascii=True).encode("ascii")).hexdigest()
    return {"path": row["path"], "evidence_id": evidence_id, **{key: row[key] for key in fields},
            "text": quote, "locator": locator}


def indexed_evidence(index, scope, documents, evidence_ids, limit):
    wanted = set(evidence_ids)
    found = {}
    if not wanted or limit <= 0:
        return found
    with open_index(index) as db:
        db.execute("BEGIN")
        if index_scope(db) != scope:
            raise ValueError("检索时索引代次已变化，请重新关联。")
        for row in citation_rows(db):
            document = documents[row["source"]]
            if len(row["body"]) > MAX_FRAGMENT:
                continue
            evidence = candidate({"case_id": scope["case_id"], "path": row["source"],
                                  "document_id": document["document_id"], "document_version": document["document_version"],
                                  "text": row["body"], "location": {"position": row["position"], "pages": json.loads(row["pages"])}},
                                 documents, scope["case_id"])
            if evidence["evidence_id"] in wanted:
                found[evidence["evidence_id"]] = evidence
                wanted.remove(evidence["evidence_id"])
                if not wanted or len(found) == limit:
                    break
    return found


def cached_candidates(blocks, connections, index, scope, documents, top_k):
    """只复用同代索引、相同原文集合的完整普通关联，并从当前索引回查证据。"""
    if not connections:
        return None
    try:
        previous_scope = connections["scope"]
        if any(previous_scope[key] != scope[key] for key in ("case_id", "index_generation")):
            return None
        previous = connections["blocks"]
        if [(row["id"], row["text"]) for row in previous] != [(row["id"], row["text"]) for row in blocks]:
            return None
        retrieved, expected = {}, {}
        for block in previous:
            check, = block["checks"]
            # D7 可追加主张级候选，旧原段检查仍精确登记原查询的返回顺序。
            rows = block["citations"]["evidence"][:len(check["evidence_ids"])]
            ids = [row["evidence_id"] for row in rows]
            if (check["status"] != ("candidates" if rows else "no_results") or len(rows) > top_k
                    or check["evidence_ids"] != ids or len(set(ids)) != len(ids)):
                return None
            if block["text"] in retrieved and retrieved[block["text"]] != rows:
                return None
            retrieved[block["text"]] = rows
            for row in rows:
                if row["evidence_id"] in expected and expected[row["evidence_id"]] != row:
                    return None
                expected[row["evidence_id"]] = row
        actual = indexed_evidence(index, scope, documents, expected, len(expected))
        if actual != expected:
            return None
        return retrieved
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error):
        return None


def retrieve_candidates(blocks, index, scope, documents, workers, top_k, models, progress, model_threads, *, model_cache=None):
    queries = dict.fromkeys(block["text"] for block in blocks)
    if queries and models is None:
        from retrieval.doclingrag.neural import bundled_models

        if model_cache is not None and "models" in model_cache:
            models = model_cache["models"]
        else:
            models = bundled_models(threads=model_threads, rerank_workers=max(1, min(4, (os.cpu_count() or 1) // model_threads)),
                                    rerank_cache=model_cache.get("rerank_cache") if model_cache is not None else None)
            if model_cache is not None:
                model_cache["models"] = models

    def convert(found):
        if found["scope"] != scope:
            raise ValueError("检索时索引代次已变化，请重新关联。")
        return [candidate(row, documents, scope["case_id"]) for row in found["results"]]

    def retrieve(query):
        try:
            found = search_document_index(index, query, top_k, models)
        except (OSError, ValueError, sqlite3.Error):
            return None
        return convert(found)

    batch = None
    if queries and models.get("encoder") is not None and models.get("reranker") is not None:
        try:
            batch = search_document_batch(index, list(queries), top_k, models, progress=progress)
        except (OSError, ValueError, sqlite3.Error):
            # 单段重试允许其他段继续完成关联，保持原有失败状态的粒度。
            pass
    if batch is not None:
        retrieved = {query: convert(found) for query, found in batch.items()}
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            retrieved = {}
            if progress is not None:
                progress("recall_candidates", 0, len(queries))
            for number, (query, found) in enumerate(zip(queries, pool.map(retrieve, queries), strict=True), 1):
                retrieved[query] = found
                if progress is not None:
                    progress("recall_candidates", number, len(queries))
    return retrieved


def attach_evidence(blocks, index, scope, documents, workers, top_k, models, *, required_ids=(), own_cases=None,
                    progress=None, model_threads=2, previous_connections=None, model_cache=None):
    for block in blocks:
        block["checks"] = [original_check(block)]
    limits = {text: ordinary_query_limit(text) if top_k is None else top_k
              for text in dict.fromkeys(block["text"] for block in blocks)}
    batch_limit = max(limits.values(), default=TOP_FIVE if top_k is None else top_k)
    retrieved = cached_candidates(blocks, previous_connections, index, scope, documents, batch_limit)
    if top_k is None and retrieved is not None and any(
            limits[text] > TOP_FIVE and 0 < len(rows) < limits[text] for text, rows in retrieved.items()):
        # 旧固定五条回执或未能确认容量的复用结果，应重新取得复杂原段的完整预算。
        retrieved = None
    if retrieved is None:
        retrieved = retrieve_candidates(blocks, index, scope, documents, workers, batch_limit, models, progress, model_threads,
                                        model_cache=model_cache)
    elif progress is not None:
        progress("recall_candidates", len(retrieved), len(retrieved))
    # 已确认期间的证据可独立于检索排序，仍须由当前索引回切身份及原文。
    wanted = set(required_ids)
    initial = indexed_evidence(index, scope, documents, wanted, MAX_CATALOG)
    if wanted - initial.keys():
        raise ValueError("已确认期间的证据无法在当前索引回查。")
    if own_cases:
        from .upstream import case_identity
        with open_index(index) as db:
            if index_scope(db) != scope:
                raise ValueError("本案裁判来源与当前索引不符。")
            for path, document in documents.items():
                number = own_cases.get(document["document_id"])
                if not number or len(initial) == MAX_CATALOG:
                    continue
                source = None
                for row in citation_rows(db, path):
                    quote = row["body"]
                    if not quote.strip() or len(quote) > MAX_FRAGMENT:
                        continue
                    if source is None or case_identity(number) in case_identity(quote):
                        source = candidate({"case_id": scope["case_id"], "path": path,
                                            "document_id": document["document_id"], "document_version": document["document_version"],
                                            "text": quote, "location": {"position": row["position"], "pages": json.loads(row["pages"])}},
                                           documents, scope["case_id"])
                    if case_identity(number) in case_identity(quote):
                        break
                if source:
                    initial[source["evidence_id"]] = source
    for block in blocks:
        check, = block["checks"]
        rows = retrieved[block["text"]]
        if rows is None:
            check.update(status="failed", reason="本地证据查询失败", evidence_ids=[])
            rows = []
        else:
            rows = rows[:limits[block["text"]]]
            if top_k is None:
                rows = select_ordinary_evidence(block["text"], rows)
            check.update(status="candidates" if rows else "no_results",
                         evidence_ids=[row["evidence_id"] for row in rows])
        evidence = {row["evidence_id"]: row for row in rows}
        block["citations"] = {"evidence": list(evidence.values()), "statutes": [], "similar_cases": []}
        block["initial_evidence_ids"] = []

    def add_initial(block, rows):
        ids = block["initial_evidence_ids"]
        for row in rows:
            evidence_id = row["evidence_id"]
            if len(ids) == MAX_INITIAL:
                break
            if len(row["text"]) > MAX_FRAGMENT:
                continue
            if evidence_id not in initial and len(initial) == MAX_CATALOG:
                continue
            initial[evidence_id] = row
            ids.append(evidence_id)

    for block in blocks:
        rows = block["citations"]["evidence"]
        add_initial(block, rows[:TOP_FIVE] if top_k is None else rows)
    if top_k is None:
        # 全部原段的基础五条先写入目录，复杂原段的扩展证据使用剩余容量。
        for block in blocks:
            add_initial(block, block["citations"]["evidence"][TOP_FIVE:])
    for block in blocks:
        block["initial_evidence_omitted"] = len(block["citations"]["evidence"]) - len(block["initial_evidence_ids"])
    return list(initial.values())


def _ordinary_selection(report, screened, marker, previous_association, scope, *, optional_screening=False):
    previous_connections = None
    selection = None
    if previous_association is not None:
        try:
            old = previous_association["connections"]
            marked = previous_association["selection"]
            if (old["sha256"] == report["sha256"] and marked["sha256"] == report["sha256"]
                    and old["scope"]["case_id"] == scope["case_id"]
                    and old["scope"]["index_generation"] == scope["index_generation"]):
                ids = marked["ids"]
                rows = [block for block in screened["blocks"] if block["id"] in ids]
                if [block["id"] for block in rows] == ids:
                    selection = {**screened, "blocks": rows, "paragraph_selection": marked["paragraph_selection"]}
                    previous_connections = old
        except (KeyError, TypeError, ValueError):
            pass
    if selection is None:
        mark = getattr(marker, "mark_optional", marker.mark) if optional_screening else marker.mark
        selection = mark(screened)
    marked = {"sha256": report["sha256"], "ids": [row["id"] for row in selection["blocks"]],
              "paragraph_selection": selection.get("paragraph_selection")}
    blocks = [fragment for block in include_required(screened, selection) for fragment in fragment_blocks(block)]
    return selection, marked, blocks, previous_connections


def associate(work, document, marker, procedure, *, approved=None, event_date=None, workers=4, top_k=5, models=None,
              progress=None, upstream=None, procedure_sources=None, model_threads=2, previous_association=None,
              decomposition_context=None, previous_reviewed=None, rerank_cache=None):
    from .upstream import SCOPE_KINDS, check_candidates, complete_periods, confirmed_materials, document_candidates, own_case_documents, scope_mode
    from .context_candidates import specialty_candidates
    work = work.resolve(strict=True)
    output = work / "associated"
    if output.exists() or output.is_symlink():
        raise ValueError("关联结果已存在，请使用新运行目录。")
    built = get_json(work / "build.json")
    document = document.resolve(strict=True)
    if document.is_relative_to(Path(built["corpus"])):
        raise ValueError("待核文书须放在原材料目录外。")
    index = work / "index.sqlite"
    scope, documents = source_catalog(index)
    if built["scope"] != scope:
        raise ValueError("当前索引与建库产物的版本证明不一致。")
    if progress is not None:
        progress("document_read", 0, 0)
    report = read_document(document, include_structure=True)
    if report["sha256"] in {row["sha256"] for row in documents.values()}:
        raise ValueError("待核文书原件已在证据索引中，请重建材料范围。")
    text = "\n".join(block["text"] for block in report["blocks"])
    mode = scope_mode(upstream) if upstream else "full"
    selected_kinds = SCOPE_KINDS[mode]
    context = dict(decomposition_context or (upstream or {}).get("decompositionContext") or {})
    context["event_date"] = event_date
    context["authority_approved"] = False
    selected_sources = procedure_sources if procedure_sources is not None else (upstream or {}).get("procedureSources")
    if selected_sources is not None:
        context["procedure_sources"] = [{key: row[key] for key in ("evidence_id", "document_id", "document_version", "kind")}
                                        for row in selected_sources]
    if not text.strip() or len(text) > 100_000:
        reason = "EMPTY_SNAPSHOT_TEXT" if not text.strip() else "SNAPSHOT_TEXT_LIMIT"
        snapshot = snapshot_identity(scope, report)
        decomposition = build_decomposition(report, scope, snapshot, procedure, documents, context=context,
                                            upstream=upstream, scope_mode=mode, included_kinds=selected_kinds,
                                            blocked_reason=reason)
        return publish_blocked(work, output, report, scope, procedure, event_date, snapshot, reason, decomposition)
    authority = authority_snapshot(scope, documents, report, approved,
                                   material_scopes=confirmed_materials(upstream) if upstream else None,
                                   procedure_sources=procedure_sources if procedure_sources is not None else
                                   (upstream.get("procedureSources") if upstream else None))
    context["authority_approved"] = approved is not None
    if authority.get("procedure_sources") is not None:
        context["procedure_sources"] = [{key: row[key] for key in ("evidence_id", "document_id", "document_version", "kind")}
                                        for row in authority["procedure_sources"]]
    decomposition = build_decomposition(report, scope, authority["snapshot"], procedure, documents,
                                        context=context, upstream=upstream, scope_mode=mode,
                                        included_kinds=selected_kinds)
    if progress is not None:
        progress("paragraph_screening", 0, 0)
    if previous_reviewed:
        try:
            validate_structure(previous_reviewed)
            validate_final_graph(previous_reviewed)
            cache = getattr(marker, "claim_batch_cache", None)
            if cache is not None:
                cache.configure_prior(previous_reviewed)
        except (ValueError, KeyError, TypeError, RecursionError):
            previous_reviewed = None
    defer_decomposition = context.get("defer_decomposition") is True
    reused = None if defer_decomposition or context.get("retry_decomposition") else reuse_reviewed(decomposition, previous_reviewed)
    from .claim_preparation import independent_overlap_allowed, prepare_independent_claims
    overlap_claims = not defer_decomposition and reused is None and independent_overlap_allowed(decomposition, marker)
    screened = report if selected_kinds is None else {**report, "blocks": [block for block in report["blocks"] if block["kind"] in selected_kinds]}
    model_cache = {"rerank_cache": rerank_cache}
    own_cases = None
    runtime_events = None

    def prepare_claims(structure):
        reviewed = None
        if defer_decomposition:
            plan = unavailable(structure, "AWAITING_CONTEXT_CONFIRMATION")
        else:
            if reused is not None:
                plan = reused
            elif overlap_claims:
                plan = prepare_independent_claims(structure, marker, progress=progress)
            else:
                first_pass = extract_decomposition(structure, marker, progress=progress)
                plan = review_decomposition(structure, first_pass, marker, progress=progress)
            if context.get("persist_reviewed") and plan.get("extraction"):
                reviewed = deepcopy(plan)
        if context.get("claim_edits") and not defer_decomposition:
            from .claim_edits import apply_ledger
            plan = apply_ledger(plan, context["claim_edits"])
        return plan, reviewed

    def select_ordinary():
        return _ordinary_selection(report, screened, marker, previous_association, scope,
                                   optional_screening=not defer_decomposition)

    def retrieve_ordinary(blocks, previous_connections, report_progress):
        return attach_evidence(blocks, index, scope, documents, workers, top_k, models,
                               required_ids=(row["evidence_id"] for row in authority.get("complete_periods", [])),
                               own_cases=own_cases, progress=report_progress, model_threads=model_threads,
                               previous_connections=previous_connections, model_cache=model_cache)

    if _ENABLE_ORDINARY_RETRIEVAL_OVERLAP and overlap_claims:
        # 筛选云端请求先完成，本地关联独立执行，D3/D5 仍共用原两槽。
        selection, marked, blocks, previous_connections = select_ordinary()
        own_cases = own_case_documents(upstream) if upstream else None
        events, progress_lock = [], Lock()
        ordinary_visible = False
        def ordinary_progress(*event):
            with progress_lock:
                if ordinary_visible:
                    progress(*event)
                else:
                    events.append(event)
        from harness.evidence_harness.runtime.task_runtime import Task, TaskExecutor

        def prepare_task(_):
            result = prepare_claims(decomposition)
            if progress is not None:
                # D3/D5 阶段完成后按既有事件格式顺序发布已完成的普通关联进度。
                nonlocal ordinary_visible
                with progress_lock:
                    for event in events:
                        progress(*event)
                    events.clear()
                    ordinary_visible = True
            return result

        executor = TaskExecutor(workers=2)
        results = executor.run([
            Task("claim-preparation", prepare_task),
            Task("ordinary-retrieval", lambda _: retrieve_ordinary(blocks, previous_connections,
                        ordinary_progress if progress is not None else None)),
        ])
        decomposition, reviewed = results["claim-preparation"]
        initial = results["ordinary-retrieval"]
        runtime_events = executor.events
    else:
        decomposition, reviewed = prepare_claims(decomposition)
        selection, marked, blocks, previous_connections = select_ordinary()
        own_cases = own_case_documents(upstream) if upstream else None
        initial = retrieve_ordinary(blocks, previous_connections, progress)
    catalog = {"schema_version": 1, "case_id": scope["case_id"],
               "documents": [{key: value for key, value in row.items() if key != "sha256"} for row in documents.values()],
               "initial_evidence": [{key: value for key, value in row.items() if key != "path"} for row in initial]}
    from .claim_handoff import approved_choice, draft_claims, merge_claim_evidence, preview_summary

    legacy_plan = draft_plan(report, blocks, authority)
    review_plan = draft_claims(decomposition, legacy_plan, upstream, blocks=blocks)
    choices = (upstream or {}).get("confirmed", {}).get("checks", {})
    if isinstance(choices, dict):
        requested = {choices[row["candidate_id"]].get("evidenceId") for row in review_plan["candidates"]
                     if approved_choice(row, choices.get(row["candidate_id"])) and isinstance(choices[row["candidate_id"]].get("evidenceId"), str)}
        if requested:
            present = {row["evidence_id"] for row in initial}
            extras = indexed_evidence(index, scope, documents, requested - present, MAX_CATALOG - len(initial))
            from .decomposition_association import ordinary_allowed, ordinary_guard

            banned, excluded = ordinary_guard(index, scope, documents, decomposition["input_identity"], authority, own_cases)
            initial.extend(row for row in extras.values() if ordinary_allowed(row, banned, excluded))
    if upstream is not None and approved is None:
        periods = complete_periods(upstream, initial, authority, review_plan)
        if periods:
            authority["complete_periods"] = periods
    from .decomposition_association import associate_claims

    def claim_retrieve(queries):
        return retrieve_candidates([{"text": query} for query in queries], index, scope, documents, workers, 5,
                                   models, progress, model_threads, model_cache=model_cache)

    retrieval_identity = {"mode": "bundled" if models is None else "explicit",
                          "legacy_top_k": COMPLEX_QUERY_LIMIT if top_k is None else top_k, "claim_top_k": 5,
                          "model_threads": model_threads, "own_cases": own_cases or {}}
    if models is not None:
        retrieval_identity["model_fingerprints"] = {name: getattr(model, "fingerprint", None) for name, model in models.items()}
    decomposition = associate_claims(decomposition, index, scope, documents, blocks, authority, initial,
                                     retrieve=claim_retrieve, own_cases=own_cases, retrieval=retrieval_identity,
                                     review_plan=review_plan, upstream=upstream)
    review_plan = draft_claims(decomposition, legacy_plan, upstream)
    initial = merge_claim_evidence(decomposition, blocks, catalog, initial, index, scope, documents, authority, own_cases,
                                   ordinary_base_limit=TOP_FIVE if top_k is None else None)
    catalog["initial_evidence"] = [{key: value for key, value in row.items() if key != "path"} for row in initial]
    if progress is not None:
        progress("association", 0, 0)
    inventory = make_inventory(report, blocks, authority["snapshot"])
    if selected_kinds is not None:
        included = {row["id"] for row in screened["blocks"]}
        for unit in inventory["units"]:
            if unit["unit_id"] not in included and unit["status"] == "NEEDS_REVIEW":
                unit["reason"] = "OUTSIDE_REQUESTED_SCOPE"
        inventory["limitations"].append({"reason": "LIMITED_REVIEW_SCOPE", "scope": scope_mode(upstream)})
    connections = {**{key: value for key, value in selection.items() if key not in {"coverage_parts", "structure_inventory"}},
                   "blocks": [{key: value for key, value in block.items() if key != "_fragment_start"} for block in blocks],
                   "scope": scope, "procedure": procedure, "snapshot": authority["snapshot"], "event_date": event_date}
    if any(len(json_bytes(value)) > 2_000_000 for value in (catalog, authority)):
        return publish_blocked(work, output, report, scope, procedure, event_date, authority["snapshot"],
                               "AUTHORITY_OR_CATALOG_SIZE_LIMIT",
                               build_decomposition(report, scope, authority["snapshot"], procedure, documents,
                                                   context=context, upstream=upstream, scope_mode=mode,
                                                   included_kinds=selected_kinds,
                                                   blocked_reason="AUTHORITY_OR_CATALOG_SIZE_LIMIT"))
    with TemporaryDirectory(prefix=".chunking-", dir=work) as staged:
        folder = Path(staged) / "associated"
        folder.mkdir()
        put_json(folder / "case.catalog.json", catalog)
        put_json(folder / "case.snapshot.json", authority)
        put_json(folder / "connections.json", connections)
        put_json(folder / "review-plan.json", review_plan)
        put_json(folder / "coverage-inventory.json", inventory)
        put_json(folder / PLAN_FILE, decomposition)
        if reviewed is not None:
            put_json(folder / REVIEWED_FILE, reviewed)
        put_json(folder / "ordinary-selection.json", marked)
        if runtime_events is not None:
            put_json(folder / "runtime-trace.json", {"version": 1, "events": runtime_events})
        if upstream is not None:
            candidates = document_candidates(report, upstream, decomposition=decomposition)
            candidates["checks"] = check_candidates(review_plan, blocks, decomposition=decomposition, initial=initial,
                                                   include_ids=(upstream.get("confirmed", {}).get("checks") or {}).keys())
            summary = preview_summary(decomposition, review_plan)
            if summary is not None:
                candidates["decomposition"] = summary
            candidates["specialtyCandidates"] = specialty_candidates(candidates["checks"], upstream["stage"], candidates["suggestedTemplate"])
            put_json(folder / "upstream-candidates.json", candidates)
        folder.rename(output)
    return {"scope": scope, "fragments": len(blocks), "initial_evidence": len(initial), "output": str(output)}
