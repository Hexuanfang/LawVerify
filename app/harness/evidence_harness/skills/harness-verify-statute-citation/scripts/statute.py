import re

from evidence_harness.legal.citations import approved_source, compare_text, lookup, parse_date, source_bucket, with_source_target
from evidence_harness.legal.citation_policy import FORMAL_KINDS
from evidence_harness.core.contracts import HarnessError, get_object, get_text, require
from evidence_harness.legal.legal_mcp import SUBPART_ADDRESS, same_provision_address, unresolved
from evidence_harness.core.service_contracts import fields


def local_provisions(profile, name, locator):
    from evidence_harness.legal.legal_references import ALIASES

    canonical = ALIASES.get(name, name)
    for key, group in source_bucket(profile)["records"].items():
        if not isinstance(group, dict) or not isinstance(group.get("name"), str):
            continue
        title = group["name"]
        if ALIASES.get(title, title) != canonical:
            continue
        provisions = get_object(group.get("provisions"), "INVALID_SOURCE_PROFILE")
        for number in provisions:
            if same_provision_address(number, locator):
                yield key, title, number


def approved_replacement(context, record, event_date):
    """仅从同一份本地法源配置独立核对替代条文，不派发查询或修改原条文结论。"""
    pointer = record.get("replacementLocator")
    if not isinstance(pointer, str) or len(pointer) > 256:
        return None
    match = re.fullmatch(r"([^第\s《》]+)(第[0-9零〇一二三四五六七八九十百千]+条)", pointer)
    if not match:
        return None
    name, locator = match.groups()
    policy = context.citation_policy
    if policy and policy.category({"name": name}) not in FORMAL_KINDS:
        return None
    profile = context.profile_section("statutes")
    choices = list(local_provisions(profile, name, locator))
    if len(choices) != 1:
        return None
    key, name, provision = choices[0]
    request = {"law_id": key, "name": name, "provision": provision, "mode": "quote",
               "text": pointer, "event_date": event_date}
    check = statute_review(context, request, source_only=True)
    source = check.get("source")
    if (not source or source.get("provider") or check["temporal_status"] != "WITHIN_DOCUMENTED_WINDOW" or
            not source.get("target_text") or
            not same_provision_address(source["locator"], locator)):
        return None
    versions = profile["records"][key]["provisions"][provision]
    selected = [entry for entry in versions if entry.get("version") == source["version"]]
    if len(selected) != 1:
        return None
    text = get_text(selected[0].get("text"), "INVALID_SOURCE_PROFILE", 120_000)
    if compare_text(selected[0], "quote", text)["status"] != "VERIFIED_QUOTE":
        return None
    return {"name": name, "provision": provision, "version": source["version"], "source": source,
            "temporal_status": check["temporal_status"], "verifiedText": text, "verifiedSources": [source]}


def statute_review(context, value, *, source_only=False, source_task=None):
    code = "INVALID_STATUTE_REQUEST"
    data = fields(value, code, ("law_id", "name", "provision", "mode", "text"), ("version", "event_date"))
    key = get_text(data["law_id"], code, 160)
    name = get_text(data["name"], code, 256)
    provision = get_text(data["provision"], code, 96)
    mode = get_text(data["mode"], code, 20)
    asserted = get_text(data["text"], code)
    require(mode in {"quote", "excerpt", "paraphrase"}, code)
    requested = get_text(data["version"], code, 160) if "version" in data else None
    event = parse_date(data["event_date"], code) if "event_date" in data else None
    delivery = {}
    if context.legal_sources is not None:
        from evidence_harness.legal.legal_references import resolve_citation_source

        attempts, records = resolve_citation_source(context, "statute", (name, provision, requested, event), source_task)
        delivery["providers"] = attempts
        if not records:
            return {"source_status": unresolved(attempts), **delivery}
        status, group = "LOCATED", {"name": name, "provisions": {provision: records}}
    else:
        status, group = lookup(context.profile_section("statutes"), key)
    if status != "LOCATED":
        return {"source_status": status}
    group = get_object(group, "INVALID_SOURCE_PROFILE")
    if group.get("name") != name:
        return {"source_status": "IDENTITY_MISMATCH"}
    provisions = get_object(group.get("provisions"), "INVALID_SOURCE_PROFILE")
    candidates = provisions.get(provision)
    if candidates is None:
        return {"source_status": "PROVISION_NOT_FOUND"}
    require(isinstance(candidates, list) and 0 < len(candidates) <= 20, "INVALID_SOURCE_PROFILE")
    selected, undocumented = [], []
    for candidate in candidates:
        record = get_object(candidate, "INVALID_SOURCE_PROFILE")
        start = parse_date(record["effective_from"], "INVALID_SOURCE_PROFILE") if record.get("effective_from") else None
        end = parse_date(record["effective_until"], "INVALID_SOURCE_PROFILE") if record.get("effective_until") else None
        require(start is None or end is None or start < end, "INVALID_SOURCE_PROFILE")
        unknown_window = start is None or record.get("end_unknown") is True
        in_period = event is not None and not unknown_window and start <= event and (end is None or event < end)
        if requested is not None:
            matches = record.get("version") == requested
        elif event is not None:
            matches = in_period
        else:
            matches = record.get("current") is True or len(candidates) == 1
        if matches:
            selected.append((record, in_period, start, end, unknown_window))
        elif not requested and event and unknown_window:
            undocumented.append((record, False, start, end, True))
    selected = selected or undocumented
    # 普通引证常未指定版本。只有唯一、已明确废止且带替代指针的本地记录可作为待核旧条文。
    if (not selected and not requested and not source_only and context.legal_sources is None and
            len(candidates) == 1 and event and start and end and event >= end and not unknown_window and
            record.get("replacementLocator")):
        selected = [(record, False, start, end, False)]
    if len(selected) != 1:
        return {"source_status": "AMBIGUOUS_VERSION" if selected else "VERSION_NOT_AVAILABLE", **delivery}
    record, in_period, start, end, unknown_window = selected[0]
    source = approved_source(record)
    if source is None or (SUBPART_ADDRESS.search(provision) and not same_provision_address(source["locator"], provision)):
        return {"source_status": "AUTHORITATIVE_DETAIL_REQUIRED", **delivery}
    window = {"effective_from": start.isoformat() if start else None, "effective_until": end.isoformat() if end else None}
    source = with_source_target({**source, **window}, record.get("text"))
    timing = ("EVENT_DATE_UNKNOWN" if event is None else "HISTORICAL_WINDOW_UNKNOWN" if unknown_window else
              "OUTSIDE_DOCUMENTED_WINDOW" if not in_period else "TRANSITION_REVIEW_REQUIRED"
              if record.get("transition_review_required") is True else "WITHIN_DOCUMENTED_WINDOW")
    policy = getattr(context, "citation_policy", None)
    if policy is not None and not source_only:
        record = record | policy.annotations(name, provision, source["version"])
    result = {"source_status": "LOCATED", "law_id": key, "name": name, "provision": provision,
            "source": source,
            "citation": {"status": "SOURCE_LOCATED", "spans": []} if source_only else compare_text(record, mode, asserted),
            "temporal_status": timing, **delivery}
    if (not source_only and context.legal_sources is None and not source.get("provider") and timing == "OUTSIDE_DOCUMENTED_WINDOW"
            and end is not None and event >= end and record.get("replacementLocator")):
        try:
            replacement = approved_replacement(context, record, data["event_date"])
        except HarnessError:
            # 替代来源自身无效时，保留原条文的时点核验结果。
            replacement = None
        if replacement:
            result["verified_replacement"] = replacement
    case_results = getattr(context, "case_legal_results", None)
    if case_results is not None and not source_only:
        case_results.remember(value, result)
    return result
