from datetime import date

from evidence_harness.core.review_contracts import (
    _Anchor, _AuthorizedSnapshot, _Check, _MaterialScope, _Period, _Requirement, _ReviewedRequest,
    _SnapshotRef, _ProcedureSource,
)
from evidence_harness.core.contracts import (
    MAX_EVIDENCE, Document, Evidence, HarnessError, get_array, get_object, get_text, read_json, read_locator, require,
)
from evidence_harness.core.material_kinds import PROCEDURE_SOURCE_KINDS


SNAPSHOT_FIELDS = ("case_id", "snapshot_id", "document_version", "parse_version", "rule_version")
MATERIAL_FIELDS = ("subject", "matter", "account", "channel")
REQUIREMENT_FIELDS = MATERIAL_FIELDS + ("document_id", "document_version", "evidence_id")


def fields(value, code, required, optional=()):
    item = get_object(value, code)
    require(set(required) <= set(item) <= set(required) | set(optional), code)
    return item


def version(value, code):
    require(type(value) is int and value == 1, code)


def bounded_int(value, code, low, high):
    require(type(value) is int and low <= value <= high, code)
    return value


def optional_text(item, name, code):
    value = item.get(name, "")
    return "" if value == "" else get_text(value, code, 500)


def snapshot_ref(value, code):
    item = fields(value, code, SNAPSHOT_FIELDS)
    return _SnapshotRef(*(get_text(item[key], code, 160) for key in SNAPSHOT_FIELDS))


def require_snapshot_fragment(authority, fragment, anchor=None):
    if anchor is not None:
        code = "INVALID_FRAGMENT_ANCHOR"
        span = fields(anchor, code, ("start", "end"))
        start = bounded_int(span["start"], code, 0, len(authority.text))
        end = bounded_int(span["end"], code, start + 1, len(authority.text))
        require(authority.text[start:end] == fragment, "FRAGMENT_ANCHOR_MISMATCH")
        return start
    start = authority.text.find(fragment)
    require(start >= 0, "FRAGMENT_NOT_IN_SNAPSHOT")
    require(authority.text.find(fragment, start + 1) < 0, "AMBIGUOUS_SNAPSHOT_FRAGMENT")
    return start


def period(value, code):
    item = fields(value, code, ("first", "last"))
    parsed = []
    for key in ("first", "last"):
        text = get_text(item[key], code, 10)
        try:
            day = date.fromisoformat(text)
        except ValueError:
            raise HarnessError(code) from None
        require(day.isoformat() == text, code)
        parsed.append(day)
    require(parsed[0] <= parsed[1], code)
    return _Period(*parsed)


def load_authority(path, catalog):
    code = "INVALID_SERVICE_SNAPSHOT"
    item = fields(read_json(path, code), code, ("schema_version", "snapshot", "text", "materials"),
                  ("complete_periods", "procedure_sources"))
    version(item["schema_version"], code)
    ref = snapshot_ref(item["snapshot"], code)
    require(ref.case_id == catalog.case_id, "CASE_SCOPE_MISMATCH")
    text = get_text(item["text"], code, 100_000)
    documents = {doc.document_id: doc for doc in catalog.by_path.values()}
    materials = {}
    for row in get_array(item["materials"], code, 500):
        row = fields(row, code, ("document_id", "document_version", "kind"), MATERIAL_FIELDS)
        key = get_text(row["document_id"], code, 500)
        doc = documents.get(key)
        require(doc is not None and doc.document_version == row["document_version"] and key not in materials,
                "CATALOG_SCOPE_MISMATCH")
        materials[key] = _MaterialScope(
            doc, get_text(row["kind"], code, 60),
            **{field: optional_text(row, field, code) for field in MATERIAL_FIELDS},
        )
    require(materials.keys() == documents.keys(), "CATALOG_SCOPE_MISMATCH")
    by_source = {}
    for row in get_array(item.get("complete_periods", []), code, 500):
        row = fields(row, code, ("evidence_id", "period"))
        evidence = catalog.initial.get(get_text(row["evidence_id"], code, 160))
        require(evidence is not None, code)
        material = materials[evidence.document.document_id]
        key = evidence.source_key()
        require(bool(material.account and material.channel) and key not in by_source, code)
        by_source[key] = period(row["period"], code)
    procedure_sources = {}
    procedure_documents = {}
    for row in get_array(item.get("procedure_sources", []), code, 500):
        row = fields(row, code, ("evidence_id", "document_id", "document_version", "path", "kind", "locator", "text"), MATERIAL_FIELDS)
        key = get_text(row["evidence_id"], code, 160)
        doc = Document(get_text(row["document_id"], code, 500), get_text(row["document_version"], code, 500),
                       get_text(row["path"], code, 500))
        require(key not in procedure_sources and key not in catalog.initial, code)
        require(doc.document_id not in documents or documents[doc.document_id] == doc, "CATALOG_SCOPE_MISMATCH")
        require(procedure_documents.setdefault(doc.document_id, doc) == doc, "CATALOG_SCOPE_MISMATCH")
        kind = get_text(row["kind"], code, 60)
        require(kind in PROCEDURE_SOURCE_KINDS, code)
        if kind == "机构仲裁规则":
            require(doc.document_id not in documents, "CATALOG_SCOPE_MISMATCH")
        item_scope = _MaterialScope(doc, kind,
                                    **{field: optional_text(row, field, code) for field in MATERIAL_FIELDS})
        evidence = Evidence(key, doc, read_locator(row["locator"], code), get_text(row["text"], code))
        procedure_sources[key] = _ProcedureSource(evidence, item_scope)
    return _AuthorizedSnapshot(ref, text, materials, by_source, procedure_sources)


def reviewed_request(value):
    code = "INVALID_REQUEST"
    item = fields(value, code, ("schema_version", "snapshot", "checks"), ("initial_evidence_ids",))
    version(item["schema_version"], code)
    checks = []
    for row in get_array(item["checks"], code, 50):
        row = fields(row, code, ("check_id", "statement", "anchors", "requirements"))
        anchors = []
        for span in get_array(row["anchors"], code, 20):
            span = fields(span, code, ("start", "end", "quote"))
            start = bounded_int(span["start"], code, 0, 200_000)
            end = bounded_int(span["end"], code, start + 1, 200_000)
            anchors.append(_Anchor(start, end, get_text(span["quote"], code)))
        requirements = [source_requirement(req) for req in get_array(row["requirements"], code, 10)]
        require(bool(anchors and requirements), code)
        checks.append(_Check(get_text(row["check_id"], code, 160), get_text(row["statement"], code),
                             tuple(anchors), tuple(requirements)))
    require(bool(checks) and sum(len(check.requirements) for check in checks) <= 50, code)
    initial = tuple(get_text(key, code, 160)
                    for key in get_array(item.get("initial_evidence_ids", []), code, MAX_EVIDENCE))
    return _ReviewedRequest(snapshot_ref(item["snapshot"], code), tuple(checks), initial)


def source_requirement(value):
    code = "INVALID_SOURCE_REQUIREMENT"
    item = fields(value, code, ("requirement_id", "purpose", "kinds"),
                  REQUIREMENT_FIELDS + ("necessary", "period", "complete_period", "evidence_fields"))
    kinds = tuple(get_text(kind, code, 60) for kind in get_array(item["kinds"], code, 20))
    evidence_fields = get_object(item.get("evidence_fields", {}), code)
    require(len(evidence_fields) <= 8, code)
    requirement = _Requirement(
        get_text(item["requirement_id"], code, 160), get_text(item["purpose"], code, 500), kinds,
        necessary=item.get("necessary", True),
        period=period(item["period"], code) if "period" in item else None,
        complete_period=item.get("complete_period", False),
        evidence_fields=tuple(evidence_fields.items()),
        **{field: optional_text(item, field, code) for field in REQUIREMENT_FIELDS},
    )
    requirement.validate()
    return requirement
