"""检索证据身份、索引回查、普通候选复用和结构化优先检索。"""
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256

from retrieval.doclingrag.http_search import search_document_index, search_document_batch
from retrieval.doclingrag.index import open_index
from retrieval.doclingrag.provenance import index_scope
from retrieval.doclingrag.rag import citation_rows

MAX_FRAGMENT = 4000
MAX_CATALOG = 500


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


def retrieve_candidates(blocks, index, scope, documents, workers, top_k, models, progress, model_threads, *, model_cache=None, single=search_document_index, batch_search=search_document_batch):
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
            found = single(index, query, top_k, models)
        except (OSError, ValueError, sqlite3.Error):
            return None
        return convert(found)

    batch = None
    if queries and models.get("encoder") is not None and models.get("reranker") is not None:
        try:
            batch = batch_search(index, list(queries), top_k, models, progress=progress)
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


def payment_candidates(blocks, index, scope, documents, materials):
    """仅在全库可逐行判明且交易编号唯一时，以原件直接定位完整单笔交易。"""
    from harness.evidence_harness.core.payment_records import payment_record

    if not blocks or not materials or any(row["kind"] not in {"银行回单", "银行流水", "货款分配流水"}
                                          for row in materials):
        return None
    queries = {block["text"]: payment_record(block["text"]) for block in blocks}
    if not all(queries.values()):
        return None
    records = {}
    paths = set()
    with open_index(index) as db:
        db.execute("BEGIN")
        if index_scope(db) != scope:
            raise ValueError("检索时索引代次已变化，请重新关联。")
        for row in citation_rows(db):
            record = payment_record(row["body"])
            if not record or record.identity[4] in records or len(records) >= MAX_CATALOG:
                return None
            paths.add(row["source"])
            records[record.identity[4]] = (record, row)
    if paths != documents.keys():
        return None
    result = {}
    for text, query in queries.items():
        match = records.get(query.identity[4])
        if not match or match[0].identity != query.identity or match[0].amount != query.amount:
            return None
        row = match[1]
        document = documents[row["source"]]
        result[text] = [candidate({"case_id": scope["case_id"], "path": row["source"],
                                   "document_id": document["document_id"], "document_version": document["document_version"],
                                   "text": row["body"], "location": {"position": row["position"], "pages": json.loads(row["pages"])}},
                                  documents, scope["case_id"])]
    return result
