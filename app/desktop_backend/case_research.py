"""仅补查当前已授权争点内的公开候选，不改变文书核验和复核决定。"""
import os
import sys
from time import monotonic

from .files import RequestError
from .preparation import ROOT, check_current, inputs, cached, read_json
from .review_history import public_history_receipt
from .task_cost import paid_request


def lookup(workspace, history, request, job):
    harness = str(ROOT / "harness")
    if harness not in sys.path:
        sys.path.insert(0, harness)
    from evidence_harness.legal.legal_mcp import (LegalMCP, PKULAW_CASE_KEYWORD, _get, _link, _norm,
                                                  _search_rows, _case_parts, _plain)
    from evidence_harness.legal.legal_egress import LegalEgress
    from evidence_harness.runtime.plugins import meter_scope

    case_id, review = request["caseId"], request["review"]
    lookup = review["caseLookup"]
    number = lookup["number"]
    cancelled = job["cancelled"]
    if os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") != "1":
        raise RequestError("请先登录并确认法源网关。")
    _, _, _, index_key, document_key, policy, _, _ = inputs(workspace, request, cancelled)
    with workspace.lock():
        check_current(workspace, request, cancelled)
        snapshot = workspace.latest(case_id)["snapshot"]
        record = history.read(case_id, lookup["runId"])
        document, receipt = history.current_review(record, snapshot, require_projection=True)
        if (document["id"] != review["documentId"] or record["status"] != "COMPLETE"
                or policy["mode"] != "online" or snapshot.get("maxPoints") is None):
            raise RequestError("当前文书没有可补查的授权回执。")
        index = cached(workspace, case_id, "indexes", index_key)
        prepared = cached(workspace, case_id, "documents", document_key)
        if not index or not prepared or index[1]["generation"] != prepared[1]["generation"]:
            raise RequestError("文书准备版本已变化。")
        profile = read_json(prepared[0] / "review-profile.json")
        issue_id = lookup["issueId"]
        plan = profile.get("comparisons", {}).get(issue_id, {})
        if (issue_id not in LegalEgress.load(profile.get("legal_egress")).issue_case_search
                or plan.get("review_details") is not True):
            raise RequestError("当前争点没有候选详情查询授权。")
        matches = []
        for item in document["items"]:
            result = item.get("harnessResult") or {}
            old = next((row["result"] for row in record["receipt"]["items"]
                        if row["fragment_id"] == item["fragmentId"]), None)
            if public_history_receipt(result) != old:
                raise RequestError("当前片段与历史回执不一致。")
            for issue in result.get("review", {}).get("issues", []):
                comparison = issue.get("case_comparison") or {}
                if issue.get("issue_id") != issue_id or comparison.get("issue_id") != issue_id:
                    continue
                for direction in comparison.get("directions", {}).values():
                    for row in direction.get("candidates", [])[:1]:
                        if row.get("case_number") == number and row.get("provider") == "pkulaw":
                            matches.append(row)
        if len(matches) != 1 or not matches[0].get("court") or number in profile.get("case_file_citations", {}):
            raise RequestError("只能补查已授权的公开首件候选。")
        court = matches[0]["court"]

    def fetch(provider, conn):
        body = conn.tool("search_cases_by_keyword", {"case_number": number, "page_size": 3})
        rows = [row for row in _search_rows(body, provider, "case")
                if _norm(_get(row, "case_number", "caseNumber", "ah")) == _norm(number)
                and _norm(_get(row, "court", "court_name", "courtName", "courthouse_name")) == _norm(court)]
        if len(rows) != 1:
            return "CASE_IDENTITY_UNCONFIRMED", []
        row = rows[0]
        parts = _case_parts(row)
        return "LOCATED", [{"number": number, "court": court, "url": _link(row), "version": _get(row, "gid"),
                           "reasoning": parts.get("reasoning", {}).get("text", "")[:12000],
                           "disposition": parts.get("disposition", {}).get("text", "")[:4000],
                           "truncated": bool(_get(row, "truncation_note")),
                           "text": _plain(_get(row, "full_text", "full_content", "document_content", "body"))[:120000]}]

    provider = LegalMCP()
    with meter_scope(paid_request):
        state, records = provider._attempt("pkulaw", PKULAW_CASE_KEYWORD, monotonic() + 50, fetch)
    with workspace.lock():
        check_current(workspace, request, cancelled)
    if state != "LOCATED":
        raise RequestError("候选补查未完成（" + state + "），请核对任务账务。")
    return {**records[0], "runId": job["run_id"]}
