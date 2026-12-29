import json
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from .evidence_fields import (
    LOCATIONS,
    compact,
    observation_key,
    requested_record_field,
    title_key,
)
from .evidence_fields import assertions as extract_assertions
from .index import CANDIDATE_LIMIT, Evidence, SearchResult, normalize
from .judgment_facts import verify_judgment
from .legal import legal_question, verify_legal

_REFERENCE = re.compile(r"补充|变更|附件|附录|副本|修订|更正|作废")
_PAYMENT_COLUMNS = (
    {"项目编号", "项目号", "合同编号", "合同号"},
    {"款项阶段", "款项类型", "付款阶段", "款项"},
    {"结算状态", "支付状态", "付款状态", "确认状态"},
)
_PAYMENT_STATES = {
    "已支付",
    "待支付",
    "未支付",
    "已付款",
    "待付款",
    "未付款",
    "已结算",
    "待结算",
    "未结算",
    "暂缓",
    "已确认",
    "待确认",
    "未确认",
}
_RECORD_EVENTS = {"复验", "复核", "检测", "维修", "巡检", "验收", "交接"}
_SCHEMA = """
CREATE INDEX evidence_source_position ON evidence(source, position);
CREATE TABLE evidence_record (
    evidence_id INTEGER PRIMARY KEY REFERENCES evidence(id),
    record_key TEXT NOT NULL,
    title TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('prose','table')),
    is_reference INTEGER NOT NULL CHECK(is_reference IN (0,1))
);
CREATE INDEX evidence_record_key ON evidence_record(record_key);
CREATE TABLE evidence_assertion (
    evidence_id INTEGER NOT NULL REFERENCES evidence(id),
    field TEXT NOT NULL,
    owner TEXT NOT NULL,
    qualifier TEXT NOT NULL,
    value TEXT NOT NULL,
    start INTEGER NOT NULL CHECK(start >= 0),
    end INTEGER NOT NULL CHECK(end > start)
);
CREATE INDEX evidence_assertion_fragment ON evidence_assertion(evidence_id, field);
CREATE INDEX evidence_assertion_value ON evidence_assertion(field, value);
CREATE TABLE evidence_cell (
    evidence_id INTEGER NOT NULL REFERENCES evidence(id),
    column_number INTEGER NOT NULL CHECK(column_number >= 0),
    label TEXT NOT NULL,
    start INTEGER NOT NULL CHECK(start >= 0),
    end INTEGER NOT NULL CHECK(end > start),
    PRIMARY KEY(evidence_id, column_number, label)
);
"""
_ASSERTIONS_FOR_RECORD = """
    SELECT a.field, a.owner, a.qualifier, a.value
    FROM evidence e
    JOIN evidence_record r ON r.evidence_id = e.id
    JOIN evidence_assertion a ON a.evidence_id = e.id
    WHERE e.source = ? AND r.record_key = ? AND a.field IN (?, 'observation')
"""
_LOCATION = """
    WITH owners AS (
        SELECT DISTINCT e.source, r.record_key
        FROM evidence_assertion a
        JOIN evidence e ON e.id = a.evidence_id
        JOIN evidence_record r ON r.evidence_id = e.id
        WHERE a.field = 'identifier' AND a.value = ?1 AND r.is_reference = 0
    ),
    unique_owner AS (
        SELECT MIN(source) AS source, MIN(record_key) AS record_key
        FROM owners HAVING COUNT(*) = 1
    )
    SELECT e.source, e.position, e.pages, e.body, e.normalized_body, a.value
    FROM unique_owner o
    JOIN evidence e ON e.source = o.source
    JOIN evidence_record r ON r.evidence_id = e.id AND r.record_key = o.record_key
    JOIN evidence_assertion a ON a.evidence_id = e.id
    WHERE a.field = ?2 AND (?3 IS NULL OR e.source = ?3)
      AND NOT EXISTS (
          SELECT 1 FROM evidence_assertion conflicting
          JOIN evidence sibling ON sibling.id = conflicting.evidence_id
          JOIN evidence_record sr ON sr.evidence_id = sibling.id
          WHERE conflicting.field = 'identifier' AND conflicting.value <> ?1
            AND sibling.source = o.source AND sr.record_key = o.record_key
      )
    ORDER BY e.id
"""


@dataclass(frozen=True)
class Cell:
    column: int
    label: str
    start: int
    end: int


@dataclass(frozen=True)
class Record:
    key: str
    title: str = ""
    kind: str = "prose"
    cells: tuple[Cell, ...] = ()


def initialize(db):
    db.executescript(_SCHEMA)


def store(db, evidence_id, evidence, record):
    is_reference = bool(
        _REFERENCE.search(normalize(evidence.source + " " + record.title))
    )
    db.execute(
        "INSERT INTO evidence_record VALUES (?, ?, ?, ?, ?)",
        (evidence_id, record.key, record.title, record.kind, is_reference),
    )
    if record.kind == "table":
        db.executemany(
            "INSERT INTO evidence_cell VALUES (?, ?, ?, ?, ?)",
            (
                (evidence_id, cell.column, cell.label, cell.start, cell.end)
                for cell in record.cells
            ),
        )
        return
    db.executemany(
        "INSERT INTO evidence_assertion VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            (
                evidence_id,
                fact.field,
                fact.owner,
                fact.qualifier,
                fact.value,
                fact.start,
                fact.end,
            )
            for fact in extract_assertions(evidence.text)
        ),
    )


def candidate_structure(db, evidence_id, text):
    """返回单条索引原文上的结构候选，调用方须另行判断证据及事实语义。"""
    record = db.execute("SELECT record_key, title, kind, is_reference FROM evidence_record WHERE evidence_id = ?",
                        (evidence_id,)).fetchone()
    if record is None:
        return {}
    rows = []
    for table, columns in (("evidence_assertion", "field, owner, qualifier, value, start, end"),
                           ("evidence_cell", "column_number, label, start, end")):
        entries = []
        for row in db.execute(f"SELECT {columns} FROM {table} WHERE evidence_id = ? ORDER BY start, end, {columns}",
                              (evidence_id,)):
            start, end = row["start"], row["end"]
            if 0 <= start < end <= len(text):
                entries.append(dict(row) | {"quote": text[start:end]})
        rows.append(entries)
    return {"record": dict(record), "assertions": rows[0], "cells": rows[1]}


def _candidate_rows(db, candidates, columns, joins, *extra):
    if not candidates:
        return ()
    keys = [(item.source, item.position, item.text) for item in candidates]
    placeholders = ", ".join("(?, ?, ?)" for _ in keys)
    params = [value for key in keys for value in key]
    return db.execute(
        f"""
        WITH candidate(source, position, body) AS (VALUES {placeholders})
        SELECT e.source, e.position, e.body, {columns}
        FROM candidate c
        JOIN evidence e ON e.source = c.source AND e.position = c.position AND e.body = c.body
        {joins}
        """,
        (*params, *extra),
    )


def _read_assertions(db, candidates, field):
    rows = _candidate_rows(
        db,
        candidates,
        "r.record_key, r.title, a.owner, a.qualifier, a.value",
        """
        JOIN evidence_record r ON r.evidence_id = e.id
        JOIN evidence_assertion a ON a.evidence_id = e.id
        WHERE a.field = ?
        """,
        field,
    )
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["source"], row["position"], row["body"]].append(row)
    return grouped


def _explicit_owner(asked, declared):
    return bool(asked) and declared.startswith(asked)


def _names(fact):
    return title_key(fact["title"]), title_key(PurePosixPath(fact["source"]).stem)


def _matches_scope(scope, names):
    if any(scope in name for name in names):
        return True
    if scope.endswith("维修记录"):
        stem = re.escape(scope.removesuffix("记录"))
        pattern = rf"{stem}(?:回执|回单|单|报告|和复核单)"
        return any(re.search(pattern, name) for name in names)
    return False


def _record_facts(db, fact, request, seen):
    key = (fact["source"], fact["record_key"])
    if key not in seen:
        assertions = db.execute(
            _ASSERTIONS_FOR_RECORD, (*key, request.field)
        ).fetchall()
        declarations = {
            (row["owner"], row["qualifier"], row["value"])
            for row in assertions
            if row["field"] == request.field
            and row["qualifier"] == request.qualifier
            and (not request.event or request.event in row["value"])
        }
        observed = {
            observation_key(row["value"])
            for row in assertions
            if row["field"] == "observation"
        }
        seen[key] = declarations, observed
    return seen[key]


def _record_owner(db, fact, request, seen):
    declarations, observed = _record_facts(db, fact, request, seen)
    if len(declarations) != 1:
        return False
    named_owner = any(request.owner in name for name in _names(fact))
    if not request.owner:
        return bool(request.scope)
    if (
        request.field == "action"
        and not fact["owner"]
        and any(request.owner.endswith(event) for event in _RECORD_EVENTS)
    ):
        return named_owner
    if request.field in {"action", "email", "inspector"} or fact["owner"] != compact(
        fact["value"]
    ):
        return False
    if named_owner:
        return True
    return (
        request.field == "cause"
        and len(observed) == 1
        and observation_key(request.owner) in next(iter(observed))
    )


def _supports(db, request, fact, seen):
    if fact["qualifier"] != request.qualifier:
        return False
    if request.scope and not _matches_scope(request.scope, _names(fact)):
        return False
    if request.event and request.event not in fact["value"]:
        return False
    if request.field == "rate":
        return bool(request.qualifier)
    if _explicit_owner(request.owner, fact["owner"]):
        return True
    if request.qualifier in {"upper", "lower"} and request.owner and fact["owner"]:
        if fact["owner"].endswith(request.owner):
            return True
        return (
            request.owner.endswith(fact["owner"])
            and any(request.owner in name for name in _names(fact))
            and len(_record_facts(db, fact, request, seen)[0]) == 1
        )
    if request.field in {"review", "cause", "action", "email", "inspector"}:
        return _record_owner(db, fact, request, seen)
    return False


def _payment(db, request, candidates, limit):
    cells = defaultdict(list)
    for row in _candidate_rows(
        db,
        candidates,
        "x.label, x.column_number, substr(e.body,x.start + 1,x.end - x.start) AS value",
        "JOIN evidence_cell x ON x.evidence_id = e.id",
    ):
        cells[row["source"], row["position"], row["body"]].append(
            (normalize(row["label"]), row["column_number"], normalize(row["value"]))
        )
    matched = []
    found_states = set()
    for item in candidates:
        row = cells.get((item.source, item.position, item.text), ())
        grouped = [
            {(column, value) for label, column, value in row if label in labels}
            for labels in _PAYMENT_COLUMNS
        ]
        if any(len(values) != 1 for values in grouped):
            continue
        columns, values = zip(*(next(iter(entry)) for entry in grouped), strict=True)
        code, stage, state = values
        if (
            len(set(columns)) == 3
            and code == request.code
            and stage == request.qualifier
            and state in _PAYMENT_STATES
        ):
            matched.append(item)
            found_states.add(state)
    return SearchResult(candidates, matched[:limit] if len(found_states) == 1 else [])


def _numbered_location(db, request, candidates, limit, source, phrases):
    if not request.code:
        return SearchResult(candidates, [])
    field = "卸货位置" if request.field == "卸货位" else request.field
    rows = db.execute(_LOCATION, (request.code, field, source)).fetchall()
    if len({row["value"] for row in rows}) != 1:
        return SearchResult(candidates, [])
    matched = list(
        dict.fromkeys(
            Evidence(
                row["source"],
                row["position"],
                tuple(json.loads(row["pages"])),
                row["body"],
            )
            for row in rows
            if all(phrase in row["normalized_body"] for phrase in phrases)
        )
    )[:limit]
    candidates = list(dict.fromkeys([*matched, *candidates]))[:CANDIDATE_LIMIT]
    return SearchResult(candidates, matched)


def verify(db, baseline, query, limit, source):
    phrases = [normalize(item) for item in re.findall(r'"([^"]*)"', query)]
    question = re.sub(r'"[^"]*"', " ", query)
    legal = legal_question(question)
    request = None if legal else requested_record_field(question)
    if legal or request is None:
        candidates = list(dict.fromkeys(baseline.candidates))
        rows = list(
            _candidate_rows(
                db,
                candidates,
                "r.title, x.column_number, x.label, substr(e.body,x.start+1,x.end-x.start) AS cell_value",
                "JOIN evidence_record r ON r.evidence_id=e.id LEFT JOIN evidence_cell x ON x.evidence_id=e.id",
            )
        )
        result = (
            verify_legal(question, candidates, rows, limit, source)
            if legal
            else baseline
        )
        titles = {
            (row["source"], row["position"], row["body"]): row["title"] for row in rows
        }
        return verify_judgment(question, result, candidates, titles, limit, db, phrases=phrases)
    candidates = list(dict.fromkeys(baseline.candidates))
    if re.fullmatch(LOCATIONS, request.field):
        return _numbered_location(db, request, candidates, limit, source, phrases)
    if request.field == "payment":
        return _payment(db, request, candidates, limit)
    claims = _read_assertions(db, candidates, request.field)
    matched = []
    values = set()
    verified_records = {}
    for item in candidates:
        for fact in claims.get((item.source, item.position, item.text), ()):
            if _supports(db, request, fact, verified_records):
                values.add(compact(fact["value"]))
                matched.append(item)
    if len(values) != 1:
        matched = []
    return SearchResult(candidates, list(dict.fromkeys(matched))[:limit])
