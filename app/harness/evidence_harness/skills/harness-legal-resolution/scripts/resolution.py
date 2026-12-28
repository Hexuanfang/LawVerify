"""已授权法源的查询、版本识别和同轮复用。"""
from ....core.contracts import HarnessError, require
from ....legal.legal_mcp import LegalMCP, same_provision_address
from ....runtime.skill_runtime import invoke_skill


EGRESS_DENIED = "MCP_EGRESS_NOT_AUTHORIZED"


def reusable_pinned_statute(value, revision):
    if value is None or revision is None:
        return False
    attempts, records = value
    return (attempts == [{"provider": "yuandian", "status": "LOCATED"}] and len(records) == 1
            and records[0].get("_reusable_pinned_revision") == revision and records[0].get("version") == revision)


def unpinned_article_key(args):
    name, provision, revision, event = args
    return (name, provision, None, event) if revision is not None and event is not None else None


def reusable_article(futures, args):
    original_key = unpinned_article_key(args)
    original = futures.get(("statute", original_key)) if original_key is not None else None
    if original is None:
        return None
    try:
        value = original.result()
    except HarnessError:
        return None
    return original if reusable_pinned_statute(value, args[2]) else None


def require_source_permission(review, operation, args, issue_id=None):
    """在查询和读取共享回包前检查当前案卷授权及具体争点。"""
    if not isinstance(review.legal_sources, LegalMCP):
        return
    egress = review.egress
    if operation == "statute":
        require(egress.statutes, EGRESS_DENIED)
        return
    if issue_id is None:
        if operation == "search_cases":
            from ....legal.legal_references import GUIDING_CASE

            require(egress.guiding_cases and GUIDING_CASE.fullmatch(args[0]), EGRESS_DENIED)
        else:
            require(operation == "case" and args[0] in egress.external_case_numbers, EGRESS_DENIED)
        return
    require(issue_id in egress.issue_case_search, EGRESS_DENIED)
    if operation == "search_cases":
        plan = (review.profile_section("comparisons") or {}).get(issue_id) or {}
        require(args[0] in plan.get("public_queries", {}).values(), EGRESS_DENIED)
        return
    from ....legal.legal_egress import identity_text

    require(operation in {"case", "case_from_yuandian_hit", "case_from_pkulaw_candidate",
                          "case_from_pkulaw_revision"}, EGRESS_DENIED)
    if (issue_id, operation, args) in review.issue_detail_requests:
        plan = (review.profile_section("comparisons") or {}).get(issue_id) or {}
        require(plan.get("review_details") is True, EGRESS_DENIED)
        return
    annotations = review.profile_section("case_annotations") or {}
    entry = next((value for number, value in annotations.items() if identity_text(number) == args[0]), {})
    approved = entry.get("issues", {}).get(issue_id) or {}
    require(args[1:4] == (approved.get("court"), approved.get("version"), "reasoning"), EGRESS_DENIED)


def resolve_citation_source(review, operation, args, source_task):
    """独立入口沿用调用者提供的法源，受管入口校验本轮授权后共享查询。"""
    provider = review.legal_sources
    if source_task is not None:
        require_source_permission(review, operation, args)
        return source_task.result()
    if not isinstance(provider, LegalMCP) or getattr(review, "case_legal_results", None) is None:
        return getattr(provider, operation)(*args)
    return resolve_source(review, operation, args, provider.timeout)


def resolve_source(review, operation, args, remaining, *, issue_id=None):
    """F8 统一法源入口。只复用同一受管文书内的完整权威记录，专业比较仍由各 Skill 完成。"""
    require(remaining > 0, "RUN_DEADLINE")
    return invoke_skill("F8", "resolve", review, operation, args, remaining, issue_id=issue_id)


def _resolve_source(review, operation, args, remaining, *, issue_id=None):
    provider = review.legal_sources
    require_source_permission(review, operation, args, issue_id)
    if not isinstance(provider, LegalMCP):
        return getattr(provider, operation)(*args, timeout=remaining)
    results = getattr(review, "case_legal_results", None)
    if operation == "statute" and results is not None:
        key = (args, provider.credential_signature())
        cached = results.read_statute_source(key)
        if cached is not None:
            return cached
        value = provider.lookup(review.legal_query_scope, operation, args, timeout=remaining)
        if len(value[1]) == 1 and same_provision_address(value[1][0].get("locator"), args[1]):
            results.remember_statute_source(key, value)
        return value
    return provider.lookup(review.legal_query_scope, operation, args, timeout=remaining)
