"""结构化索引内部的文书证据检索投影和原文候选池。"""

from itertools import zip_longest
from functools import lru_cache
import heapq
import json

from .index import Evidence, SearchResult, _STOP, _tokens, normalize
from .neural import fuse, rerank
from .rag_chunks import context_views, material_fragments, raw_views, spans, visible_context
from .source_relevance import disallowed_sources


RECALL_DEPTH = 120
LOW_BUDGET = 40
HIGH_BUDGET = 80


class _DocumentQueryEncoder:
    """单次检索内只复用完全相同的有序 E5 查询批次。"""

    def __init__(self, encoder):
        self._encoder = encoder
        self._cached_encode = lru_cache(maxsize=1024)(
            lambda texts: encoder.encode(list(texts), query=True))

    def __getattr__(self, name):
        return getattr(self._encoder, name)

    def encode(self, texts, *, query=False):
        # 保留 INT8 每批序列及填充，不能将不同批次拆成单条后拼接。
        if query and 0 < len(texts) <= 32:
            return self._cached_encode(tuple(texts))
        return self._encoder.encode(texts, query=query)


_SCHEMA = """
CREATE TABLE rag_fragment (
    id INTEGER PRIMARY KEY, source TEXT NOT NULL, pages TEXT NOT NULL,
    position TEXT NOT NULL, body TEXT NOT NULL, quote_position TEXT NOT NULL,
    quote TEXT NOT NULL, members TEXT NOT NULL, quote_members TEXT NOT NULL
);
CREATE INDEX rag_quote_position ON rag_fragment(source, quote_position);
CREATE VIRTUAL TABLE rag_terms USING fts5(
    body, context, tokenize="unicode61 remove_diacritics 0 tokenchars '-._/'"
);
CREATE TABLE rag_vector (id INTEGER PRIMARY KEY, vector BLOB NOT NULL);
CREATE TABLE rag_meta (fingerprint TEXT NOT NULL);
"""


def available(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rag_meta'").fetchone())


def _native_rows(db):
    query = db.execute("""SELECT e.id,e.source,e.position,e.pages,e.body,r.kind,r.record_key,r.title,
                                 t.body AS body_terms,t.context AS context_terms
                          FROM evidence e JOIN evidence_record r ON r.evidence_id=e.id
                          JOIN terms t ON t.rowid=e.id ORDER BY e.id""")
    columns = [column[0] for column in query.description]
    rows = [dict(zip(columns, row, strict=True)) for row in query]
    for row in rows:
        row["pages"] = tuple(json.loads(row["pages"]))
        if row["kind"] == "prose" and "#/tables/" in row["position"] and "\t" in row["body"]:
            row["kind"] = "table"
    return rows


def build_projection(db, encoder, *, progress=None):
    """从已入库原始证据派生内部检索索引，不替换原始行和结构化字段。"""
    if progress is not None:
        progress("index_projection", 0, 0)
    rows = _native_rows(db)
    original = {row["body"]: row["id"] for row in reversed(rows)}
    views, paragraphs = context_views(rows)
    last = max((row["id"] for row in rows), default=0)
    pending = []
    db.executescript(_SCHEMA)
    for fragment, offsets in material_fragments(rows):
        quote = visible_context(fragment, offsets, views, paragraphs)
        key = fragment["id"]
        if key is None:
            last += 1
            key = last
            body_terms = " ".join(_tokens(fragment["body"], index_single_han=True))
            context_terms = " ".join(_tokens(fragment["title"], index_single_han=True))
        else:
            body_terms, context_terms = fragment["body_terms"], fragment["context_terms"]
        db.execute("INSERT INTO rag_fragment VALUES (?,?,?,?,?,?,?,?,?)", (
            key, fragment["source"], json.dumps(fragment["pages"]), fragment["position"], fragment["body"],
            quote["position"], quote["body"], json.dumps(offsets), json.dumps(quote["ids"]),
        ))
        db.execute("INSERT INTO rag_terms(rowid,body,context) VALUES (?,?,?)", (key, body_terms, context_terms))
        native_id = fragment["id"] if fragment["id"] is not None else original.get(fragment["body"])
        if native_id is not None:
            db.execute("INSERT INTO rag_vector SELECT ?,vector FROM e5_vector WHERE id=?", (key, native_id))
        else:
            pending.append((key, fragment["body"]))
    if db.execute("SELECT fingerprint FROM e5_meta").fetchone()[0] != encoder.fingerprint:
        raise ValueError("检索投影与原始索引的模型指纹不符。")
    if progress is not None:
        progress("index_projection_vectors", 0, len(pending))
    for start in range(0, len(pending), 16):
        batch = pending[start:start+16]
        vectors = encoder.encode([text for _, text in batch])
        db.executemany("INSERT INTO rag_vector VALUES (?,?)", ((key, vector.tobytes()) for (key, _), vector in zip(batch, vectors, strict=True)))
        if progress is not None:
            progress("index_projection_vectors", start + len(batch), len(pending))
    counts = [db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in ("rag_fragment", "rag_terms", "rag_vector")]
    if len(set(counts)) != 1:
        raise ValueError("文书检索投影的原文、词项及向量数量不一致。")
    db.execute("INSERT INTO rag_meta VALUES (?)", (encoder.fingerprint,))
    return counts[0]


def _merge(orders):
    return list(dict.fromkeys(key for group in zip_longest(*orders) for key in group if key is not None))


def _lexical(db, text, source, projected, excluded=()):
    words = sorted(set(_tokens(text)) - _STOP)
    if not words:
        return []
    expression = " OR ".join(f'"{word}"' for word in words)
    terms, fragments = ("rag_terms", "rag_fragment") if projected else ("terms", "evidence")
    sql = f"SELECT t.rowid FROM {terms} t JOIN {fragments} f ON f.id=t.rowid WHERE {terms} MATCH ?"
    args = [expression]
    if source is not None:
        sql += " AND f.source=?"
        args.append(source)
    if excluded:
        sql += " AND f.source NOT IN (" + ",".join("?" for _ in excluded) + ")"
        args.extend(excluded)
    sql += f" ORDER BY bm25({terms},1.0,0.35),t.rowid LIMIT ?"
    return [row[0] for row in db.execute(sql, (*args, RECALL_DEPTH))]


def _dense(db, encoder, text, source, projected, excluded=()):
    if encoder is None:
        return []
    import numpy as np

    vector = encoder.encode([text], query=True)[0]
    vectors, fragments = ("rag_vector", "rag_fragment") if projected else ("e5_vector", "evidence")
    sql = f"SELECT v.id,v.vector FROM {vectors} v JOIN {fragments} f ON f.id=v.id WHERE 1=1"
    args = []
    if source is not None:
        sql += " AND f.source=?"
        args.append(source)
    if excluded:
        sql += " AND f.source NOT IN (" + ",".join("?" for _ in excluded) + ")"
        args.extend(excluded)
    cursor = db.execute(sql, args)
    best = []
    while rows := cursor.fetchmany(256):
        matrix = np.frombuffer(b"".join(row[1] for row in rows), dtype="<f4").reshape(len(rows), -1)
        best = heapq.nlargest(RECALL_DEPTH, best + [(float(score), -row[0]) for score, row in zip(matrix @ vector, rows, strict=True)])
    return [-key for _, key in best]


def _budget(lexical, dense):
    left, right = set(lexical), set(dense)
    return LOW_BUDGET if left and right and 2*len(left & right) >= len(left | right) else HIGH_BUDGET


def _distinct(order, signatures):
    seen = set()
    result = []
    for key in order:
        signature = signatures[key]
        if signature not in seen:
            result.append(key)
            seen.add(signature)
    return result


def candidate_ids(db, query, encoder, source=None):
    """固定首次召回、RRF及原段合并，分别暴露每个阶段用于验收。"""
    projected = available(db)
    meta = "rag_meta" if projected else "e5_meta"
    if encoder is not None:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (meta,)).fetchone():
            raise ValueError("当前索引缺少 E5 向量，请用 build 重新建库。")
        if db.execute(f"SELECT fingerprint FROM {meta}").fetchone()[0] != encoder.fingerprint:
            raise ValueError("当前文书检索索引与E5模型指纹不符。")
    signature_sql = "SELECT id,source,pages,quote FROM rag_fragment" if projected else "SELECT id,source,pages,body FROM evidence"
    signatures = {row[0]: (row[1], row[2], row[3]) for row in db.execute(signature_sql)}
    cache = {}
    parts = []
    excluded = disallowed_sources(db, query, source)
    for left, right in spans(query):
        text = query[left:right]
        views = []
        for view in raw_views(text):
            if view not in cache:
                lexical = _lexical(db, view, source, projected, excluded)
                dense = _dense(db, encoder, view, source, projected, excluded)
                cache[view] = {"text": view, "bm25": lexical, "e5": dense}
            views.append(cache[view])
        lexical = _merge([view["bm25"] for view in views])
        dense = _merge([view["e5"] for view in views])
        merged = fuse(lexical, dense, len(set(lexical) | set(dense)))
        allowed = set(merged)
        selections = [_distinct(merged, signatures)[:HIGH_BUDGET]]
        view_orders = []
        for view in views:
            bm, e5 = view["bm25"], view["e5"]
            order = fuse(bm, e5, len(set(bm) | set(e5)))
            view_orders.append(order)
            selections.append(_distinct(order, signatures)[:_budget(bm, e5)])
        parts.append({"start": left, "end": right, "views": views, "bm25": lexical, "e5": dense,
                      "view_rrf": view_orders, "rrf": [key for key in _merge(selections) if key in allowed]})
    bm25 = _merge([part["bm25"] for part in parts])
    e5 = _merge([part["e5"] for part in parts])
    parent = _merge([part["rrf"] for part in parts])
    return {"parts": parts, "bm25": bm25, "e5": e5, "union": list(dict.fromkeys([*bm25, *e5])),
            "parent": parent, "dedup": _distinct(parent, signatures)}


def search_document(db, query, limit, source, encoder, reranker):
    return search_documents(db, [query], limit, source, encoder, reranker)[query]


def search_documents(db, queries, limit, source, encoder, reranker, *, progress=None):
    """复用同一文书的评分统计，返回各原段独立的候选与 Top-K。"""
    if encoder is not None:
        encoder = _DocumentQueryEncoder(encoder)
    if progress is not None:
        progress("recall_candidates", 0, len(queries))
    pools = {}
    for number, query in enumerate(queries, 1):
        if _tokens(query):
            pools[query] = candidate_ids(db, query, encoder, source)
        if progress is not None:
            progress("recall_candidates", number, len(queries))
    orders = {query: result["dedup"] for query, result in pools.items()}
    projected = available(db)
    if encoder is not None and reranker is not None and any(orders.values()):
        from .rag_rank import load_corpus, rank_candidates

        corpus, vectors = load_corpus(db, projected)
        orders = rank_candidates(corpus, vectors, pools, encoder, reranker, progress=progress)
    keys = list(dict.fromkeys(key for order in orders.values() for key in order))
    rows = {}
    select = ("SELECT id,source,pages,quote_position AS position,quote AS body FROM rag_fragment"
              if projected else "SELECT id,source,pages,position,body FROM evidence")
    for start in range(0, len(keys), 500):
        batch = keys[start:start+500]
        marks = ",".join("?" for _ in batch)
        for row in db.execute(f"{select} WHERE id IN ({marks})", batch):
            rows[row["id"]] = row
    results = {}
    for query in queries:
        ordered = [rows[key] for key in orders.get(query, ())]
        if encoder is None and reranker is not None and ordered:
            ordered = rerank(ordered, reranker, query)
        evidence = [Evidence(row["source"], row["position"], tuple(json.loads(row["pages"])), row["body"]) for row in ordered]
        results[query] = SearchResult(evidence, evidence[:limit])
    return results


def citation_rows(db, source=None, position=None):
    """只返回当前索引内可回查的原始行及固定的同页回填引文。"""
    conditions = []
    args = []
    if source is not None:
        conditions.append("source=?")
        args.append(source)
    if position is not None:
        conditions.append("position=?")
        args.append(position)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    seen = set()
    for row in db.execute("SELECT id,source,position,pages,body FROM evidence"+where+" ORDER BY id", args):
        identity=(row["source"],row["position"],row["pages"],row["body"])
        seen.add(identity)
        yield row
    if not available(db):
        return
    # 别名查询使相同位置的回填文本也可沿用既有证据身份算法。
    sql = "SELECT NULL AS id,source,quote_position AS position,pages,quote AS body FROM rag_fragment"+where.replace("position=?", "quote_position=?")+" ORDER BY rag_fragment.id"
    for row in db.execute(sql, args):
        identity=(row["source"],row["position"],row["pages"],row["body"])
        if identity not in seen:
            seen.add(identity)
            yield row
