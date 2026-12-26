"""按原始行和交易编号定位，重复及未解析同号记录均阻断唯一匹配。"""
from collections import defaultdict
import json
import re
from unicodedata import normalize

from ....core.payment_records import PAYMENT_SOURCE_KINDS, payment_record, payment_records
from retrieval.doclingrag.index import open_index
from retrieval.doclingrag.provenance import index_scope

from .index_search import candidate


def scan_payment_rows(index, scope, targets):
    """按交易号扫描本轮原始行。未解析的同号记录也必须计入竞争。"""
    numbers = {target.identity[4].casefold() for target in targets}
    records = defaultdict(list)
    with open_index(index) as db:
        db.execute("BEGIN")
        if index_scope(db) != scope:
            raise ValueError("核验索引已变化。")
        for row in db.execute("SELECT source,position,pages,body FROM evidence ORDER BY id"):
            tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9._/-]*", normalize("NFKC", row["body"]))
            for number in {token.casefold() for token in tokens} & numbers:
                records[number].append(row)
    return records


def unique_payment_row(target, records):
    rows = records[target.identity[4].casefold()]
    if len(rows) != 1:
        return None
    row = rows[0]
    body = row["body"]
    matches = list(payment_records(body, path=row["source"]))
    if (len(matches) == 1 and matches[0].identity == target.identity
            and body.strip() == body[slice(*matches[0].span)]):
        return row
    return None


def payment_retrieval(blocks, index, scope, documents, authority, identity):
    """仅对已完成独立复核的单笔事实，直接返回唯一可回查的原件。"""
    targets = {block["text"]: payment_record(block["text"]) for block in blocks}
    if not targets or not all(targets.values()):
        return {}
    from document_review.decomposition_association import ordinary_allowed, ordinary_guard

    banned, excluded = ordinary_guard(index, scope, documents, identity, authority, None)
    materials = {row["document_id"]: row for row in authority["materials"]}
    records = scan_payment_rows(index, scope, targets.values())
    result = {}
    for text, target in targets.items():
        row = unique_payment_row(target, records)
        if row is None:
            continue
        path = row["source"]
        doc = documents[path]
        material = materials[doc["document_id"]]
        if (material["kind"] not in PAYMENT_SOURCE_KINDS or material.get("subject") not in (None, "", target.identity[0])
                or any(material.get(key) for key in ("account", "channel", "matter"))):
            continue
        evidence = candidate({"case_id": scope["case_id"], "path": path, "document_id": doc["document_id"],
                              "document_version": doc["document_version"], "text": row["body"],
                              "location": {"position": row["position"], "pages": json.loads(row["pages"])}},
                             documents, scope["case_id"])
        if ordinary_allowed(evidence, banned, excluded):
            result[text] = [evidence]
    return result
