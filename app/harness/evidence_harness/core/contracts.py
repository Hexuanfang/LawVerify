import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path


MAX_FRAGMENT = 4000
MAX_EVIDENCE = 20
MAX_CLAIMS = 10
TOP_K = 3


class HarnessError(Exception):
    def __init__(self, code, *, retryable=False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


def require(condition, code):
    if not condition:
        raise HarnessError(code)


def get_object(value, code):
    require(isinstance(value, dict), code)
    return value


def get_array(value, code, limit):
    require(isinstance(value, list) and len(value) <= limit, code)
    return value


def get_text(value, code, limit=MAX_FRAGMENT):
    require(isinstance(value, str) and 0 < len(value) <= limit and value.strip(), code)
    # JSON 中的未配对代理字符无法安全写出 UTF-8。
    require(not any(0xD800 <= ord(char) <= 0xDFFF for char in value), code)
    return value


def exact_span(text, item, code):
    item = get_object(item, code)
    start, end = item.get("start"), item.get("end")
    quote = get_text(item.get("quote"), code)
    require(type(start) is int and type(end) is int and 0 <= start < end <= len(text), code)
    require(text[start:end] == quote, code)
    return {"start": start, "end": end, "quote": quote}


def read_json(path, code, limit=2_000_000):
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(limit + 1)
        require(len(data) <= limit, code)
        return json.loads(data.decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        raise HarnessError(code) from None


@dataclass(frozen=True)
class Document:
    document_id: str
    document_version: str
    path: str


@dataclass(frozen=True)
class Evidence:
    evidence_id: str
    document: Document
    locator: dict
    text: str

    def public(self):
        return {
            "evidence_id": self.evidence_id,
            "document_id": self.document.document_id,
            "document_version": self.document.document_version,
            "locator": self.locator,
            "text": self.text,
        }

    def source_key(self):
        return (
            self.document.document_id, self.document.document_version,
            json.dumps(self.locator, sort_keys=True, ensure_ascii=True, separators=(",", ":")),
            self.text,
        )


def read_locator(value, code):
    value = get_object(value, code)
    if set(value) == {"line_start", "line_end"}:
        start, end = value["line_start"], value["line_end"]
        require(type(start) is int and type(end) is int and 1 <= start <= end, code)
    elif set(value) == {"location"}:
        anchor = get_object(value["location"], code)
        require(0 < len(json.dumps(anchor, ensure_ascii=True)) <= 8192 and bool(anchor), code)
    else:
        require(bool(value) and set(value) <= {"page", "paragraph"}, code)
        if "page" in value:
            require(type(value["page"]) is int and value["page"] > 0, code)
        if "paragraph" in value:
            get_text(value["paragraph"], code, 300)
    return value


@dataclass(frozen=True)
class Catalog:
    case_id: str
    by_path: dict[str, Document]
    initial: dict[str, Evidence]

    @classmethod
    def load(cls, path):
        code = "INVALID_CASE_CATALOG"
        data = get_object(read_json(path, code), code)
        require(type(data.get("schema_version")) is int and data["schema_version"] == 1, code)
        case_id = get_text(data.get("case_id"), code, 160)
        by_path, by_id, initial = {}, {}, {}
        for row in get_array(data.get("documents"), code, 500):
            row = get_object(row, code)
            doc = Document(
                get_text(row.get("document_id"), code, 500),
                get_text(row.get("document_version"), code, 500),
                get_text(row.get("path"), code, 500),
            )
            require(doc.path not in by_path and doc.document_id not in by_id, code)
            by_path[doc.path] = by_id[doc.document_id] = doc
        for row in get_array(data.get("initial_evidence"), code, 500):
            row = get_object(row, code)
            evidence_id = get_text(row.get("evidence_id"), code, 160)
            doc = by_id.get(get_text(row.get("document_id"), code, 500))
            require(doc is not None and row.get("document_version") == doc.document_version, code)
            require(evidence_id not in initial, code)
            initial[evidence_id] = Evidence(
                evidence_id, doc, read_locator(row.get("locator"), code), get_text(row.get("text"), code),
            )
        return cls(case_id, by_path, initial)

    def request(self, value):
        code = "INVALID_INPUT"
        value = get_object(value, code)
        require(set(value) == {"schema_version", "fragment", "initial_evidence"}, code)
        require(type(value.get("schema_version")) is int and value["schema_version"] == 1, code)
        fragment = get_text(value.get("fragment"), code)
        evidence = {}
        for row in get_array(value.get("initial_evidence"), code, MAX_EVIDENCE):
            row = get_object(row, code)
            evidence_id = get_text(row.get("evidence_id"), code, 160)
            item = self.initial.get(evidence_id)
            require(item is not None and (len(row) == 1 or item.public() == row), "UNVERIFIED_INITIAL_EVIDENCE")
            evidence[item.source_key()] = item
        return fragment, list(evidence.values())

    def retrieved(self, row):
        code = "INVALID_SEARCH_RESULT"
        row = get_object(row, code)
        doc = self.by_path.get(get_text(row.get("path"), code, 500))
        require(doc is not None, "UNAUTHORIZED_SEARCH_RESULT")
        text = get_text(row.get("text"), code)
        anchor = (
            {"line_start": row.get("line_start"), "line_end": row.get("line_end")}
            if "line_start" in row else {"location": row.get("location")}
        )
        locator = read_locator(anchor, code)
        key = Evidence("", doc, locator, text).source_key()
        digest = sha256(json.dumps(key, ensure_ascii=True).encode("ascii")).hexdigest()
        evidence_id = "local-" + digest
        require(evidence_id not in self.initial or self.initial[evidence_id].source_key() == key, code)
        return Evidence(evidence_id, doc, locator, text)
