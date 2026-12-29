"""原件角色及专项页边界。"""
from ....core.material_kinds import PARTY_STATEMENT_KINDS, statement_path
from ....runtime.skill_runtime import invoke_skill


def statement_document_ids(authority):
    return {key for key, material in authority.materials.items() if material.kind in PARTY_STATEMENT_KINDS}


def source_pages(locator):
    location = locator.get("location", {})
    pages = location.get("pages", []) if isinstance(location, dict) else []
    if "page" in locator:
        pages = [locator["page"]]
    return {page for page in pages if type(page) is int and page > 0} if isinstance(pages, list) else set()


def statement_evidence(authority, item):
    if authority is None:
        return statement_path(item.document.path)
    if getattr(authority, "snapshot", None) is None:
        return _statement_evidence(authority, item)
    scope = authority.materials.get(item.document.document_id)
    return invoke_skill("F1", "source_role", authority, item, dependency=(authority.snapshot, scope, authority.procedure_sources, item))


def _statement_evidence(authority, item):
    if item.document.document_id in statement_document_ids(authority):
        return True
    pages = source_pages(item.locator)
    mixed = False
    for source in authority.procedure_sources.values():
        original = source.evidence
        if original.document == item.document:
            mixed = True
            private_pages = source_pages(original.locator)
            if not pages or not private_pages or not pages.isdisjoint(private_pages):
                return True
    return not mixed and statement_path(item.document.path)


def source_role(kind):
    if kind in {"银行回单", "银行流水", "放款及还款流水", "货款分配流水", "签收单", "验收单", "送货单", "交付记录"}:
        return "PERFORMANCE_RECORD"
    if kind in {"合同", "买卖合同", "借款合同", "补充协议", "仲裁协议"}:
        return "CONTRACT_TERM"
    if kind in {"民事判决书", "民事裁定书", "仲裁裁决书", "裁判文书"}:
        return "ADJUDICATION_RECORD"
    if kind in {"起诉状", "民事起诉状", "答辩状", "上诉状", "仲裁申请书", "仲裁答辩书", "证人证言"}:
        return "PARTY_STATEMENT"
    if kind in {"送达回证", "民事送达回证"}:
        return "SERVICE_RECORD"
    return "UNKNOWN"
