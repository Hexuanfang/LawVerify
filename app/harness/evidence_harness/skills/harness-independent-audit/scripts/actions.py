"""从索引独立回查核验使用的原件。"""


def audit(index, scope, references):
    from . import case_sources
    return case_sources.current_sources(index, scope, references)


def claims(plan, receipt, mapping, index, authority, *, sources=None):
    from .claim_results import build_claim_review
    return build_claim_review(plan, receipt, mapping, index, authority, sources=sources)


def verify(authority, evidence, reference):
    from .case_validation import verify_reference
    return verify_reference(authority, evidence, reference)


def ledger(plan, receipt, mapping, index, authority, *, sources=None, completion=None):
    """独立核对账本，按主张或缺失原文范围生成定向重核项。"""
    from .recheck import targeted_recheck
    from .claim_results import build_claim_review
    review = build_claim_review(plan, receipt, mapping, index, authority, sources=sources, completion=completion)
    tasks = targeted_recheck(review, receipt)
    coverage = receipt.get("coverage", {})
    uncovered = [unit for unit in coverage.get("units", [])
                 if unit["status"] not in {"CHECKED", "SKIPPED_CONFIRMED"}]
    return {"review": review, "recheck": tasks, "uncovered": uncovered,
            "complete": review["status"] == "COMPLETE" and coverage.get("status") == "COMPLETE"
            and not uncovered and not tasks and receipt.get("case_review", {}).get("status", "COMPLETE") == "COMPLETE"}


def quote(text, citation):
    from ....core.contracts import require

    spans = citation["spans"]
    require(bool(spans), "INVALID_SOURCE_CITATION")
    end = 0
    for span in spans:
        require(isinstance(span, dict), "INVALID_SOURCE_CITATION")
        start, stop = span.get("start"), span.get("end")
        require(type(start) is int and type(stop) is int and end <= start < stop <= len(text)
                and text[start:stop] == span.get("quote"), "INVALID_SOURCE_CITATION")
        end = stop
    return citation


def checks(context, receipt, mapping, spans, evidence):
    from .case_validation import collect_checks
    return collect_checks(context, receipt, mapping, spans, evidence)


def release(plan):
    from .release import validate_final_graph
    validate_final_graph(plan)


from .recheck import targeted_recheck as recheck


def targets(response, batch, issues, candidates):
    from .target_reviews import check_target_reviews
    return check_target_reviews(response, batch, issues, candidates)


ACTIONS = {"targets": targets, "recheck": recheck, "release": release, "checks": checks, "quote": quote, "audit": audit, "claims": claims, "verify": verify, "ledger": ledger}
