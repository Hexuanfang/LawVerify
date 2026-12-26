"""法条名称、版本和引文的查询许可与调度。"""
from functools import partial
import re

from evidence_harness.core.contracts import get_text
from evidence_harness.legal.citation_policy import DECLARED_BASIS, FORMAL_KINDS, explicit_basis
from evidence_harness.legal.citations import approved_source, compare_text, parse_date
from evidence_harness.runtime.skill_runtime import invoke_skill
from .statute import local_provisions


def plan_statute(reference, context, event_date, schedule, fragment, procedure, mode):
    from evidence_harness.legal.legal_references import ADVISORY_SUFFIX, EGRESS_DENIED, plan_correction

    asserted = reference.text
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
    if context.legal_sources is None and context.profile_section("statutes") is not None:
        matches = list(local_provisions(context.profile_section("statutes"), value["name"], value["provision"]))
        if len(matches) > 1:
            return {"source_status": "AMBIGUOUS_VERSION"}
        if matches:
            value["law_id"], value["name"], value["provision"] = matches[0]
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
    return partial(invoke_skill, "S5", "citation",
                   context, value, source_only=not asserted, source_task=task)


def article_references(fragment, hit, identity):
    from evidence_harness.legal.legal_references import Reference, ARTICLE_LIST, ARTICLE, QUOTED, PARAPHRASE_MARKERS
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


def statute_references(fragment, policy=None):
    from evidence_harness.legal.legal_references import (Reference, POLICY_LAW_TITLE, LAW_TITLE, ALIASES, INVALID_TITLE,
        LAW_SUFFIX, ADVISORY_SUFFIX, CONTINUED_TITLE, ARTICLE_LIST, QUOTED, PARAPHRASE_MARKERS)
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
    return references
