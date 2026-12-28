"""把本地索引回查与 Harness 的全案编排连接在托管入口。"""

import sqlite3
import re

from retrieval.doclingrag.index import open_index

from evidence_harness.core.contracts import HarnessError
from evidence_harness.runtime.skill_runtime import skill_run
from evidence_harness.verification.case_review import aggregate_case, fingerprint
from evidence_harness.verification.case_rules import review_case_rules
from evidence_harness.verification.review_services import ReviewServices

from .case_sources import current_sources, receipt_references


def exact_payment_clauses(index, authority, evidence):
    """只核对可完整回读的独立付款条款。含其他条款的合同仍交由人工判断。"""
    clauses = {}
    with open_index(index) as db:
        for key, item in evidence.items():
            material = authority.materials.get(item.document.document_id)
            if not material or material.kind not in {"合同", "买卖合同"}:
                continue
            if not re.fullmatch(r"被告[\u4e00-\u9fffA-Za-z0-9·（）()]{1,80}支付货款[1-9]\d{0,15}(?:\.\d{1,2})?元", item.text):
                continue
            rows = db.execute("""SELECT e.position,e.body FROM evidence e JOIN index_documents d ON e.source=d.path
                               WHERE d.document_id=? AND d.document_version=? ORDER BY e.id LIMIT 3""",
                              (item.document.document_id, item.document.document_version)).fetchall()
            if (len(rows) == 2 and rows[0][0] == "#/texts/0" and rows[0][1] in {"合同", "买卖合同"}
                    and tuple(rows[1]) == ("#/texts/1", item.text)
                    and item.locator["location"]["position"] == rows[1][0]):
                clauses[key] = rows[0][1]
    return clauses


def unavailable_case_review(receipt, reason, profile=None):
    return {"schema_version": 1, "status": "PARTIAL", "snapshot": receipt["snapshot"], "scope": receipt["scope"],
            "profile_sha256": fingerprint(profile) if profile is not None else None, "statements": [], "facts": [],
            "events": [], "conflicts": [], "limitations": [{"reason": reason}]}


@skill_run
def review_case(work, authority, catalog, profile, mapping, spans, receipt, draft, legal_results=None, *, sources=None):
    evidence, structures = {}, {}
    try:
        found = sources if sources is not None else current_sources(work / "index.sqlite", receipt["scope"], receipt_references(receipt))
        for key, source in found.items():
            raw = source["evidence"]
            item = catalog.retrieved(raw | {"location": raw["locator"]["location"]})
            if item.evidence_id == key:
                evidence[key] = item
                structures[key] = source["structure"]
    except (OSError, ValueError, KeyError, sqlite3.Error, HarnessError):
        return unavailable_case_review(receipt, "CASE_SOURCE_INDEX_UNAVAILABLE", profile)
    try:
        context = ReviewServices(authority, catalog, profile)
        # 历史关联目录可能没有显式坐标，仍须唯一且能逐字回切。
        valid_spans = dict(spans)
        for row in receipt["items"]:
            fragment, text = row["fragment_id"], row["text"]
            if fragment not in valid_spans and text:
                start = authority.text.find(text)
                if start >= 0 and authority.text.find(text, start + 1) == -1:
                    valid_spans[fragment] = {"start": start, "end": start + len(text)}
        # 全案旧草案展示以单锚点为单位。D7 多锚点事项由实际批准检查和 claim_review 统一承载。
        case_draft = draft
        if draft and draft.get("decomposition"):
            case_draft = {**draft, "candidates": [row for row in draft["candidates"] if len(row["anchors"]) == 1]}
        clauses = exact_payment_clauses(work / "index.sqlite", authority, evidence)
        report, checks = aggregate_case(context, receipt, mapping, valid_spans, evidence, structures, case_draft,
                                        payment_clauses=clauses)
        return review_case_rules(context, report, checks, evidence, receipt["procedure"], legal_results)
    except (HarnessError, ValueError, KeyError, TypeError) as error:
        report = unavailable_case_review(receipt, error.code if isinstance(error, HarnessError) else "CASE_REVIEW_INVALID", profile)
        report["status"] = "INVALID"
        return report
