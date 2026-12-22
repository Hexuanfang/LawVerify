"""把本地索引回查与 Harness 的全案编排连接在托管入口。"""

import sqlite3

from evidence_harness.core.contracts import HarnessError
from evidence_harness.verification.case_review import aggregate_case, fingerprint
from evidence_harness.verification.case_rules import review_case_rules
from evidence_harness.verification.review_services import ReviewServices

from .case_sources import current_sources


def receipt_references(receipt):
    for row in receipt["items"]:
        result = row["result"]
        for claim in result.get("evidence", {}).get("claims", []):
            yield from claim.get("references", [])
        for check in result.get("review", {}).get("checks", []):
            for source in check.get("sources", []):
                yield from source.get("references", [])


def unavailable_case_review(receipt, reason, profile=None):
    return {"schema_version": 1, "status": "PARTIAL", "snapshot": receipt["snapshot"], "scope": receipt["scope"],
            "profile_sha256": fingerprint(profile) if profile is not None else None, "statements": [], "facts": [],
            "events": [], "conflicts": [], "limitations": [{"reason": reason}]}


def review_case(work, authority, catalog, profile, mapping, spans, receipt, draft, legal_results=None):
    evidence, structures = {}, {}
    try:
        found = current_sources(work / "index.sqlite", receipt["scope"], receipt_references(receipt))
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
        report, checks = aggregate_case(context, receipt, mapping, valid_spans, evidence, structures, case_draft)
        return review_case_rules(context, report, checks, evidence, receipt["procedure"], legal_results)
    except (HarnessError, ValueError, KeyError, TypeError) as error:
        report = unavailable_case_review(receipt, error.code if isinstance(error, HarnessError) else "CASE_REVIEW_INVALID", profile)
        report["status"] = "INVALID"
        return report
