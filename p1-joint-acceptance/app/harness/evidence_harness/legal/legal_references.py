import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial

from evidence_harness.legal.citation_policy import DECLARED_BASIS, FORMAL_KINDS, INVALID_TITLE, VERIFIED_CITATIONS, explicit_basis
from evidence_harness.legal.citations import approved_source, compare_text, parse_date
from evidence_harness.core.contracts import HarnessError, get_text, require
from evidence_harness.legal.legal_egress import identity_text
from evidence_harness.legal.legal_mcp import ART_NUM, LegalMCP, same_provision_address
from evidence_harness.runtime.skill_runtime import skill_handler


MAX_REFERENCES = 12
MAX_SOURCE_QUERIES = 8
# 真实冷法源性能及成本门禁完成前，候选仅用于显式验收。
_ENABLE_PINNED_SOURCE_OVERLAP = False
EGRESS_DENIED = "MCP_EGRESS_NOT_AUTHORIZED"
SOURCE_FAILURES = {"ACCESS_DENIED", "TIMEOUT", "RATE_LIMITED", "SOURCE_UNAVAILABLE", "NOT_CONFIGURED", EGRESS_DENIED}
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


def article_references(fragment, hit, identity):
    provision_list = ARTICLE_LIST.match(fragment, hit.end())
    if provision_list is None:
        return []
    provisions = list(re.finditer(ARTICLE, provision_list["articles"]))
    quotation = QUOTED.match(fragment, provision_list.end()) if len(provisions) == 1 else None
    return [
        Reference("statute", {**identity, "provision": "".join(provision[0].split())}, hit.start(),
                  quotation.end() if quotation else provision_list.start("articles") + provision.end(),
                  quotation["text"] if quotation else "",
                  mode="paraphrase" if quotation and quotation["part"] in PARAPHRASE_MARKERS else "")
        for provision in provisions
    ]


def references_in(fragment, policy=None):
    references = []
    names = []
    title_pattern = POLICY_LAW_TITLE if policy is not None else LAW_TITLE
    for hit in title_pattern.finditer(fragment):
        name = hit["name"] or hit["alias"] or hit.groupdict().get("invalid")
        name = ALIASES.get(name, name)
        provision_list = ARTICLE_LIST.match(fragment, hit.end())
        if policy is not None and name == INVALID_TITLE:
            if (provision_list is None and not DECLARED_BASIS.search(fragment[max(hit.start() - 40, 0):hit.start()])
                    and not explicit_basis(fragment, {"start": hit.start(), "end": hit.end()})):
                continue
        elif len(name) > 256 or not (LAW_SUFFIX.search(name) or (
                policy and (ADVISORY_SUFFIX.search(name) or policy.source({"name": name})))):
            continue
        if provision_list is None:
            quotation = QUOTED.match(fragment, hit.end()) if policy is not None else None
            references.append(Reference("statute", {"name": name}, hit.start(),
                                        quotation.end() if quotation else hit.end(), quotation["text"] if quotation else "",
                                        mode="paraphrase" if quotation and quotation["part"] in PARAPHRASE_MARKERS else ""))
            continue
        references.extend(article_references(fragment, hit, {"name": name}))
        if name != INVALID_TITLE and (policy is None or policy.category({"name": name}) in FORMAL_KINDS | {"UNKNOWN"}):
            names.append((hit.start(), name))
    for hit in CONTINUED_TITLE.finditer(fragment):
        if any(reference.start <= hit.start() < reference.end for reference in references):
            continue
        first = max(fragment.rfind("\n", 0, hit.start()), fragment.rfind("\r", 0, hit.start()))
        candidates = list(dict.fromkeys(name for start, name in names if first < start < hit.start()))
        identity = {"name": candidates[0]} if len(candidates) == 1 else {"unresolved_title": hit[0]}
        references.extend(article_references(fragment, hit, identity))

    for hit in CASE_NUMBER.finditer(fragment):
        quotation = QUOTED.match(fragment, hit.end())
        part = ("disposition" if quotation and quotation["part"] in
                {"裁判主文", "判决主文", "主文", "判项", "判决如下", "裁决如下"} else "reasoning")
        references.append(Reference("case", {"case_number": identity_text(hit[0])}, hit.start(),
                                    quotation.end() if quotation else hit.end(), quotation["text"] if quotation else "", part))
    for hit in GUIDING_CASE.finditer(fragment):
        references.append(Reference("case", {"public_case_label": identity_text(hit[0])}, hit.start(), hit.end()))
    return sorted(references, key=lambda reference: (reference.start, reference.end))


def plan_reference(reference, context, event_date, schedule, fragment, procedure):
    asserted = reference.text
    mode = reference.mode or ("excerpt" if "…" in asserted or "..." in asserted else "quote")
    if reference.kind == "statute":
        policy = context.citation_policy
        if "unresolved_title" in reference.identity:
            return {"source_status": "LAW_TITLE_UNRESOLVED"}
        pinned = reference.identity.get("version")
        anchor = fragment[reference.start:reference.end]
        if policy is not None:
            category = policy.category(reference.identity)
            if category == "INVALID_NAME":
                return plan_correction(policy, anchor, reference, context, event_date, schedule, procedure)
            source = policy.source(reference.identity)
            if source and category not in FORMAL_KINDS:
                if asserted and "detail" in source:
                    detail = source["detail"]
                    return {"source_status": "LOCATED", "source": approved_source(detail),
                            "citation": compare_text(detail, mode, asserted)}
                return {"source_status": "PROFILE_QUOTE_UNVERIFIED" if asserted else "REVIEW_PROFILE_LOCATED",
                        "source": {"url": source["url"]}}
            if category == "UNKNOWN" and ADVISORY_SUFFIX.search(reference.identity["name"]):
                return {"source_status": "SOURCE_CATEGORY_UNCONFIRMED"}
            pinned = pinned or policy.pinned_version(anchor, procedure, event_date)
        if "provision" not in reference.identity:
            return {"source_status": "PROVISION_REQUIRED"}
        if context.legal_sources is not None and not context.egress.statutes:
            return {"source_status": EGRESS_DENIED}
        value = {**reference.identity, "law_id": "cited-law", "mode": mode, "text": asserted or reference.identity["name"]}
        if event_date:
            value["event_date"] = event_date
        if pinned:
            value["version"] = pinned
        task = None
        if context.legal_sources is not None:
            code = "INVALID_STATUTE_REQUEST"
            name = get_text(value["name"], code, 256)
            provision = get_text(value["provision"], code, 96)
            get_text(value["text"], code)
            event = parse_date(event_date, code) if event_date else None
            task = schedule("statute", name, provision, pinned, event)
        return partial(skill_handler("harness-verify-statute-citation", "citation"),
                       context, value, source_only=not asserted, source_task=task)

    if "public_case_label" in reference.identity:
        if context.legal_sources is None:
            return {"source_status": "NOT_CONFIGURED"}
        if not context.egress.guiding_cases:
            return {"source_status": EGRESS_DENIED}
        return partial(skill_handler("harness-verify-case-citation", "candidates"),
                       schedule("search_cases", reference.identity["public_case_label"]))

    number = reference.identity["case_number"]
    own = context.profile_section("case_file_citations") or {}
    local_number = next((key for key in own if identity_text(key) == number), number)
    value = {"case_number": local_number, "part": reference.part, "mode": mode, "text": asserted or number}
    task = None
    if local_number not in own and context.legal_sources is not None:
        if number not in context.egress.external_case_numbers:
            return {"source_status": EGRESS_DENIED}
        get_text(value["text"], "INVALID_CASE_CITATION_REQUEST")
        task = schedule("case", number, None, None, reference.part if asserted else None)
    return partial(skill_handler("harness-verify-case-citation", "citation"),
                   context, value, source_only=not asserted, source_task=task)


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


@contextmanager
def schedule_references(fragments, review, clock, deadline, event_date, procedure):
    def fetch(operation, args):
        remaining = deadline - clock()
        require(remaining > 0, "RUN_DEADLINE")
        if isinstance(review.legal_sources, LegalMCP):
            case_results = getattr(review, "case_legal_results", None)
            if operation == "statute" and case_results is not None:
                key = (args, review.legal_sources.credential_signature())
                cached = case_results.read_statute_source(key)
                if cached is not None:
                    return cached
                value = review.legal_sources.lookup(review.legal_query_scope, operation, args, timeout=remaining)
                if len(value[1]) == 1 and same_provision_address(value[1][0].get("locator"), args[1]):
                    case_results.remember_statute_source(key, value)
                return value
            return review.legal_sources.lookup(review.legal_query_scope, operation, args, timeout=remaining)
        return getattr(review.legal_sources, operation)(*args, timeout=remaining)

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

    with (ThreadPoolExecutor(max_workers=1, thread_name_prefix="harness-statute") as statutes,
          ThreadPoolExecutor(max_workers=1, thread_name_prefix="harness-case-citation") as citations,
          ThreadPoolExecutor(max_workers=2, thread_name_prefix="harness-case-issue") as cases):
        futures = {}

        def schedule(requested, operation, *args, explicit=False):
            key = (operation, args)
            if key not in requested:
                require(len(requested) < MAX_SOURCE_QUERIES, "LEGAL_QUERY_LIMIT")
                requested.add(key)
            if key not in futures:
                executor = statutes if operation == "statute" else citations if explicit else cases
                prior_key = unpinned_article_key(args) if operation == "statute" and deadline > clock() else None
                prior = futures.get(("statute", prior_key)) if prior_key is not None else None
                if prior is not None and _ENABLE_PINNED_SOURCE_OVERLAP:
                    # 单法条线程保证前置查询先执行，调度调用方可立即开始普通证据模型。
                    original = reusable_article(futures, args) if prior.done() else None
                    futures[key] = original if original is not None else executor.submit(fetch_after_article, args, prior)
                else:
                    original = reusable_article(futures, args) if prior is not None else None
                    futures[key] = original if original is not None else executor.submit(fetch, operation, args)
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
