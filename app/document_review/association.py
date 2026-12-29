import json
import os
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy
from hashlib import sha256
from itertools import islice
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock

from harness.evidence_harness.runtime.tasks import TaskGraph, TaskSpec
from harness.evidence_harness.runtime.skill_runtime import invoke_skill
from retrieval.doclingrag.http_search import search_document_batch, search_document_index
from retrieval.doclingrag.rag import citation_rows
from retrieval.doclingrag.index import open_index
from retrieval.doclingrag.provenance import index_scope
from retrieval.doclingrag.rag_priority import COMPLEX_QUERY_LIMIT, TOP_FIVE, ordinary_query_limit
from retrieval.doclingrag.rag_counter_priority import select_ordinary_evidence

from .indexing import build, get_json, json_bytes, put_json
from .task_flow import document_execution
from .docx import read_document
from .coverage import include_required, make_inventory
from .review_plan import draft_plan, original_check
from .decomposition import PLAN_FILE, build_decomposition
from .decomposition_claims import extract_decomposition
from .decomposition_review import review_decomposition, unavailable, validate_final_graph
from .decomposition_review_rules import validate_structure
from .decomposition_reuse import REVIEWED_FILE, reuse_reviewed


_search = import_module("harness.evidence_harness.skills.harness-evidence-retrieval.scripts.index_search")
candidate, indexed_evidence, cached_candidates = _search.candidate, _search.indexed_evidence, _search.cached_candidates
payment_candidates = _search.payment_candidates
MAX_FRAGMENT = _search.MAX_FRAGMENT
MAX_INITIAL = 20
MAX_CATALOG = _search.MAX_CATALOG
# 原段检索与独立模型等待重叠须通过真实完整性能及关联等价门禁。
_ENABLE_ORDINARY_RETRIEVAL_OVERLAP = True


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
        snapshot = approved if isinstance(approved, dict) else get_json(approved)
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


def retrieve_candidates(blocks, index, scope, documents, workers, top_k, models, progress, model_threads, *, model_cache=None):
    return invoke_skill("F5", "retrieve", blocks, index, scope, documents, workers, top_k, models, progress, model_threads, model_cache=model_cache, single=search_document_index,
                      batch_search=search_document_batch)


class PreparationCacheMiss(Exception):
    """确认时需要重新调用模型或检索，交回隔离进程。"""


def attach_evidence(blocks, index, scope, documents, workers, top_k, models, *, required_ids=(), own_cases=None,
                    progress=None, model_threads=2, previous_connections=None, model_cache=None,
                    materials=None, cache_only=False, payment_matches=None):
    for block in blocks:
        block["checks"] = [original_check(block)]
    limits = {text: ordinary_query_limit(text) if top_k is None else top_k
              for text in dict.fromkeys(block["text"] for block in blocks)}
    batch_limit = max(limits.values(), default=TOP_FIVE if top_k is None else top_k)
    direct = payment_candidates(blocks, index, scope, documents, materials) if top_k is None and models is None and not own_cases else None
    retrieved = direct if direct is not None else cached_candidates(blocks, previous_connections, index, scope, documents, batch_limit)
    if top_k is None and retrieved is not None and direct is None:
        # 单笔交易在当前索引已重新证明唯一性时，保留完全相同的原件定位。
        # 其他短结果仍需完整覆盖当前原文，不能把过期或冲突的单据视作充分。
        short = [rows for text, rows in retrieved.items()
                 if limits[text] > TOP_FIVE and 0 < len(rows) < limits[text]
                 and not (payment_matches and payment_matches.get(text) == rows)]
        if short and previous_connections:
            # 小案的候选数量可能小于预算。只有逐条覆盖当前全部可引原文时才复用。
            with open_index(index) as db:
                db.execute("BEGIN")
                if index_scope(db) != scope:
                    raise ValueError("检索时索引代次已变化，请重新关联。")
                citations = list(islice(citation_rows(db), batch_limit + 1))
            if any(len(rows) != len(citations) for rows in short):
                retrieved = None
        elif short:
            retrieved = None
    if retrieved is None:
        if cache_only:
            raise PreparationCacheMiss
        retrieved = dict(payment_matches or {})
        remaining = [block for block in blocks if block["text"] not in retrieved]
        if remaining:
            retrieved.update(retrieve_candidates(remaining, index, scope, documents, workers, batch_limit, models,
                                                 progress, model_threads, model_cache=model_cache))
        elif progress is not None:
            progress("recall_candidates", len(retrieved), len(retrieved))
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


def _ordinary_selection(report, screened, marker, previous_association, scope, approved_original_blocks=(), *, cache_only=False):
    previous_connections = None
    selection = None
    if previous_association is not None:
        try:
            old = previous_association["connections"]
            marked = previous_association["selection"]
            if (old["sha256"] == report["sha256"] and marked["sha256"] == report["sha256"]
                    and old["scope"]["case_id"] == scope["case_id"]
                    and old["scope"]["index_generation"] == scope["index_generation"]
                    and not (marked["paragraph_selection"] or {}).get("unscreened")):
                ids = marked["ids"]
                rows = [block for block in screened["blocks"] if block["id"] in ids]
                if [block["id"] for block in rows] == ids:
                    selection = {**screened, "blocks": rows, "paragraph_selection": marked["paragraph_selection"]}
                    previous_connections = old
        except (KeyError, TypeError, ValueError):
            pass
    if selection is None:
        if cache_only:
            raise PreparationCacheMiss
        selection = marker.mark(screened)
    marked = {"sha256": report["sha256"], "ids": [row["id"] for row in selection["blocks"]],
              "paragraph_selection": selection.get("paragraph_selection")}
    selected_ids = set(marked["ids"]) | set(approved_original_blocks)
    selected = {**selection, "blocks": [block for block in screened["blocks"] if block["id"] in selected_ids]}
    blocks = [fragment for block in include_required(screened, selected) for fragment in fragment_blocks(block)]
    return selection, marked, blocks, previous_connections


@document_execution
def associate(work, document, marker, procedure, *, approved=None, event_date=None, workers=4, top_k=5, models=None,
              progress=None, upstream=None, procedure_sources=None, model_threads=2, previous_association=None,
              decomposition_context=None, previous_reviewed=None, rerank_cache=None, cache_only=False, prepared_models=None,
              prepared_report=None, approved_proofs=None):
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
    document_hash = sha256(document.read_bytes()).hexdigest()
    if approved is not None:
        approved = get_json(approved)
    input_key = sha256(json_bytes([built["scope"], document_hash, procedure, upstream, approved, event_date,
                                   decomposition_context, procedure_sources])).hexdigest()

    def structure(_, inputs):
        (scope, documents), report = inputs
        if built["scope"] != scope:
            raise ValueError("当前索引与建库产物的版本证明不一致。")
        if report["sha256"] in {row["sha256"] for row in documents.values()}:
            raise ValueError("待核文书原件已在证据索引中，请重建材料范围。")
        text = "\n".join(block["text"] for block in report["blocks"])
        if not text.strip() or len(text) > 100_000:
            return None, None
        authority = authority_snapshot(scope, documents, report, approved,
                                       material_scopes=confirmed_materials(upstream) if upstream else None,
                                       procedure_sources=selected_sources)
        context["authority_approved"] = approved is not None
        plan = invoke_skill("F2", "structure", report, scope, authority["snapshot"], procedure, documents,
                          context=context, upstream=upstream, scope_mode=mode, included_kinds=selected_kinds)
        return authority, plan

    def read_draft(_, inputs):
        if prepared_report is not None and document_hash == prepared_report["sha256"]:
            return prepared_report
        report = read_document(document, include_structure=True)
        if report["sha256"] != document_hash:
            raise ValueError("文书已变化，请重新准备。")
        return report

    from .task_flow import current, compatibility, run_stage
    flow = current()
    actions = {"D0": lambda _, inputs: source_catalog(index), "D1": read_draft, "D2": structure}
    if progress is not None:
        progress("document_read", 0, 0)
    mode = scope_mode(upstream) if upstream else "full"
    selected_kinds = SCOPE_KINDS[mode]
    context = dict(decomposition_context or (upstream or {}).get("decompositionContext") or {})
    context["event_date"] = event_date
    context["authority_approved"] = False
    selected_sources = procedure_sources if procedure_sources is not None else (upstream or {}).get("procedureSources")
    if selected_sources is not None:
        context["procedure_sources"] = [{key: row[key] for key in ("evidence_id", "document_id", "document_version", "kind")}
                                        for row in selected_sources]
    if compatibility():
        catalog = source_catalog(index)
        draft = read_draft(None, ())
        prepared = {"catalog": catalog, "document": draft, "structure": structure(None, (catalog, draft))}
    else:
        after_index = ("D0.index",) if flow and flow.has_stage("D0.index") else ()
        graph = flow.graph(actions, after=after_index) if flow else TaskGraph(input_key, actions)
        prepared = graph.run({"catalog": TaskSpec("D0", built["scope"]["index_generation"]),
                              "document": TaskSpec("D1", document_hash),
                              "structure": TaskSpec("D2", input_key, ("catalog", "document"))})
        if flow:
            flow.stage("D2", graph.identities["structure"])
    scope, documents = prepared["catalog"]
    report = prepared["document"]
    authority, decomposition = prepared["structure"]
    if decomposition is None:
        reason = "EMPTY_SNAPSHOT_TEXT" if not any(block["text"].strip() for block in report["blocks"]) else "SNAPSHOT_TEXT_LIMIT"
        snapshot = snapshot_identity(scope, report)
        decomposition = build_decomposition(report, scope, snapshot, procedure, documents, context=context,
                                            upstream=upstream, scope_mode=mode, included_kinds=selected_kinds,
                                            blocked_reason=reason)
        return publish_blocked(work, output, report, scope, procedure, event_date, snapshot, reason, decomposition)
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
    retry_decomposition = context.get("retry_decomposition") is True
    reused = None if defer_decomposition or retry_decomposition else reuse_reviewed(decomposition, previous_reviewed)
    fallback = None
    if (not defer_decomposition and not retry_decomposition and not compatibility() and context.get("policy_mode") == "online"
            and context.get("model_transfer_allowed") is True and not context.get("claim_edits")):
        from .claim_completion import approved_gaps
        from .decomposition_review import MAX_REPAIRS

        gaps = approved_gaps(reused or decomposition, upstream or {}, fresh=reused is None)
        if reused and gaps:
            from .decomposition_review import check_signature, stable_id
            # 只跳过已成功返回判定的同一目标。新获批或未返回的范围仍需复读。
            reviewed_ids = {t["target_id"] for step in reused["review"].get("repair_history", [])
                            if step.get("attempt", 0) > MAX_REPAIRS for call in step.get("calls", [])
                            if call.get("state") == "CANDIDATE" for t in call.get("target_reviews", [])}
            for row in reused["checks"]:
                if row["check_id"] in gaps and stable_id("repair-target", check_signature(row)) in reviewed_ids:
                    del gaps[row["check_id"]]
        if gaps and cache_only:
            raise PreparationCacheMiss
        cache = getattr(marker, "claim_batch_cache", None)
        if gaps and cache and (not reused or cache.prior_paths) and getattr(marker, "gateway", False):
            cache.closure = {"checks": gaps, "remaining": 10, "phase": f"decomposition_repair_{MAX_REPAIRS + 1}:",
                             "replay": reused is not None}
            if reused:
                fallback, reused, retry_decomposition = reused, None, True
    mechanical = False
    from .claim_preparation import independent_overlap_allowed, prepare_independent_claims, prepare_payment_claims
    screened = report if selected_kinds is None else {**report, "blocks": [block for block in report["blocks"] if block["kind"] in selected_kinds]}
    if (not compatibility() and not defer_decomposition and not retry_decomposition and reused is None and not context.get("claim_edits")
            and (upstream or {}).get("confirmed") and top_k is None and models is None
            and (getattr(marker, "gateway", False) or (cache_only and context.get("model_transfer_allowed") is True
                                                      and context.get("policy_mode") == "online"))
            and not authority.get("procedure_sources")):
        facts = [block for block in screened["blocks"] if block["kind"] != "heading"]
        # D3/D5 只核对文书自身。证据缺失、金额冲突由后续关联与核验处理。
        # 只读缓存路径仍要求整案可在本地完成，避免启动未授权的检索。
        if not cache_only or payment_candidates(facts, index, scope, documents, authority["materials"]) is not None:
            reviewed_payments = prepare_payment_claims(decomposition, progress)
            if reviewed_payments is not None:
                from .desktop import LocalParagraphMarker

                reused = reviewed_payments
                marker = LocalParagraphMarker()
                mechanical = True
    if cache_only and reused is None:
        raise PreparationCacheMiss
    overlap_claims = not compatibility() and not defer_decomposition and reused is None and independent_overlap_allowed(decomposition, marker)
    model_cache = {"rerank_cache": rerank_cache}
    if prepared_models is not None:
        prepared_models["reranker"].batch_cache = rerank_cache
        model_cache["models"] = prepared_models
    own_cases = None
    from .claim_handoff import original_scope_blocks
    original_approvals = (upstream or {}).get("confirmed", {}).get("originalApproval") or {}
    if not isinstance(original_approvals, dict):
        original_approvals = {}
    approved_original_blocks = {block_id for entry in original_approvals.values()
                                if isinstance(entry, dict) and entry.get("decision") in {"approved", "deferred"}
                                for block_id in original_scope_blocks(decomposition, entry.get("anchors"))}
    if not defer_decomposition and (upstream or {}).get("confirmed"):
        # 主张识别不确定时仍核验完整实质原文，不能因段落筛选或候选被拒而遗漏范围。
        approved_original_blocks.update(block["block_id"] for block in decomposition["blocks"]
                                        if block["in_scope"] and block["quality"] == "READABLE"
                                        and any(span["disposition"] in {"SUBSTANTIVE", "UNRESOLVED"} for span in block["dispositions"]))

    def prepare_claims(structure, report_progress=progress, cancelled=None):
        reviewed = None
        if defer_decomposition:
            plan = unavailable(structure, "AWAITING_CONTEXT_CONFIRMATION")
        else:
            if reused is not None:
                plan = reused
            elif overlap_claims:
                plan = prepare_independent_claims(structure, marker, progress=report_progress, cancelled=cancelled,
                                                  prior_reviewed=previous_reviewed if retry_decomposition else None)
            else:
                first_pass = extract_decomposition(structure, marker, progress=report_progress)
                plan = run_stage("D5", first_pass["plan_digest"],
                                 lambda: review_decomposition(structure, first_pass, marker, progress=report_progress,
                                                              prior_reviewed=previous_reviewed if retry_decomposition else None),
                                 after=("D4",))
            if fallback is not None:
                from .claim_completion import prefer_repaired
                plan = prefer_repaired(fallback, plan, gaps)
            if approved_proofs and not context.get("claim_edits") and context.get("model_transfer_allowed") is True:
                from .decomposition_reuse import preserve_approved
                plan = preserve_approved(structure, plan, approved_proofs,
                                         (upstream or {}).get("confirmed", {}).get("claimApproval"))
            if context.get("persist_reviewed") and plan.get("extraction"):
                reviewed = deepcopy(plan)
        if context.get("claim_edits") and not defer_decomposition:
            from .claim_edits import apply_ledger
            plan = apply_ledger(plan, context["claim_edits"])
        return plan, reviewed

    def select_ordinary():
        return _ordinary_selection(report, screened, marker, previous_association, scope, approved_original_blocks,
                                   cache_only=cache_only and not mechanical)

    def retrieve_ordinary(blocks, previous_connections, report_progress):
        if flow is not None and flow.observer and not compatibility():
            identity = sha256(json_bytes([scope, blocks, top_k, own_cases, cache_only])).hexdigest()
            return flow.task("D6.candidates", identity,
                             lambda: ordinary_candidates(blocks, previous_connections, report_progress), after=("D2",))
        return ordinary_candidates(blocks, previous_connections, report_progress)

    def ordinary_candidates(blocks, previous_connections, report_progress):
        matches = None
        # 桌面确认普通核验范围后会保存 approved=False 的选项。复用独立复核时，
        # 仍应在当前索引重新定位单笔原始行，避免把 OCR 页眉拼入交易证明。
        choices = (upstream or {}).get("confirmed", {}).get("checks") or {}
        ordinary_only = isinstance(choices, dict) and all(
            isinstance(choice, dict) and choice.get("approved") is False for choice in choices.values())
        verified_payments = (reused and reused["review"]["state"] == "VERIFIED" and reused["checks"]
                             and all(row.get("review_basis") == "INDEPENDENT_MECHANICAL" for row in reused["checks"]))
        if (verified_payments and not compatibility() and (not cache_only or previous_connections is not None)
                and approved is None and not own_cases
                and not context.get("claim_edits") and not authority.get("complete_periods") and ordinary_only):
            matches = invoke_skill("F5", "transactions", blocks, index, scope, documents, authority, decomposition["input_identity"])
        return attach_evidence(blocks, index, scope, documents, workers, top_k, models,
                               required_ids=(row["evidence_id"] for row in authority.get("complete_periods", [])),
                               own_cases=own_cases, progress=report_progress, model_threads=model_threads,
                               previous_connections=previous_connections, model_cache=model_cache,
                               materials=authority["materials"], cache_only=cache_only, payment_matches=matches)

    if _ENABLE_ORDINARY_RETRIEVAL_OVERLAP and overlap_claims:
        parallel_screening = getattr(marker, "claim_parallel_screening", False)
        selected = None if parallel_screening else select_ordinary()
        own_cases = own_case_documents(upstream) if upstream else None
        events, claim_events, progress_lock = [], [], Lock()
        cancelled = Event()
        screening_done = not parallel_screening
        ordinary_visible = False

        def claim_progress(*event):
            with progress_lock:
                if screening_done:
                    progress(*event)
                else:
                    claim_events.append(event)

        def ordinary_progress(*event):
            with progress_lock:
                if ordinary_visible:
                    progress(*event)
                else:
                    events.append(event)
        def ordinary_pipeline():
            nonlocal screening_done
            try:
                ordinary_selection = selected if selected is not None else select_ordinary()
            except BaseException:
                cancelled.set()
                raise
            if progress is not None:
                with progress_lock:
                    for event in claim_events:
                        progress(*event)
                    claim_events.clear()
                    screening_done = True
            _, _, ordinary_blocks, previous = ordinary_selection
            return ordinary_selection, retrieve_ordinary(ordinary_blocks, previous, ordinary_progress if progress is not None else None)

        with ThreadPoolExecutor(max_workers=1) as ordinary:
            pending = ordinary.submit(copy_context().run, ordinary_pipeline)
            decomposition, reviewed = prepare_claims(decomposition, claim_progress if progress is not None else None, cancelled)
            if progress is not None:
                # D3/D5 阶段完成后按既有事件格式顺序发布已完成的普通关联进度。
                with progress_lock:
                    for event in events:
                        progress(*event)
                    events.clear()
                    ordinary_visible = True
            (selection, marked, blocks, previous_connections), initial = pending.result()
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
        if cache_only:
            raise PreparationCacheMiss
        return retrieve_candidates([{"text": query} for query in queries], index, scope, documents, workers, 5,
                                   models, progress, model_threads, model_cache=model_cache)

    retrieval_identity = {"mode": "bundled" if models is None else "explicit",
                          "legacy_top_k": COMPLEX_QUERY_LIMIT if top_k is None else top_k, "claim_top_k": 5,
                          "model_threads": model_threads, "own_cases": own_cases or {}}
    if models is not None:
        retrieval_identity["model_fingerprints"] = {name: getattr(model, "fingerprint", None) for name, model in models.items()}
    def associate_released():
        return associate_claims(decomposition, index, scope, documents, blocks, authority, initial,
                                retrieve=claim_retrieve, own_cases=own_cases, retrieval=retrieval_identity,
                                review_plan=review_plan, upstream=upstream)

    if flow and not compatibility() and reused is not None and not mechanical:
        flow.restored("D5", decomposition["plan_digest"], after=("D2",))
    after = ("D2",) if defer_decomposition or decomposition["coverage"]["blocked_reason"] else ("D5",)
    if flow and flow.has_stage("D6.candidates"):
        after += ("D6.candidates",)
    decomposition = run_stage("D6", decomposition["plan_digest"], associate_released, after=after)
    review_plan = draft_claims(decomposition, legacy_plan, upstream)
    initial = merge_claim_evidence(decomposition, blocks, catalog, initial, index, scope, documents, authority, own_cases,
                                   ordinary_base_limit=TOP_FIVE if top_k is None else None)
    catalog["initial_evidence"] = [{key: value for key, value in row.items() if key != "path"} for row in initial]
    if progress is not None:
        progress("association", 0, 0)
    inventory = run_stage("F2.coverage", sha256(json_bytes([report["sha256"], blocks, authority["snapshot"]])).hexdigest(),
                          lambda: invoke_skill("F2", "coverage", report, blocks, authority["snapshot"]), after=("D6",))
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
