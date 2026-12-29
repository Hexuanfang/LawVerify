import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
from contextvars import copy_context
from dataclasses import dataclass
from functools import partial
from importlib import import_module

from evidence_harness.legal.citation_policy import INVALID_TITLE, VERIFIED_CITATIONS
from evidence_harness.core.contracts import HarnessError, require
from evidence_harness.legal.legal_mcp import ART_NUM, LegalMCP, same_provision_address
from evidence_harness.runtime.skill_runtime import invoke_skill


MAX_REFERENCES = 12
MAX_SOURCE_QUERIES = 8
# 真实冷法源性能及成本门禁完成前，候选仅用于显式验收。
_ENABLE_PINNED_SOURCE_OVERLAP = False
EGRESS_DENIED = "MCP_EGRESS_NOT_AUTHORIZED"
SOURCE_FAILURES = {"ACCESS_DENIED", "TIMEOUT", "RATE_LIMITED", "SOURCE_UNAVAILABLE", "NOT_CONFIGURED", EGRESS_DENIED,
                   "MODEL_REQUEST_UNCONFIRMED", "MCP_GATEWAY_STATUS_UNKNOWN", "AI_CONCURRENCY_LIMIT",
                   "CASE_BALANCE_INSUFFICIENT", "CASE_ACCOUNT_MISMATCH"}
ALIASES = {
    "民法典": "中华人民共和国民法典", "民事诉讼法": "中华人民共和国民事诉讼法",
    "仲裁法": "中华人民共和国仲裁法", "劳动合同法": "中华人民共和国劳动合同法",
    "合同法": "中华人民共和国合同法", "著作权法": "中华人民共和国著作权法",
}
LAW_SUFFIX = re.compile(r"(?:法|法典|条例|规定|决定|办法|规则|解释|意见|细则|通则)(?:[（(][^（）()]{1,30}[)）])?$")
ADVISORY_SUFFIX = re.compile(r"(?:纪要|指引|公报案例|典型案例|指导性案例|判例)$")
ARTICLE_NUMBER = rf"[{ART_NUM}０１２３４５６７８９]+"
ARTICLE = (rf"第{ARTICLE_NUMBER}条(?:之{ARTICLE_NUMBER})?"
           rf"(?:[ \t]*第{ARTICLE_NUMBER}款)?(?:[ \t]*第{ARTICLE_NUMBER}项)?")
ARTICLE_LIST = re.compile(rf"[ \t]*(?:的[ \t]*)?(?P<articles>{ARTICLE}(?:[ \t]*(?:、|和|及|与)[ \t]*{ARTICLE})*)")
LAW_TITLE = re.compile(r"《(?P<name>(?:[^《》\r\n]|《[^《》\r\n]{1,128}》){1,160})》|(?P<alias>"
                       + "|".join(ALIASES) + rf")(?=[ \t]*{ARTICLE})")
POLICY_LAW_TITLE = re.compile(LAW_TITLE.pattern + rf"|(?P<invalid>{INVALID_TITLE})(?=[ \t]*{ARTICLE})")
CASE_NUMBER = re.compile(r"[（(][１２12][０-９0-9]{3}[）)][^\s，。；：、()（）《》“”]{1,40}?[０-９0-9]号")
GUIDING_CASE = re.compile(r"指导(?:性)?案例\s*第?[０-９0-9]{1,5}\s*号")
CONTINUED_TITLE = re.compile(rf"(?:该法|同法|前述法律|该条例|同条例|该规定|该司法解释)(?=[ \t]*{ARTICLE})")
QUOTED = re.compile(r"[ \t]*(?:第[一二三四五六七八九十\d]+款[ \t]*)?"
                    r"(?P<part>大意为|要旨为|概括为|转述为|规定|载明|裁判理由|裁判要点|裁判主文|判决主文|主文|判项|判决如下|裁决如下)?"
                    r"[ \t]*[：:，,]?[ \t]*[“\"](?P<text>[^”\"\r\n]+)[”\"]")
SENTENCE_BREAK = re.compile(r"[。！？；\r\n]")
PARAPHRASE_MARKERS = {"大意为", "要旨为", "概括为", "转述为"}


@dataclass(frozen=True)
class Reference:
    kind: str
    identity: dict
    start: int
    end: int
    text: str = ""
    part: str = ""
    mode: str = ""


@dataclass(frozen=True)
class ScheduledSources:
    complete: object
    query: object

    def __call__(self):
        return self.complete()


_statutes = import_module("..skills.harness-verify-statute-citation.scripts.planning", __package__)
article_references = _statutes.article_references


def references_in(fragment, policy=None):
    references = invoke_skill("S5", "references", fragment, policy)
    references.extend(invoke_skill("S7", "references", fragment))
    return sorted(references, key=lambda reference: (reference.start, reference.end))


def current_case_header(fragment, start, end, number):
    """只在确认案号与本案表头一致时本地定位，不认证所引案件或裁判内容。"""
    if not isinstance(number, str) or not number.strip() or not CASE_NUMBER.fullmatch(fragment[start:end]):
        return None
    before, after = fragment[:start].strip(), fragment[end:].strip()
    header = re.fullmatch(r"(?:本案)?案号\s*[:：]", before) and (
        not after or re.fullmatch(r"案由\s*[:：]\s*[\u4e00-\u9fff]{1,50}纠纷", after))
    defense = (re.fullmatch(r"答辩人[^。；\n【】]{1,100}一案\s*【\s*(?:本案)?案号\s*[:：]", before)
               and re.fullmatch(r"】\s*[，,]\s*现提出答辩意见如下[:：]?", after))
    if not (header or defense):
        return None
    from .legal_egress import identity_text

    normalized = identity_text(fragment[start:end])
    if normalized == identity_text(number):
        return {"source_status": "REVIEW_PROFILE_LOCATED", "source_type": "CURRENT_CASE_METADATA",
                "case_number": normalized}
    return None


def plan_reference(reference, context, event_date, schedule, fragment, procedure):
    asserted = reference.text
    mode = reference.mode or ("excerpt" if "…" in asserted or "..." in asserted else "quote")
    if reference.kind == "statute":
        return invoke_skill("S5", "plan", reference, context, event_date, schedule, fragment, procedure, mode)
    if reference.kind == "case" and not asserted and reference.identity.get("case_number"):
        header = current_case_header(fragment, reference.start, reference.end, context.profile.get("current_case_number"))
        if header and header["case_number"] == reference.identity["case_number"]:
            return header
    return invoke_skill("S7", "plan", reference, context, schedule, mode)


def plan_correction(policy, anchor, reference, context, event_date, schedule, procedure):
    result = {"source_status": "INVALID_SOURCE_NAME"}
    target = policy.corrections.get(anchor)
    if target is None or not context.egress.statutes:
        return result
    replacement = Reference("statute", target, 0, len(anchor))
    check = plan_reference(replacement, context, event_date, schedule, fragment=anchor, procedure=procedure)

    def finish():
        checked = check() if callable(check) else check
        if checked["source_status"] == "LOCATED":
            return result | {"verified_replacement": {**target, "source": checked["source"],
                                                       "temporal_status": checked["temporal_status"]}}
        return result | {"replacement_status": checked["source_status"]}

    return finish


def reference_result(result, event_date):
    source_status = result["source_status"]
    if source_status in SOURCE_FAILURES:
        return "INCOMPLETE"
    if source_status == "REVIEW_PROFILE_LOCATED":
        return "SOURCE_LINKED"
    if source_status == "LOCATED" and result.get("citation", {}).get("status") in VERIFIED_CITATIONS:
        timing = result.get("temporal_status")
        if not event_date or timing in {None, "WITHIN_DOCUMENTED_WINDOW"}:
            return "SOURCE_LINKED"
    return "REVIEW_REQUIRED"


def review_references(fragment, references, checks, event_date):
    items = []
    overflow = len(references) - MAX_REFERENCES
    issues = [{"code": "LEGAL_REFERENCE_LIMIT", "unprocessed": overflow}] if overflow > 0 else []
    for index, (reference, check) in enumerate(zip(references[:MAX_REFERENCES], checks, strict=True), 1):
        citation_id = f"legal-{index}"
        try:
            if isinstance(check, HarnessError):
                raise check
            result = check() if callable(check) else check
            status = reference_result(result, event_date)
            if status == "INCOMPLETE":
                issues.append({"code": result["source_status"], "citation_id": citation_id})
        except HarnessError as error:
            issues.append({"code": error.code, "citation_id": citation_id})
            result, status = {"source_status": "NOT_CHECKED", "error": error.code}, "INCOMPLETE"

        items.append({"citation_id": citation_id, "kind": reference.kind, "identity": reference.identity,
                      "anchor": {"start": reference.start, "end": reference.end,
                                 "quote": fragment[reference.start:reference.end]},
                      "status": status, "verification": result})
    status = "INCOMPLETE" if issues or any(item["status"] == "INCOMPLETE" for item in items) else "COMPLETE"
    return {"status": status, "items": items, "issues": issues}


_resolution = import_module("evidence_harness.skills.harness-legal-resolution.scripts.resolution")
reusable_pinned_statute = _resolution.reusable_pinned_statute
unpinned_article_key = _resolution.unpinned_article_key
reusable_article = _resolution.reusable_article
resolve_citation_source = _resolution.resolve_citation_source
resolve_source = _resolution.resolve_source


@contextmanager
def schedule_references(fragments, review, clock, deadline, event_date, procedure):
    def fetch(operation, args, issue_id=None):
        return resolve_source(review, operation, args, deadline - clock(), issue_id=issue_id)

    def fetch_after_article(args, prior):
        if prior is not None:
            try:
                value = prior.result()
            except HarnessError:
                pass
            else:
                if reusable_pinned_statute(value, args[2]):
                    return value
        return fetch("statute", args)

    with (ExitStack() as workers,
          ThreadPoolExecutor(max_workers=1, thread_name_prefix="harness-case-citation") as citations,
          ThreadPoolExecutor(max_workers=2, thread_name_prefix="harness-case-issue") as cases):
        futures = {}
        # 受管文书最多同时处理两部法律。相同法名保持顺序，供应商会话及额度仍由 LegalMCP 管理。
        managed = isinstance(review.legal_sources, LegalMCP) and review.legal_sources.has_document_sessions
        statute_workers = []
        law_workers = {}

        def statute_worker(name):
            if name not in law_workers:
                if len(statute_workers) < (2 if managed else 1):
                    statute_workers.append(workers.enter_context(
                        ThreadPoolExecutor(max_workers=1, thread_name_prefix="harness-statute")))
                law_workers[name] = statute_workers[len(law_workers) % len(statute_workers)]
            return law_workers[name]

        def schedule(requested, operation, *args, explicit=False, issue_id=None):
            _resolution.require_source_permission(review, operation, args, issue_id)
            key = (operation, args)
            if key not in requested:
                require(len(requested) < MAX_SOURCE_QUERIES, "LEGAL_QUERY_LIMIT")
                requested.add(key)
            if key not in futures:
                executor = statute_worker(args[0]) if operation == "statute" else citations if explicit else cases
                prior_key = unpinned_article_key(args) if operation == "statute" and deadline > clock() else None
                prior = futures.get(("statute", prior_key)) if prior_key is not None else None
                if prior is not None and _ENABLE_PINNED_SOURCE_OVERLAP:
                    # 同一法名保证前置查询先执行，调度调用方可立即开始普通证据模型。
                    original = reusable_article(futures, args) if prior.done() else None
                    futures[key] = original if original is not None else executor.submit(copy_context().run, fetch_after_article, args, prior)
                else:
                    original = reusable_article(futures, args) if prior is not None else None
                    futures[key] = original if original is not None else executor.submit(copy_context().run, fetch, operation, args, issue_id)
            return futures[key]

        reviews = []
        for fragment, references in fragments:
            # 按原文顺序分配本片段名额再派发，批内同一查询复用任务。
            request_source = partial(schedule, set())
            explicit_source = partial(request_source, explicit=True)
            checks = []
            for reference in references[:MAX_REFERENCES]:
                try:
                    checks.append(plan_reference(reference, review, event_date, explicit_source, fragment, procedure))
                except HarnessError as error:
                    checks.append(error)
            reviews.append(ScheduledSources(partial(review_references, fragment, references, checks, event_date),
                                            request_source))
        yield reviews


def link_references(fragment, claims, items):
    breaks = [hit.start() for hit in SENTENCE_BREAK.finditer(fragment)]
    for item in items:
        anchor = item["anchor"]
        start = max((point + 1 for point in breaks if point < anchor["start"]), default=0)
        end = min((point for point in breaks if point >= anchor["end"]), default=len(fragment))
        claim_ids = [claim["claim_id"] for claim in claims if claim["start"] < end and claim["end"] > start]
        item["claim_ids"] = claim_ids
        item["link_basis"] = "SAME_SENTENCE" if claim_ids else "FRAGMENT_CITATION"


def finish_references(fragment, claims, legal, policy, procedure, event_date, *, fragment_start=None):
    items = legal["items"]
    link_references(fragment, claims, items)
    if policy is None:
        return
    report = policy.evaluate(fragment, items, procedure, event_date, fragment_start=fragment_start)
    for item, ruling in zip(items, report["items"], strict=True):
        if item["status"] != "REVIEW_REQUIRED":
            continue
        if ruling["temporal"]["status"] == "TRANSITION_APPLIED" or ruling["role"] == "GUIDING_REFERENCE":
            item["status"] = "SOURCE_LINKED"
    legal["citation_policy"] = report
