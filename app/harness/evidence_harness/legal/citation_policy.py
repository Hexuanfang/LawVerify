import re
from collections import defaultdict
from urllib.parse import urlsplit

from evidence_harness.legal.citations import parse_date
from evidence_harness.core.contracts import get_array, get_object, get_text, require
from evidence_harness.legal.legal_egress import identity_text
from evidence_harness.legal.legal_mcp import same_provision_address
from evidence_harness.core.service_contracts import fields


INVALID_TITLE = "民法分则"
DECLARED_BASIS = re.compile(r"(?:依据\s*|适用\s*|裁判依据(?:为|是|[：:])\s*)$")
EXPLICIT_BASIS_PREFIX = re.compile(r"裁判依据(?:为|是|[：:])[ \t]*$")
EXPLICIT_BASIS_SUFFIX = re.compile(r"^[ \t]*[，,]?[ \t]*(?:作为|列为)(?:本案的?)?裁判依据")
FORMAL_KINDS = frozenset({"LAW", "LEGISLATIVE_INTERPRETATION", "JUDICIAL_INTERPRETATION",
                         "ADMIN_REGULATION", "LOCAL_REGULATION"})
REASONING_KINDS = frozenset({"MINUTES", "GAZETTE", "TYPICAL_CASE", "LOCAL_NORMATIVE"})
INTERNAL_KINDS = frozenset({"PRACTICE_GUIDE"})
COMPARATIVE_KINDS = frozenset({"DOCTRINE", "FOREIGN_CASE"})
SOURCE_KINDS = FORMAL_KINDS | REASONING_KINDS | INTERNAL_KINDS | COMPARATIVE_KINDS | {"GUIDING_CASE"}
CODE = "INVALID_CITATION_POLICY"
VERIFIED_CITATIONS = frozenset({"SOURCE_LOCATED", "VERIFIED_QUOTE", "VERIFIED_PARAPHRASE"})
MATCHED_TIME = frozenset({"WITHIN_DOCUMENTED_WINDOW", "TRANSITION_APPLIED"})
HIERARCHY = {"LAW": 3, "ADMIN_REGULATION": 2, "LOCAL_REGULATION": 1}
CONFLICT_RULES = frozenset({"HIGHER", "SPECIAL", "NEWER", "NEW_GENERAL_OLD_SPECIAL",
                            "COMPETENT_DECISION", "UNRESOLVED"})
PROCEDURES = {("litigation", "first_instance"), ("litigation", "second_instance"), ("arbitration", "final_award")}
MINUTES_URL = "https://www.court.gov.cn/zixun/xiangqing/199691.html"
TIME_RULE_SOURCE = {"kind": "JUDICIAL_INTERPRETATION", "issuer": "最高人民法院",
                    "url": "https://www.court.gov.cn/shenpan/xiangqing/282051.html"}
BUILTIN_SOURCES = {
    "中华人民共和国民法典": {"kind": "LAW", "issuer": "全国人民代表大会",
                      "url": "https://www.court.gov.cn/zixun/xiangqing/233181.html"},
    "最高人民法院关于适用〈中华人民共和国民法典〉时间效力的若干规定": TIME_RULE_SOURCE,
    "最高人民法院关于适用《中华人民共和国民法典》时间效力的若干规定": TIME_RULE_SOURCE,
    "全国法院民商事审判工作会议纪要": {"kind": "MINUTES", "url": MINUTES_URL},
    "九民纪要": {"kind": "MINUTES", "url": MINUTES_URL},
}


# 法律公布文本与现行有效法律目录共同支持的版本期间。目录基准日是核实范围上界，不是失效日。
PUBLICATION_WINDOWS = {
    ("中华人民共和国民法典", "中华人民共和国主席令第45号"): {
        "url": BUILTIN_SOURCES["中华人民共和国民法典"]["url"],
        "locator": "第一千二百六十条",
        "effective_from": "2021-01-01",
        "verified_through": "2026-03-12",
        "directory_url": "https://www.samr.gov.cn/fgs/sjdt/art/2026/art_90e35faa8fc8479eb86162a3bcfaca14.html",
    },
}


def https_url(value):
    url = get_text(value, CODE, 1024)
    try:
        parts = urlsplit(url)
        require(parts.scheme == "https" and bool(parts.hostname) and parts.username is None and parts.password is None, CODE)
    except ValueError:
        require(False, CODE)
    return url


def reference_key(identity):
    if "public_case_label" in identity:
        return guiding_key(identity["public_case_label"])
    return identity_text(identity.get("name", identity.get("case_number", "")))


def guiding_key(label):
    return re.sub(r"^指导(?:性)?案例第?([0-9]+)号$", r"指导性案例第\1号", identity_text(label))


def known_anchor(authority, value):
    anchor = get_text(value, CODE, 8000)
    offset = authority.text.find(anchor)
    require(offset >= 0 and authority.text.find(anchor, offset + 1) < 0, CODE)
    return anchor


def reviewed_scope(entry):
    track = get_text(entry["track"], CODE, 32)
    stage = get_text(entry["stage"], CODE, 32)
    require((track, stage) in PROCEDURES, CODE)
    if "event_date" in entry:
        parse_date(entry["event_date"], CODE)


def matches_scope(entry, procedure, event_date):
    return (entry["track"] == procedure["track"] and entry["stage"] == procedure["stage"]
            and ("event_date" not in entry or entry["event_date"] == event_date))


def read_timing(entry):
    timing = fields(entry["timing"], CODE, ("mode", "basis", "url"), ("version",))
    mode = get_text(timing["mode"], CODE, 20)
    require(mode in {"PIN", "TRANSITION", "REVIEW"}, CODE)
    if mode in {"PIN", "TRANSITION"}:
        require("event_date" in entry, CODE)
        get_text(timing.get("version"), CODE, 160)
    else:
        require("version" not in timing, CODE)
    return {"mode": mode, "basis": get_text(timing["basis"], CODE, 1500), "url": https_url(timing["url"]),
            **({"version": timing["version"]} if "version" in timing else {})}


def verified_source(result):
    return result["source_status"] == "LOCATED" and result.get("citation", {}).get("status") in VERIFIED_CITATIONS


def explicit_basis(fragment, anchor):
    before = fragment[max(anchor["start"] - 40, 0):anchor["start"]]
    after = fragment[anchor["end"]:anchor["end"] + 30]
    return EXPLICIT_BASIS_PREFIX.search(before) is not None or EXPLICIT_BASIS_SUFFIX.match(after) is not None


def explicit_reasoning(fragment, anchor):
    before = fragment[max(anchor["start"] - 20, 0):anchor["start"]]
    after = fragment[anchor["end"]:anchor["end"] + 30]
    return (re.search(r"(?:参见|参照|用于说理)[ \t]*$", before) is not None
            or re.match(r"[ \t]*(?:用于说理|作为说理参考)", after) is not None)


def quote_annotations(row):
    return {key: [get_text(value, CODE) for value in get_array(row[key], CODE, 30)]
            for key in ("required_terms", "reviewed_paraphrases") if key in row}


class CitationPolicy:
    def __init__(self, authority, value):
        data = fields(value, CODE, ("approved", "snapshot_rule_version", "sources"),
                      ("reviews", "conflicts", "corrections"))
        self.rule_version = get_text(data["snapshot_rule_version"], CODE, 160)
        require(data["approved"] is True and self.rule_version == authority.snapshot.rule_version, CODE)
        self.document = authority.text
        self.sources = {identity_text(key): row for key, row in BUILTIN_SOURCES.items()}
        configured = get_object(data["sources"], CODE)
        require(len(configured) <= 500, CODE)
        seen = set()
        for name, entry in configured.items():
            key = guiding_key(get_text(name, CODE, 256))
            row = fields(entry, CODE, ("kind", "url"), ("issuer", "case_number", "texts", "detail"))
            kind = get_text(row["kind"], CODE, 40)
            require(kind in SOURCE_KINDS and key != INVALID_TITLE and key not in seen, CODE)
            require(key not in self.sources or self.sources[key]["kind"] == kind, CODE)
            seen.add(key)
            self.sources[key] = {"kind": kind, "url": https_url(row["url"])}
            if "issuer" in row:
                self.sources[key]["issuer"] = get_text(row["issuer"], CODE, 160)
            if "case_number" in row:
                require(kind == "GUIDING_CASE", CODE)
                number = identity_text(get_text(row["case_number"], CODE, 160))
                require(bool(number), CODE)
                self.sources[key]["case_number"] = number
            if "texts" in row:
                require(kind in FORMAL_KINDS, CODE)
                texts = []
                for raw in get_array(row["texts"], CODE, 50):
                    text = fields(raw, CODE, ("provision", "version"), ("required_terms", "reviewed_paraphrases"))
                    texts.append({"provision": get_text(text["provision"], CODE, 96),
                                  "version": get_text(text["version"], CODE, 160), **quote_annotations(text)})
                self.sources[key]["texts"] = texts
            if "detail" in row:
                require(kind not in FORMAL_KINDS, CODE)
                detail = fields(row["detail"], CODE, ("version", "authority", "locator", "text"),
                                ("required_terms", "reviewed_paraphrases"))
                self.sources[key]["detail"] = {
                    key: get_text(detail[key], CODE, limit) for key, limit in
                    (("version", 160), ("authority", 256), ("locator", 256), ("text", 120_000))
                } | quote_annotations(detail) | {"authority_verified": True, "detail_kind": "FULL_TEXT",
                                                 "url": self.sources[key]["url"]}
        self.reviews = defaultdict(list)
        self.timing_anchor_ends = {}
        for entry in get_array(data.get("reviews", []), CODE, 500):
            entry = fields(entry, CODE, ("anchor", "track", "stage"),
                           ("event_date", "timing", "eligibility"))
            anchor = known_anchor(authority, entry["anchor"])
            reviewed_scope(entry)
            row = dict(entry)
            if "timing" in row:
                row["timing"] = read_timing(entry)
                start = self.document.index(anchor)
                self.timing_anchor_ends[start] = max(self.timing_anchor_ends.get(start, 0), start + len(anchor))
            if "eligibility" in row:
                row["eligibility"] = read_eligibility(row["eligibility"])
            self.reviews[anchor].append(row)
        self.conflicts = read_conflicts(authority, data.get("conflicts", []))
        self.corrections = {}
        corrections = get_object(data.get("corrections", {}), CODE)
        require(len(corrections) <= 50, CODE)
        for anchor, value in corrections.items():
            known_anchor(authority, anchor)
            target = fields(value, CODE, ("name", "provision", "version"))
            name = get_text(target["name"], CODE, 256)
            require(self.category({"name": name}) in FORMAL_KINDS, CODE)
            self.corrections[anchor] = {"name": name, "provision": get_text(target["provision"], CODE, 96),
                                        "version": get_text(target["version"], CODE, 160)}

    def source(self, identity):
        return self.sources.get(reference_key(identity))

    def annotations(self, name, provision, version):
        source = self.source({"name": name}) or {}
        matching = [row for row in source.get("texts", ())
                    if row["version"] == version and same_provision_address(row["provision"], provision)]
        if len(matching) != 1:
            return {}
        return quote_annotations(matching[0])

    def category(self, identity):
        if identity.get("name") == INVALID_TITLE:
            return "INVALID_NAME"
        source = self.source(identity)
        if source:
            return source["kind"]
        if "public_case_label" in identity:
            return "UNCONFIRMED_GUIDING_CASE"
        return "OTHER_CASE" if "case_number" in identity else "UNKNOWN"

    def reviewed(self, anchor, procedure, event_date):
        return [row for row in self.reviews.get(anchor, ()) if matches_scope(row, procedure, event_date)]

    def timing_rule(self, anchor, procedure, event_date):
        timings = [row["timing"] for row in self.reviewed(anchor, procedure, event_date) if "timing" in row]
        if len(timings) > 1:
            return "AMBIGUOUS_TRANSITION_RULE", None
        if timings:
            return None, timings[0]
        if any("timing" in row for row in self.reviews.get(anchor, ())):
            return "TRANSITION_CONDITIONS_UNCONFIRMED", None
        return None, None

    def pinned_version(self, anchor, procedure, event_date):
        _, timing = self.timing_rule(anchor, procedure, event_date)
        return timing.get("version") if timing else None

    def temporal_result(self, result, anchor, procedure, event_date):
        problem, rule = self.timing_rule(anchor, procedure, event_date)
        if not event_date:
            return {"status": "EVENT_DATE_UNKNOWN"}
        if problem:
            return {"status": problem}
        source = result.get("source", {})
        if rule and rule["mode"] == "REVIEW":
            return {"status": "TRANSITION_REVIEW_REQUIRED", "basis": rule["basis"], "url": rule["url"]}
        if not verified_source(result):
            return {"status": "VERSION_OR_QUOTE_UNVERIFIED"}
        status = result.get("temporal_status", "HISTORICAL_WINDOW_UNKNOWN")
        if rule and source.get("version") != rule["version"]:
            return {"status": "VERSION_OR_QUOTE_UNVERIFIED"}
        if (rule and rule["mode"] == "TRANSITION" and source.get("effective_from")
                and status in {"OUTSIDE_DOCUMENTED_WINDOW", "TRANSITION_REVIEW_REQUIRED"}):
            return {"status": "TRANSITION_APPLIED", "basis": rule["basis"], "url": rule["url"]}
        return {"status": status}

    def evaluate_item(self, item, fragment, procedure, event_date, *, fragment_start=None):
        identity, anchor, verification = item["identity"], item["anchor"], item["verification"]
        quote = anchor["quote"]
        category = self.category(identity)
        source = self.source(identity) or {}
        reviews = [row["eligibility"] for row in self.reviewed(quote, procedure, event_date) if "eligibility" in row]
        eligibility = reviews[0] if len(reviews) == 1 else {}
        temporal = (self.temporal_result(verification, quote, procedure, event_date) if category in FORMAL_KINDS
                    else {"status": "NOT_ASSESSED" if category == "UNKNOWN" else "NOT_APPLICABLE"})
        offset = self.document.find(fragment) if fragment_start is None else fragment_start
        if category in FORMAL_KINDS and offset >= 0 and (
                self.timing_anchor_ends.get(offset + anchor["start"], 0) > offset + len(fragment)):
            temporal = {"status": "REVIEWED_CITATION_CONTEXT_MISSING"}
        role, reason = available_role(category, source, identity, verification, eligibility, temporal, procedure)
        if len(reviews) > 1:
            role, reason = "REVIEW_REQUIRED", "AMBIGUOUS_CITATION_ELIGIBILITY"
        document_anchor = {key: offset + anchor[key] for key in ("start", "end")} if offset >= 0 else anchor
        document = self.document if offset >= 0 else fragment
        used_as_basis = eligibility.get("usage") == "BASIS" or explicit_basis(document, document_anchor)
        risk = used_as_basis and role not in {"BASIS_ELIGIBLE", "REVIEW_REQUIRED"}
        reasons = ([reason] if reason else []) + (["USE_OUTSIDE_PERMITTED_ROLE"] if risk else [])
        result = {"citation_id": item["citation_id"], "category": category, "role": role,
                  "status": "REVIEW_REQUIRED" if risk or role in {"DO_NOT_RELY", "REVIEW_REQUIRED"} else "COMPLETE",
                  "temporal": temporal, "reasons": reasons,
                  "asserted_usage": "BASIS" if used_as_basis else eligibility.get(
                      "usage", "REASONING" if explicit_reasoning(document, document_anchor) else "UNSPECIFIED")}
        if "url" in source:
            result["classification_url"] = source["url"]
        if "basis" in eligibility:
            result["review_basis"] = eligibility["basis"]
        return result

    def evaluate(self, fragment, items, procedure, event_date, *, fragment_start=None):
        evaluated = [self.evaluate_item(item, fragment, procedure, event_date, fragment_start=fragment_start) for item in items]
        by_anchor = {item["anchor"]["quote"]: (item, result) for item, result in zip(items, evaluated, strict=True)}
        conflicts, local_conflicts = [], set()
        for conflict in self.conflicts:
            if not matches_scope(conflict, procedure, event_date):
                continue
            left, right = by_anchor.get(conflict["left"]), by_anchor.get(conflict["right"])
            if not left or not right:
                continue
            first, second = left[1], right[1]
            left_id, right_id = first["citation_id"], second["citation_id"]
            reason = self.conflict_reason(conflict["rule"], left, right)
            conflicts.append({"rule": conflict["rule"], "issue": conflict["issue"], "basis": conflict["basis"],
                              "url": conflict["url"], "citation_ids": [left_id, right_id],
                              "status": "REVIEW_REQUIRED" if reason else "PRIORITY_CONFIRMED",
                              **({"reason": reason} if reason else {"preferred_citation_id": left_id})})
            for row in (first, second):
                if row["category"] == "LOCAL_REGULATION":
                    local_conflicts.add(row["citation_id"])
            if not reason and second["asserted_usage"] == "BASIS":
                second["status"] = "REVIEW_REQUIRED"
                second["reasons"].append("DISFAVORED_SOURCE_USED_AS_BASIS")
        ordering = sorted(evaluated, key=lambda row: display_group(row, local_conflicts))
        needs_review = any(row["status"] == "REVIEW_REQUIRED" for row in [*evaluated, *conflicts])
        return {"rule_version": self.rule_version, "status": "REVIEW_REQUIRED" if needs_review else "COMPLETE",
                "items": evaluated, "conflicts": conflicts, "display_order": [row["citation_id"] for row in ordering]}

    def conflict_reason(self, rule, left, right):
        left_item, first = left
        right_item, second = right
        if rule in {"NEW_GENERAL_OLD_SPECIAL", "UNRESOLVED"}:
            return "COMPETENT_REVIEW_REQUIRED"
        if first["role"] != "BASIS_ELIGIBLE" or second["role"] != "BASIS_ELIGIBLE":
            return "CONFLICT_PREREQUISITES_UNCONFIRMED"
        if rule == "HIGHER":
            left_rank, right_rank = HIERARCHY.get(first["category"]), HIERARCHY.get(second["category"])
            return None if left_rank and right_rank and left_rank > right_rank else "LEGAL_HIERARCHY_UNCONFIRMED"
        if rule == "COMPETENT_DECISION":
            return None
        left_issuer = self.source(left_item["identity"]).get("issuer")
        right_issuer = self.source(right_item["identity"]).get("issuer")
        if not left_issuer or left_issuer != right_issuer:
            return "SAME_ISSUER_UNCONFIRMED"
        if rule == "NEWER":
            left_date = left_item["verification"]["source"].get("effective_from")
            right_date = right_item["verification"]["source"].get("effective_from")
            if not left_date or not right_date or left_date <= right_date:
                return "VERSION_ORDER_UNCONFIRMED"
        return None


def read_eligibility(value):
    entry = fields(value, CODE, ("basis",), ("usage", "scope_confirmed", "guiding_status"))
    get_text(entry["basis"], CODE, 1500)
    if "usage" in entry:
        require(get_text(entry["usage"], CODE, 24) in {"BASIS", "REASONING"}, CODE)
    if "scope_confirmed" in entry:
        require(type(entry["scope_confirmed"]) is bool, CODE)
    if "guiding_status" in entry:
        require(get_text(entry["guiding_status"], CODE, 40) in
                {"COMPARABLE_CURRENT", "SUPERSEDED_OR_CONFLICTING", "NOT_COMPARABLE"}, CODE)
    return dict(entry)


def read_conflicts(authority, value):
    result, seen = [], set()
    for row in get_array(value, CODE, 200):
        entry = fields(row, CODE, ("left", "right", "track", "stage", "event_date", "rule", "issue", "basis", "url"))
        reviewed_scope(entry)
        left = known_anchor(authority, entry["left"])
        right = known_anchor(authority, entry["right"])
        rule = get_text(entry["rule"], CODE, 32)
        key = (frozenset({left, right}), entry["track"], entry["stage"], entry["event_date"])
        require(left != right and key not in seen and rule in CONFLICT_RULES, CODE)
        seen.add(key)
        result.append(entry | {"issue": get_text(entry["issue"], CODE, 500),
                               "basis": get_text(entry["basis"], CODE, 1500), "url": https_url(entry["url"])})
    return result


def display_group(row, local_conflicts):
    category, role = row["category"], row["role"]
    if row["citation_id"] in local_conflicts or role in {"INTERNAL_REFERENCE", "COMPARATIVE_REFERENCE"}:
        return 4
    if row["status"] == "REVIEW_REQUIRED":
        return 3
    if role == "BASIS_ELIGIBLE":
        return 1 if category == "JUDICIAL_INTERPRETATION" else 0
    return 2

def guiding_identity_confirmed(source, identity, verification):
    expected = source.get("case_number")
    if not expected:
        return False
    if "case_number" in identity and verified_source(verification):
        return reference_key(identity) == expected
    return any(identity_text(row["case_number"]) == expected for row in verification.get("candidates", ())
               if isinstance(row.get("case_number"), str))


def available_role(category, source, identity, verification, eligibility, temporal, procedure):
    if category == "INVALID_NAME":
        return "DO_NOT_RELY", "INVALID_SOURCE_NAME"
    if category in FORMAL_KINDS:
        if temporal["status"] not in MATCHED_TIME:
            return "REVIEW_REQUIRED", temporal["status"]
        if category == "LOCAL_REGULATION" and eligibility.get("scope_confirmed") is not True:
            return "REVIEW_REQUIRED", "LOCAL_SCOPE_UNCONFIRMED"
        if procedure["track"] == "arbitration" and eligibility.get("scope_confirmed") is not True:
            return "REVIEW_REQUIRED", "ARBITRATION_APPLICABILITY_UNCONFIRMED"
        return "BASIS_ELIGIBLE", None
    if category == "GUIDING_CASE":
        guiding_status = eligibility.get("guiding_status")
        if guiding_status in {"SUPERSEDED_OR_CONFLICTING", "NOT_COMPARABLE"}:
            return "REVIEW_REQUIRED", "GUIDING_CASE_" + guiding_status
        if not guiding_identity_confirmed(source, identity, verification):
            return "REVIEW_REQUIRED", "GUIDING_CASE_IDENTITY_UNCONFIRMED"
        if guiding_status != "COMPARABLE_CURRENT":
            return "REVIEW_REQUIRED", "GUIDING_CASE_COMPARABILITY_UNCONFIRMED"
        if procedure["track"] != "litigation":
            return "REVIEW_REQUIRED", "ARBITRATION_APPLICABILITY_UNCONFIRMED"
        return "GUIDING_REFERENCE", None
    if category in REASONING_KINDS | INTERNAL_KINDS | COMPARATIVE_KINDS:
        if verification["source_status"] != "REVIEW_PROFILE_LOCATED" and not verified_source(verification):
            return "REVIEW_REQUIRED", "SOURCE_OR_QUOTE_UNVERIFIED"
        if category == "LOCAL_NORMATIVE" and (procedure["track"] != "litigation"
                                               or eligibility.get("scope_confirmed") is not True):
            return "REVIEW_REQUIRED", "LOCAL_SCOPE_UNCONFIRMED"
        if category in REASONING_KINDS:
            return "REASONING_ONLY", None
        if category in INTERNAL_KINDS:
            return "INTERNAL_REFERENCE", None
        return "COMPARATIVE_REFERENCE", None
    return "REVIEW_REQUIRED", "SOURCE_CATEGORY_UNCONFIRMED"
