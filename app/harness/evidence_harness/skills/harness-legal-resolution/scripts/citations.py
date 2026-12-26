import re
from importlib import import_module
from datetime import date
from urllib.parse import urlsplit

from ....core.contracts import HarnessError, get_object, get_text, require
from ....runtime.skill_runtime import invoke_skill


SOURCE_STATES = {"NOT_FOUND", "AUTHORITY_NO_RECORD", "TIMEOUT", "ACCESS_DENIED"}
_sections = import_module("...harness-document-coverage.scripts.judgment", __package__)
JUDGMENT_SECTIONS = _sections.JUDGMENT_SECTIONS
FINAL_DISPOSITION = _sections.FINAL_DISPOSITION
SECTION_HEADINGS = _sections.SECTION_HEADINGS


def source_bucket(profile):
    from ....core.service_contracts import fields

    code = "INVALID_SOURCE_PROFILE"
    bucket = fields(profile, code, ("snapshot_version", "records"), ("failures",))
    get_text(bucket["snapshot_version"], code, 160)
    get_object(bucket["records"], code)
    get_object(bucket.get("failures", {}), code)
    return bucket


def lookup(profile, key):
    return invoke_skill("F8", "lookup", profile, key)


def _lookup(profile, key):
    if profile is None:
        return "NOT_CONFIGURED", None
    bucket = source_bucket(profile)
    if key in bucket.get("failures", {}):
        status = get_text(bucket["failures"][key], "INVALID_SOURCE_PROFILE", 30)
        require(status in SOURCE_STATES, "INVALID_SOURCE_PROFILE")
        return status, None
    return ("LOCATED", bucket["records"][key]) if key in bucket["records"] else ("NOT_FOUND", None)


def approved_source(record):
    return invoke_skill("F8", "source", record)


def _approved_source(record):
    code = "INVALID_SOURCE_PROFILE"
    version = get_text(record.get("version"), code, 160)
    if record.get("authority_verified") is not True or record.get("detail_kind") != "FULL_TEXT":
        return None
    authority = get_text(record.get("authority"), code, 256)
    url = get_text(record.get("url"), code, 1024)
    try:
        target = urlsplit(url)
        require(target.scheme == "https" and bool(target.hostname) and not target.username and not target.password, code)
    except ValueError:
        raise HarnessError(code) from None
    provenance = {key: record[key] for key in ("provider", "source_id") if key in record}
    return {"authority": authority, "url": url, "version": version, **provenance,
            "locator": get_text(record.get("locator"), code, 256)}


def with_source_target(source, text):
    if not isinstance(text, str) or not text:
        return source
    for row in text.splitlines():
        row = " ".join(row.split())
        if not row or row.rstrip("：:") in SECTION_HEADINGS:
            continue
        target = row[:72].rstrip()
        # 英文和数字边界不能截在词中，浏览器按完整词匹配文本片段。
        if len(row) > 72 and re.match(r"[A-Za-z0-9]", row[72]):
            target = re.sub(r"[A-Za-z0-9]+$", "", target).rstrip()
        if target and not any(0xD800 <= ord(character) <= 0xDFFF for character in target):
            return {**source, "target_text": target}
    return source


def case_effective_status(record):
    effective = record.get("effective_status")
    if isinstance(effective, str) and effective.strip():
        return get_text(effective.strip(), "INVALID_SOURCE_PROFILE", 160)
    disposition = record.get("disposition")
    outcome = disposition.get("text") if isinstance(disposition, dict) else None
    if isinstance(outcome, str) and FINAL_DISPOSITION.search(outcome):
        return "FINAL"
    return None


def parse_date(value, code):
    return invoke_skill("F8", "date", value, code)


def _parse_date(value, code):
    text = get_text(value, code, 10)
    try:
        result = date.fromisoformat(text)
    except ValueError:
        raise HarnessError(code) from None
    require(result.isoformat() == text, code)
    return result


def _compact(text):
    return "".join(char for char in text if not char.isspace())


def _quote_spans(raw, pieces):
    indices = [index for index, char in enumerate(raw) if not char.isspace()]
    source = "".join(raw[index] for index in indices)
    spans, cursor = [], 0
    for piece in pieces:
        begin = source.find(piece, cursor)
        if begin < 0:
            return None
        if source.find(piece, begin + 1) >= 0:
            return []
        cursor = begin + len(piece)
        start, end = indices[begin], indices[cursor - 1] + 1
        spans.append({"start": start, "end": end, "quote": raw[start:end], "unit": "unicode_codepoint"})
    return spans


def compare_text(record, mode, asserted):
    code = "INVALID_SOURCE_PROFILE"
    raw = get_text(record.get("text"), code, 120_000)
    required = record.get("required_terms", [])
    require(isinstance(required, list) and len(required) <= 30, code)
    terms = [_compact(get_text(item, code, 500)) for item in required]
    text = _compact(asserted)
    if mode == "paraphrase":
        approved = record.get("reviewed_paraphrases", [])
        require(isinstance(approved, list) and len(approved) <= 50, code)
        if text not in {_compact(get_text(item, code, 4000)) for item in approved}:
            return {"status": "REVIEW_PARAPHRASE", "spans": []}
        return invoke_skill("F9", "quote", raw, {"status": "VERIFIED_PARAPHRASE",
                            "spans": [{"start": 0, "end": len(raw), "quote": raw, "unit": "unicode_codepoint"}]})

    pieces = [text] if mode == "quote" else re.split(r"…+|\.{3,}", text)
    pieces = [piece for piece in pieces if piece]
    if not pieces or (mode == "excerpt" and not terms):
        return {"status": "REVIEW_EXCERPT", "spans": []}
    if any(not any(term in piece for piece in pieces) for term in terms):
        return {"status": "QUALIFIER_OMITTED", "spans": []}
    spans = _quote_spans(raw, pieces)
    if spans is None:
        return {"status": "QUOTE_MISMATCH", "spans": []}
    if not spans:
        return {"status": "AMBIGUOUS_LOCATION", "spans": []}
    return invoke_skill("F9", "quote", raw, {"status": "VERIFIED_QUOTE", "spans": spans})
