from dataclasses import asdict, dataclass

from evidence_harness.core.contracts import TOP_K, get_array, get_object, require
from .http import post_json


@dataclass(frozen=True)
class IndexBinding:
    case_id: str
    snapshot_id: str
    index_generation: str | None

    def validate_scope(self, response):
        actual = get_object(response.get("scope"), "UNVERIFIED_INDEX_PROVENANCE")
        require(actual == asdict(self), "INDEX_PROVENANCE_MISMATCH")

    def validate_result(self, row, catalog):
        row = get_object(row, "INVALID_SEARCH_RESULT")
        require(row.get("case_id") == self.case_id, "SEARCH_CASE_SCOPE_MISMATCH")
        path = row.get("path")
        doc = catalog.by_path.get(path) if isinstance(path, str) else None
        require(doc is not None and row.get("document_id") == doc.document_id, "UNAUTHORIZED_SEARCH_RESULT")
        require(row.get("document_version") == doc.document_version, "SEARCH_DOCUMENT_VERSION_MISMATCH")


class LocalSearch:
    def __init__(self, settings, transport=post_json, *, binding=None):
        self.endpoint = settings.retrieval
        self.catalog = settings.catalog
        self.transport = transport
        self.binding = binding

    def search(self, query, timeout):
        if self.binding is not None:
            require(bool(self.binding.index_generation), "INDEX_PROVENANCE_REQUIRED")
        # 相邻引语和截断的引号不是检索语法。只清理无效的查询，保留原文与引证坐标。
        normalized = query.replace("“", '"').replace("”", '"')
        if normalized.count('"') % 2 or '""' in normalized:
            query = normalized.replace('"', ' ').strip()
            require(bool(query), "INVALID_SEARCH_REQUEST")
        response = self.transport(self.endpoint, {"query": query, "top_k": TOP_K}, timeout, local=True)
        if self.binding is not None:
            self.binding.validate_scope(response)
        rows = get_array(response.get("results"), "INVALID_SEARCH_RESPONSE", TOP_K)
        if self.binding is not None:
            for row in rows:
                self.binding.validate_result(row, self.catalog)
        return [self.catalog.retrieved(row) for row in rows]
