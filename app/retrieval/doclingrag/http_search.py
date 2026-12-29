"""提供已授权 SQLite 索引的本机检索入口。"""

import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import sqlite3

from .index import DEFAULT_LIMIT, MAX_QUERY_LENGTH, STRUCTURED_INDEX_VERSION, open_index, search, search_document
from .provenance import index_scope, source_identity


MAX_REQUEST_BYTES = 8192


def search_index(index, query, limit, models):
    return _search_index(index, query, limit, models, search)


def search_document_index(index, query, limit, models):
    """文书关联使用的原文检索入口，返回相同的来源及定位结构。"""
    return _search_index(index, query, limit, models, search_document)


def search_document_batch(index, queries, limit, models, *, progress=None):
    """文书关联内部入口，同一索引读事务内计算原段排序。"""
    from .rag import search_documents

    if not 1 <= limit <= 20 or any(not query.strip() for query in queries):
        raise ValueError("文书检索输入或返回条数无效。")
    with open_index(index) as db:
        db.execute("BEGIN")
        scope = index_scope(db)
        if scope is None:
            raise ValueError("该索引没有案卷来源证明。")
        results = search_documents(db, queries, limit, None, models.get("encoder"), models.get("reranker"), progress=progress)
        return {query: _document_results(db, scope, result.matches) for query, result in results.items()}


def _search_index(index, query, limit, models, retrieve):
    with open_index(index) as db:
        db.execute("BEGIN")
        scope = index_scope(db)
        if scope is None:
            raise ValueError("该索引没有案卷来源证明。")
        matches = retrieve(db, query, limit, **models).matches
        return _document_results(db, scope, matches)


def _document_results(db, scope, matches):
    return {"scope": scope, "results": [
        {
            "case_id": scope["case_id"],
            **source_identity(db, row.source),
            "path": row.source,
            "text": row.text,
            "location": {"position": row.position, "pages": list(row.pages)},
        }
        for row in matches
    ]}


def create_server(index, token, port, *, models=None, preload=False):
    if not token.isascii() or not 24 <= len(token) <= 512 or any(not 33 <= ord(ch) <= 126 for ch in token):
        raise ValueError("LOCAL_SEARCH_TOKEN 须为至少 24 字符的可见 ASCII 令牌。")
    authorization = f"Bearer {token}".encode("ascii")
    index = index.resolve(strict=True)
    with open_index(index) as db:
        if index_scope(db) is None:
            raise ValueError("HTTP 服务需要用 --manifest 构建的索引。")
        structured = db.execute("PRAGMA user_version").fetchone()[0] == STRUCTURED_INDEX_VERSION
    if models is None:
        from .neural import bundled_models

        models = bundled_models(direct_query=True) if structured else bundled_models()
    if preload:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as pool:
            loading = [pool.submit(model.load) for model in models.values() if model is not None]
            for job in loading:
                job.result()

    class SearchHandler(BaseHTTPRequestHandler):
        timeout = 8

        def reply(self, code, value):
            content = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            if code == 401:
                self.send_header("WWW-Authenticate", "Bearer")
            self.end_headers()
            self.wfile.write(content)

        def discard_rejected_body(self):
            lengths = self.headers.get_all("Content-Length") or []
            if (len(lengths) != 1 or len(lengths[0]) > 10 or not lengths[0].isascii()
                    or not lengths[0].isdigit() or self.headers.get("Transfer-Encoding") is not None):
                return
            length = int(lengths[0])
            if length > MAX_REQUEST_BYTES:
                return
            # Windows 上直接关闭仍有请求体待读的连接，可能导致客户端收不到已发送的 401。
            try:
                self.connection.settimeout(0.25)
                self.rfile.read(length)
            except OSError:
                pass

        def do_POST(self):
            if self.path != "/search":
                return self.reply(404, {"error": "NOT_FOUND"})
            auth = self.headers.get_all("Authorization") or []
            if len(auth) != 1 or not hmac.compare_digest(auth[0].encode("latin1"), authorization):
                self.reply(401, {"error": "UNAUTHORIZED"})
                self.discard_rejected_body()
                return
            lengths = self.headers.get_all("Content-Length") or []
            if (len(lengths) != 1 or len(lengths[0]) > 10 or not lengths[0].isascii()
                    or not lengths[0].isdigit() or self.headers.get("Transfer-Encoding") is not None):
                return self.reply(400, {"error": "INVALID_CONTENT_LENGTH"})
            length = int(lengths[0])
            if length > MAX_REQUEST_BYTES:
                return self.reply(413, {"error": "REQUEST_TOO_LARGE"})
            if self.headers.get_content_type() != "application/json":
                return self.reply(415, {"error": "JSON_REQUIRED"})
            try:
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
            except TimeoutError:
                return self.reply(408, {"error": "REQUEST_TIMEOUT"})
            except (ValueError, RecursionError):
                return self.reply(400, {"error": "INVALID_JSON"})
            if not isinstance(payload, dict) or set(payload) - {"query", "top_k"}:
                return self.reply(400, {"error": "INVALID_SEARCH_REQUEST"})
            query, limit = payload.get("query"), payload.get("top_k", DEFAULT_LIMIT)
            if (not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_LENGTH
                    or type(limit) is not int or not 1 <= limit <= 20):
                return self.reply(400, {"error": "INVALID_SEARCH_REQUEST"})
            query = query.replace("“", '"').replace("”", '"')
            if query.count('"') % 2 or '""' in query:
                return self.reply(400, {"error": "INVALID_SEARCH_REQUEST"})
            try:
                result = search_index(index, query, limit, models)
            except (OSError, ValueError, sqlite3.Error):
                return self.reply(503, {"error": "INDEX_UNAVAILABLE"})
            return self.reply(200, result)

    return HTTPServer(("127.0.0.1", port), SearchHandler)
