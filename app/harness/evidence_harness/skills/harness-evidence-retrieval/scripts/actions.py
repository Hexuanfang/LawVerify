"""F5 在本轮授权范围内执行补检。"""
from .supplement_search import SupplementSearch


def supplement(run, query):
    return SupplementSearch.search(run, query)


def retrieve(blocks, index, scope, documents, workers, top_k, models, progress, model_threads, **options):
    from .index_search import retrieve_candidates
    return retrieve_candidates(blocks, index, scope, documents, workers, top_k, models, progress, model_threads, **options)


def transactions(blocks, index, scope, documents, authority, identity):
    from .transactions import payment_retrieval
    return payment_retrieval(blocks, index, scope, documents, authority, identity)


def candidates(authority, evidence, requirement, private):
    selected, seen = {}, set()
    for item in evidence.values():
        if private(item) or not requirement.accepts(item, authority.materials[item.document.document_id]):
            continue
        key = item.source_key()
        if key not in seen:
            selected[item.evidence_id] = item
            seen.add(key)
    return selected


def support(checks, check_ids, *, include_opposition=False):
    """已核事实与复算仅使用已完成的支持性来源。要件分析还保留反证。"""
    return [ref for key in check_ids for source in checks[key]["sources"]
            if source["assessment_complete"] and (include_opposition or source["verdict"] == "SUPPORTED")
            for ref in source["references"]
            if ref["relation"] == "SUPPORT" or include_opposition and ref["relation"] == "OPPOSE"]


ACTIONS = {"support": support, "candidates": candidates, "supplement": supplement, "retrieve": retrieve, "transactions": transactions}
