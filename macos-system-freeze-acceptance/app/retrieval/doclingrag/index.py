import json
import re
import sqlite3
import unicodedata
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .matching import (
    field_matches,
    interpret,
    requested_cells,
    requested_fee,
    scope_matches,
)
from .targets import requested_target
from .source_relevance import disallowed_sources

INDEX_ID = 0x444C5247
INDEX_VERSION = 1
STRUCTURED_INDEX_VERSION = 2
CANDIDATE_LIMIT = 40
DEFAULT_LIMIT = 5
MIN_LEXICAL_COVERAGE = 0.62
MIN_FIELD_COVERAGE = 0.25
MAX_QUERY_LENGTH = 512

_HAN = re.compile(r"([\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af]+)")
_WORD = re.compile(r"[^\W_]+(?:[-._/][^\W_]+)*")
_EXACT_TERM = re.compile(r"(?=[a-z0-9._/-]*[0-9])[a-z0-9]+(?:[-._/][a-z0-9]+)*\Z")
_ACRONYM = re.compile(r"(?<![a-zA-Z0-9._/-])[A-Z]{2,8}(?![a-zA-Z0-9._/-])")
_GROUPED_NUMBER = re.compile(r"(?<!\d)\d{1,3}(?:,\d{3})+(?!\d)")
_OCR_DECIMAL = re.compile(r"[0-9]+ *\. *[0-9]+")
_FIELDS_PRESENT = "dlgfieldscope"
_FIELD_PREFIX = "dlgcol"
_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "authors",
        "did",
        "for",
        "how",
        "in",
        "is",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "请问",
        "请查",
        "查询",
        "一下",
        "什么",
        "多少",
        "哪里",
        "如何",
        "怎么",
        "哪个",
        "哪些",
        "我想",
        "知道",
    ]
)

_SCHEMA = """
CREATE TABLE evidence (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    position TEXT NOT NULL,
    pages TEXT NOT NULL,
    body TEXT NOT NULL,
    normalized_body TEXT NOT NULL
);
CREATE VIRTUAL TABLE terms USING fts5(
    body, context, tokenize="unicode61 remove_diacritics 0 tokenchars '-._/'"
);
"""


@dataclass(frozen=True)
class Evidence:
    source: str
    position: str
    pages: tuple[int, ...]
    text: str
    context: str = ""
    fields: tuple[str, ...] | None = None

    @property
    def citation(self) -> str:
        return f"{self.source} · {self.position}"


@dataclass(frozen=True)
class SearchResult:
    candidates: list[Evidence]
    matches: list[Evidence]


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.translate(str.maketrans("‐‑‒–−", "-----"))
    return " ".join(text.split())


def _tokens(text: str, *, index_single_han: bool = False) -> list[str]:
    parts = _HAN.split(
        _GROUPED_NUMBER.sub(lambda m: m[0].replace(",", ""), normalize(text))
    )
    tokens = []
    for i, part in enumerate(parts):
        if i % 2:
            tokens.extend(part[j : j + 2] for j in range(len(part) - 1))
            if index_single_han or len(part) == 1:
                tokens.extend(part)
        else:
            tokens.extend(_WORD.findall(part))
    return tokens


def initialize(db: sqlite3.Connection, *, version: int = INDEX_VERSION) -> None:
    if version not in (INDEX_VERSION, STRUCTURED_INDEX_VERSION):
        raise ValueError("索引版本须为 1 或 2。")
    try:
        db.executescript(_SCHEMA)
    except sqlite3.OperationalError as exc:
        if "no such module: fts5" in str(exc):
            raise ValueError("当前 Python 的 SQLite 缺少 FTS5。") from exc
        raise
    db.execute(f"PRAGMA application_id = {INDEX_ID}")
    if version == STRUCTURED_INDEX_VERSION:
        from . import evidence_v2

        evidence_v2.initialize(db)
    db.execute(f"PRAGMA user_version = {version}")


def add_evidence(db: sqlite3.Connection, items, *, structured: bool = False) -> int:
    if structured:
        from .evidence_v2 import store

    count = 0
    for entry in items:
        if structured:
            item, record = entry
        else:
            item = entry
        body_terms = _tokens(item.text, index_single_han=True)
        if item.pages and item.source.lower().endswith(".pdf") and _is_table(
            item.source, item.position, item.text
        ):
            # 保留原词项供引号查询使用，只给单元格内的断开小数补一个检索词。
            for cell in map(normalize, item.text.split("\t")):
                if " " in cell and _OCR_DECIMAL.fullmatch(cell):
                    decimal = cell.replace(" ", "")
                    if decimal not in body_terms:
                        body_terms.append(decimal)
        if not body_terms:
            continue
        row = db.execute(
            "INSERT INTO evidence(source, position, pages, body, normalized_body) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                item.source,
                item.position,
                json.dumps(item.pages),
                item.text,
                normalize(item.text),
            ),
        )
        context_terms = [
            term
            for term in _tokens(item.context, index_single_han=True)
            if term != _FIELDS_PRESENT and not term.startswith(_FIELD_PREFIX)
        ]
        if item.fields is not None:
            context_terms.append(_FIELDS_PRESENT)
            context_terms.extend(
                _field_token(term) for field in item.fields for term in _tokens(field)
            )
        db.execute(
            "INSERT INTO terms(rowid, body, context) VALUES (?, ?, ?)",
            (
                row.lastrowid,
                " ".join(body_terms),
                " ".join(context_terms),
            ),
        )
        if structured:
            store(db, row.lastrowid, item, record)
        count += 1
    return count


@contextmanager
def open_index(path: Path):
    if not path.is_file():
        raise ValueError(f"找不到索引文件\u3002{path}")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        db.row_factory = sqlite3.Row
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if app_id != INDEX_ID or version not in (
            INDEX_VERSION,
            STRUCTURED_INDEX_VERSION,
        ):
            raise ValueError("索引格式无法识别，请用当前版本重新建库。")
        yield db
    finally:
        db.close()


def _is_table(source: str, position: str, text: str) -> bool:
    return "\t" in text and (
        "#/tables/" in position or source.lower().endswith((".csv", ".xlsx"))
    )


def _matches_header(header: str, terms: set[str]) -> bool:
    return any(set(_tokens(alias)) <= terms for alias in header.split("|") if alias)


def _field_token(token: str) -> str:
    return _FIELD_PREFIX + token.encode("utf-8").hex()


def _matches_field_header(header: str, terms: set[str]) -> bool:
    if _FIELDS_PRESENT not in terms:
        return _matches_header(header, terms)
    return any(
        {_field_token(term) for term in _tokens(alias)} <= terms
        for alias in header.split("|")
        if alias
    )


def search(
    db: sqlite3.Connection,
    query: str,
    limit: int = DEFAULT_LIMIT,
    source: str | None = None,
    *,
    encoder=None,
    reranker=None,
) -> SearchResult:
    structured = (
        db.execute("PRAGMA user_version").fetchone()[0] == STRUCTURED_INDEX_VERSION
    )
    baseline = _search(
        db,
        query,
        limit,
        source,
        encoder=encoder,
        reranker=reranker,
        recover_location=not structured,
        match_masked_amounts=structured,
    )
    if not structured:
        return baseline
    from .evidence_v2 import verify

    result = verify(
        db, baseline, query.replace("“", '"').replace("”", '"'), limit, source
    )
    excluded = set(disallowed_sources(db, query, source))
    return SearchResult([item for item in result.candidates if item.source not in excluded],
                        [item for item in result.matches if item.source not in excluded])


def search_document(
    db: sqlite3.Connection,
    query: str,
    limit: int = DEFAULT_LIMIT,
    source: str | None = None,
    *,
    encoder=None,
    reranker=None,
) -> SearchResult:
    """正式文书原文召回，新索引使用回填投影，旧索引使用原始证据行。"""
    if not query.strip():
        raise ValueError("待检索文书原文不能为空。")
    if not 1 <= limit <= 20:
        raise ValueError("返回条数须为 1–20。")
    from .rag import search_document as raw_search

    return raw_search(db, query, limit, source, encoder, reranker)


def _search(
    db: sqlite3.Connection,
    query: str,
    limit: int = DEFAULT_LIMIT,
    source: str | None = None,
    *,
    encoder=None,
    reranker=None,
    recover_location: bool = True,
    match_masked_amounts: bool = False,
) -> SearchResult:
    if not query.strip() or len(query) > MAX_QUERY_LENGTH:
        raise ValueError(f"查询须包含 1–{MAX_QUERY_LENGTH} 个字符。")
    if not 1 <= limit <= 20:
        raise ValueError("返回条数须为 1–20。")
    query = query.replace("“", '"').replace("”", '"')
    if query.count('"') % 2:
        raise ValueError("查询中的双引号须成对。")
    phrases = [normalize(phrase) for phrase in re.findall(r'"([^"]*)"', query)]
    if "" in phrases:
        raise ValueError("双引号内须有文字。")
    raw_focus = re.sub(r'"[^"]*"', " ", query)
    unquoted = normalize(raw_focus)
    intent = interpret(unquoted)
    target = requested_target(unquoted)
    fee = requested_fee(unquoted) if target is None else None
    focus = set(_tokens(intent.focus)) - _STOP
    literal_terms = set(_tokens(" ".join(phrases)))
    tokens = focus | literal_terms | set(intent.table_roles)
    tokens = tokens or (set(_tokens(unquoted)) - _STOP if not intent.fields else set())
    if not tokens:
        return SearchResult([], [])

    # MATCH 中只使用分词器输出，输入值始终通过参数绑定。
    acronyms = (
        {word.lower() for word in _ACRONYM.findall(raw_focus)}
        if not raw_focus.isupper()
        else set()
    )
    exact_terms = sorted(
        {token for token in tokens if _EXACT_TERM.fullmatch(token)} | acronyms
    )
    expanded = tokens | {
        word for field in intent.fields for word in _tokens(field.alternatives)
    }
    expression = "(" + " OR ".join(f'"{token}"' for token in sorted(expanded)) + ")"
    amounts = {}
    if match_masked_amounts and re.search(r"谁|何人|哪一?家|哪一?方", unquoted):
        for number, unit in re.findall(
            r"(?<![a-z0-9.])(\d+(?:\.\d+)?)([亿万千百]?[元圆]|万某)", unquoted
        ):
            amounts.setdefault(number, set()).add(unit)
    aliases = {
        token: (
            {token, "x" + token, "xx" + token, "xxx" + token}
            if token in amounts
            else {token}
        )
        for token in exact_terms
    }
    for variants in aliases.values():
        expression += (
            " AND (" + " OR ".join(f'"{word}"' for word in sorted(variants)) + ")"
        )
    conditions = ["terms MATCH ?"]
    params = [expression]
    excluded = disallowed_sources(db, query, source)
    if source is not None:
        conditions.append("e.source = ?")
        params.append(source)
    if excluded:
        conditions.append("e.source NOT IN (" + ",".join("?" for _ in excluded) + ")")
        params.extend(excluded)
    for phrase in phrases:
        conditions.append("instr(e.normalized_body, ?) > 0")
        params.append(phrase)
    rows = db.execute(
        f"""
        SELECT e.id, e.source, e.position, e.pages, e.body, e.normalized_body, terms.body AS body_terms,
               terms.context AS context_terms
        FROM terms JOIN evidence AS e ON e.id = terms.rowid
        WHERE {" AND ".join(conditions)}
        ORDER BY bm25(terms, 1.0, 0.35), e.id
        LIMIT ?
        """,
        (*params, CANDIDATE_LIMIT),
    ).fetchall()
    if encoder:
        from .neural import fuse, semantic_ids

        by_id = {row["id"]: row for row in rows}
        dense = semantic_ids(db, encoder, query, source, phrases, CANDIDATE_LIMIT, excluded)
        extra = [n for n in dense if n not in by_id]
        if extra:
            marks = ",".join("?" for _ in extra)
            additions = db.execute(
                f"SELECT e.*, terms.body AS body_terms, terms.context AS context_terms "
                f"FROM evidence e JOIN terms ON terms.rowid=e.id WHERE e.id IN ({marks})",
                extra,
            )
            for row in additions:
                terms_present = set(row["body_terms"].split()) | set(
                    row["context_terms"].split()
                )
                if all(
                    not options.isdisjoint(terms_present)
                    for options in aliases.values()
                ):
                    by_id[row["id"]] = row
        ids = fuse(
            [r["id"] for r in rows], [n for n in dense if n in by_id], CANDIDATE_LIMIT
        )
        rows = [by_id[n] for n in ids]
    if reranker:
        from .neural import rerank

        rows = rerank(rows, reranker, query)
    anchors, parallel = requested_cells(
        unquoted,
        [
            "\t".join(normalize(cell) for cell in row["body"].split("\t"))
            for row in rows
            if _is_table(row["source"], row["position"], row["body"])
        ],
    )
    table_required = bool(intent.table_no or intent.table_roles)
    table_focused = (
        target is None
        and bool(anchors or parallel)
        and any(field.table_header for field in intent.fields)
    )
    roles = Counter(intent.table_roles)
    candidates = []
    matches = []
    seen = set()
    observations = {}
    for row in rows:
        evidence = Evidence(
            row["source"], row["position"], tuple(json.loads(row["pages"])), row["body"]
        )
        body_terms = row["body_terms"].split()
        context_terms = set(row["context_terms"].split())
        text = row["normalized_body"]
        if any(
            token not in body_terms
            and token not in context_terms
            and not re.search(r"(?<![a-z0-9])x{1,3}" + re.escape(token + unit), text)
            for token, units in amounts.items()
            for unit in units
        ):
            continue
        candidates.append(evidence)
        if not scope_matches(intent, normalize(evidence.source)) or any(
            variants.isdisjoint(body_terms) for variants in aliases.values()
        ):
            continue
        is_table = _is_table(evidence.source, evidence.position, evidence.text)
        if (table_required or table_focused) and not is_table:
            continue
        if is_table:
            cells = {normalize(cell) for cell in evidence.text.split("\t")}
            if anchors - cells:
                continue
            if parallel and parallel.isdisjoint(cells):
                continue
            if roles - Counter(body_terms):
                continue
            if intent.table_no and not re.search(
                rf"\btable {intent.table_no}\b", row["context_terms"]
            ):
                continue

        if target is not None:
            source_name = normalize(evidence.source)
            relevant = target.supported_by(
                text, row["context_terms"], source_name, _tokens
            )
            if (
                not relevant
                and target.labeled_field
                and target.anchors
                and not is_table
                and re.search(rf"^(?:{target.label})\s*[:为是]", text)
            ):
                from .recovery import record_observation

                observation_key = (evidence.source, evidence.pages)
                if observation_key not in observations:
                    observations[observation_key] = record_observation(
                        db, evidence, target.label
                    )
                relevant = target.supported_by(
                    text,
                    row["context_terms"],
                    source_name,
                    _tokens,
                    observations[observation_key],
                )
        elif fee is not None:
            relevant = fee.supported_by(text)
        elif intent.fields:
            fields_match = [
                field_matches(
                    field,
                    text,
                    is_table
                    and _matches_field_header(field.table_header, context_terms),
                )
                for field in intent.fields
            ]
            acceptable = (
                any(fields_match)
                if "分别" in unquoted and not is_table
                else all(fields_match)
            )
            covered = (focus or tokens).intersection(body_terms)
            relevant = acceptable and (
                (is_table and (anchors or parallel or exact_terms or roles))
                or (exact_terms and re.search(r"哪个字段|什么编号", unquoted))
                or ("分别" in unquoted and intent.scopes and covered)
                or len(covered) / len(focus or tokens) >= MIN_FIELD_COVERAGE
            )
        else:
            covered = (focus or tokens).intersection(body_terms)
            relevant = (phrases and not focus) or len(covered) / len(
                focus or tokens
            ) >= MIN_LEXICAL_COVERAGE
        key = (evidence.source, evidence.pages, text)
        if relevant and len(matches) < limit and key not in seen:
            matches.append(evidence)
            seen.add(key)
    if not matches and not phrases and target is None and fee is None:
        from .recovery import recover

        recovered = recover(db, unquoted, source, recover_location=recover_location)
        if recovered:
            candidates = list(dict.fromkeys([*recovered, *candidates]))[
                :CANDIDATE_LIMIT
            ]
            matches = recovered[:limit]
    return SearchResult(candidates, matches)
