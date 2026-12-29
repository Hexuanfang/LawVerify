"""从当前索引原文和来源证明回查已有核验回包引用。"""

import json

from retrieval.doclingrag.evidence_v2 import candidate_structure
from retrieval.doclingrag.index import STRUCTURED_INDEX_VERSION, open_index
from retrieval.doclingrag.provenance import index_scope
from retrieval.doclingrag.rag import citation_rows

from importlib import import_module

_search = import_module("...harness-evidence-retrieval.scripts.index_search", __package__)
MAX_FRAGMENT, candidate = _search.MAX_FRAGMENT, _search.candidate


def receipt_references(receipt):
    for row in receipt.get("case_review", {}).get("calculations", []):
        yield from row.get("references", [])
    for row in receipt["items"]:
        result = row["result"]
        for claim in result.get("evidence", {}).get("claims", []):
            yield from claim.get("references", [])
        review = result.get("review", {})
        for check in review.get("checks", []):
            for source in check.get("sources", []):
                yield from source.get("references", [])
        for name in ("first_instance", "appeal_comparison", "arbitration"):
            for check in review.get(name, {}).get("checks", []):
                yield from check.get("references", [])


def current_sources(index, scope, references):
    """仅读取本轮引用指向的位置，证据身份由实际索引内容重新计算。"""
    locations = set()
    with open_index(index) as db:
        db.execute("BEGIN")
        if index_scope(db) != scope:
            raise ValueError("来源索引代次与本轮核验不符。")
        documents = {row["path"]: dict(row) for row in db.execute(
            "SELECT path, document_id, document_version, sha256 FROM index_documents")}
        by_id = {row["document_id"]: row for row in documents.values()}
        for reference in references:
            if not isinstance(reference, dict):
                continue
            doc_id = reference.get("document_id")
            locator = reference.get("locator")
            if not isinstance(doc_id, str) or not isinstance(locator, dict):
                continue
            document = by_id.get(doc_id)
            location = locator.get("location")
            if (document is not None and document["document_version"] == reference.get("document_version")
                    and isinstance(location, dict) and isinstance(location.get("position"), str)):
                locations.add((document["path"], location["position"]))
        structured = db.execute("PRAGMA user_version").fetchone()[0] == STRUCTURED_INDEX_VERSION
        found = {}
        for path, position in sorted(locations):
            document = documents[path]
            for row in citation_rows(db, path, position):
                if not row["body"] or len(row["body"]) > MAX_FRAGMENT:
                    continue
                value = candidate({"case_id": scope["case_id"], "path": path,
                                   "document_id": document["document_id"], "document_version": document["document_version"],
                                   "text": row["body"], "location": {"position": row["position"], "pages": json.loads(row["pages"])}},
                                  documents, scope["case_id"])
                structure = candidate_structure(db, row["id"], row["body"]) if structured and row["id"] is not None else {}
                key = value["evidence_id"]
                if key in found and found[key]["structure"] != structure:
                    # 相同证据身份的不同结构记录仅保留已确认的原文。
                    found[key]["structure"] = {}
                else:
                    found[key] = {"evidence": value, "structure": structure}
    return found
