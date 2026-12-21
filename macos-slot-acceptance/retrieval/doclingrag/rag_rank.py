"""正式文书普通 RAG 排序，使用冻结候选及原文事实支持。"""

import json
import math
from concurrent.futures import ThreadPoolExecutor
from threading import local

import numpy as np

from . import index
from .rag_features import build_item, chargrams, corpus_weights, literal_tokens
from .rag_support import SupportCorpus, query_facts
from .rag_semantic_support import contextual_support, support_matrices, support_scores
from .rag_priority import allocate_top_five
from .rag_counter_priority import allocate_counter_topics
from .rag_event_priority import allocate_extended
from .rag_allocation import (
    group_mass, needed_slots, support_swaps,
    replace_unbound, structural_guard,
)

# 最新冻结实验的检索、向量、词项、字面值、MiniLM、来源六项权重。
# 所有案卷统一使用这一组参数。
RANK_WEIGHTS = (
    0.7468932344720225, 0.7706825374421055, 0.9991163902798187,
    1.2884560433686163, 0.8255823390131015, 1.4005789264483721,
)
PRIMARY_RERANK_DEPTH = 40
SECONDARY_RERANK_DEPTH = 20


def prepare_views(candidate, rows, pairs, *, secondary_depth=SECONDARY_RERANK_DEPTH):
    allowed = set(candidate["parent"])
    views = []
    seen = set()
    for part_no, part in enumerate(candidate["parts"]):
        for view_no, (view, order) in enumerate(zip(part["views"], part["view_rrf"], strict=True)):
            query = view["text"]
            if (part_no, query) in seen:
                continue
            seen.add((part_no, query))
            entries = []
            # 整个子段保留原有评分深度，分句视角只压缩 MiniLM 评分预算。
            # 双路候选、原文回填和后续逐事实分配仍覆盖完整候选池。
            depth = PRIMARY_RERANK_DEPTH if view_no == 0 else secondary_depth
            for rank, key in enumerate(order[:depth], 1):
                if key in allowed:
                    pair = (query, rows[str(key)]["context"])
                    pairs[pair] = None
                    entries.append({"candidate": key, "rank": rank, "pair": pair})
            views.append({"part": part_no, "text": query, "entries": entries})
    return {"views": views}


def score_pairs(ranker, pairs, progress=None, *, parallel=False):
    ordered = sorted(pairs, key=lambda pair: len(pair[0]) + len(pair[1]))
    cache = getattr(ranker, "batch_cache", None)
    batches = []
    done = 0
    for start in range(0, len(ordered), 8):
        batch = ordered[start:start + 8]
        key = cache.key(ranker, batch) if cache is not None else None
        values = cache.read(key, len(batch)) if cache is not None else None
        if values is None:
            batches.append((batch, key))
        else:
            pairs.update(zip(batch, values, strict=True))
            done += len(batch)
    if progress is not None:
        progress("rerank_pairs", done, len(ordered))
    if not batches:
        return

    def score(model, batch):
        result, _ = model.run(batch)
        values = result.reshape(-1).tolist()
        if len(values) != len(batch) or not all(map(math.isfinite, values)):
            raise ValueError("重排模型分数异常。")
        return values

    def collect(results):
        nonlocal done
        for (batch, key), values in zip(batches, results, strict=True):
            if cache is not None:
                cache.write(key, values)
            pairs.update(zip(batch, values, strict=True))
            done += len(batch)
            if progress is not None:
                progress("rerank_pairs", done, len(ordered))

    workers = getattr(ranker, "batch_workers", 1) if parallel and len(ordered) >= 256 else 1
    if workers == 1:
        collect(score(ranker, batch) for batch, _ in batches)
        return

    from .neural import Reranker

    state = local()

    def score_independent(batch):
        if not hasattr(state, "model"):
            state.model = Reranker(ranker.directory, threads=ranker.threads)
        return score(state.model, batch)

    # INT8 分数受批次内输入影响，保持原有每批输入及顺序，只并行执行独立批次。
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        collect(pool.map(score_independent, (batch for batch, _ in batches)))
    finally:
        pool.shutdown(cancel_futures=True)


def allocate(keys, features, facts, raw, semantic, token, mass, spans, texts, tables, *, query="", sources=None):
    """输出完整排序，在已有多事实候选基础上分配实际前五条引文。"""
    scores = features @ np.asarray(RANK_WEIGHTS)
    order = sorted(range(len(keys)), key=lambda n: (-scores[n], keys[n]))
    if len(order) <= 5:
        return [keys[n] for n in order]
    anchors = np.asarray([fact["kind"] == "anchor" for fact in facts])
    semantic_support, blended = support_matrices(raw, anchors, semantic, token)
    joint = contextual_support(raw, blended, facts, spans, anchors)
    weights = group_mass(mass, anchors, [fact["text"] for fact in facts])
    if len(order) > 10:
        initial = order[:10]
        prior = np.zeros(len(keys))
        prior[order] = 1 / np.sqrt(np.arange(1, len(keys) + 1))
        protected = 10 - max(2, needed_slots(semantic_support, anchors, initial))
        density = support_swaps(semantic_support, mass, initial, prior, protected)
        presence = support_swaps(semantic_support, mass, density, prior, protected, anchors)
        token_selection = support_swaps(blended, mass, presence, prior, protected, anchors)
        guard = structural_guard(blended, joint, anchors, facts, texts, tables)
        chosen = replace_unbound(blended, joint, weights, token_selection, prior, protected, anchors, guard)
        order = chosen + [n for n in order if n not in chosen]
    if query:
        relevance = scores/sum(RANK_WEIGHTS)
        order = allocate_top_five(query, order, relevance, facts, raw, blended, joint, weights, anchors, texts)
        order = allocate_counter_topics(query, order, relevance, raw, joint, anchors, weights, texts, sources)
        if sources is not None:
            order = allocate_extended(query, order, relevance, facts, raw, blended, joint, weights, anchors, texts, sources)
    return [keys[n] for n in order]


def load_corpus(db, projected):
    sql = ("SELECT id, source, pages, position, quote AS context FROM rag_fragment ORDER BY id"
           if projected else "SELECT id, source, pages, position, body AS context FROM evidence ORDER BY id")
    rows = {str(row["id"]): {**dict(row), "pages": json.loads(row["pages"])} for row in db.execute(sql)}
    table = "rag_vector" if projected else "e5_vector"
    vectors = {key: np.frombuffer(vector, dtype="<f4") for key, vector in db.execute(f"SELECT id,vector FROM {table}")}
    return {"rows": rows}, vectors


def rank_candidates(corpus, vectors, queries, encoder, reranker, *, progress=None):
    """同一文书统一计算局部证据词元统计。候选只从已合并的原段池产生。"""
    rows = corpus["rows"]
    terms = {int(k): set(index._tokens(row["context"], index_single_han=True)) for k, row in rows.items()}
    literals = {int(k): literal_tokens(row["context"]) for k, row in rows.items()}
    grams = {int(k): chargrams(row["context"]) for k, row in rows.items()}
    term_weights, literal_weights, gram_weights = map(corpus_weights, (terms, literals, grams))
    work, pairs = {}, {}
    for query, candidate in queries.items():
        if candidate["parent"]:
            work[query] = prepare_views(candidate, rows, pairs)
    if not work:
        return {query: [] for query in queries}
    score_pairs(reranker, pairs, progress, parallel=len(work) > 1)
    support = SupportCorpus(corpus)
    records = []
    if progress is not None:
        progress("rank_features", 0, len(work))
    for number, (query, prepared) in enumerate(work.items(), 1):
        keys, features = build_item(
            query, queries[query], prepared, corpus, vectors, encoder,
            terms, term_weights, literals, literal_weights, grams, gram_weights, pairs,
        )
        facts = query_facts(query)
        raw, locations = support.matrix(facts, keys)
        spans = [[support.passage(key)[n][0] for n in selected]
                 for key, selected in zip(keys, locations, strict=True)]
        records.append({"query": query, "keys": keys, "features": features, "facts": facts,
                        "raw": raw, "mass": support.weights(facts), "spans": spans})
        if progress is not None:
            progress("rank_features", number, len(work))
    result = {query: [] for query in queries}
    if progress is not None:
        progress("semantic_support", 0, len(records))
    for number, (record, (semantic, token)) in enumerate(zip(records, support_scores(records, encoder), strict=True), 1):
        keys = record["keys"]
        texts = [rows[str(k)]["context"] for k in keys]
        tables = ["#/tables/" in rows[str(k)]["position"] for k in keys]
        sources = [rows[str(k)]["source"] for k in keys]
        result[record["query"]] = allocate(
            keys, record["features"], record["facts"], record["raw"],
            semantic, token, record["mass"], record["spans"], texts, tables, query=record["query"], sources=sources,
        )
        if progress is not None:
            progress("semantic_support", number, len(records))
    return result
