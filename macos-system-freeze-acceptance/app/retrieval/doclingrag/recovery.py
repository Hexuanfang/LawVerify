import json
import re
import sqlite3

from .index import _FIELDS_PRESENT, Evidence, _matches_field_header, normalize

_CODE = r"(?=[a-z0-9._/-]*[a-z])(?=[a-z0-9._/-]*\d)[a-z0-9]+(?:[-._/][a-z0-9]+)*"
_LOCATION = re.compile(
    rf"(?:(?:合同|协议)(?:编号|号)\s*:?\s*)?({_CODE})\s*的?\s*"
    r"(施工地点|交货地点|卸货位置|卸货位)\s*(?:在哪里|在哪儿?|在何处|是哪里|是什么)?"
)
_OWNER = re.compile(rf"^(?:合同|协议)(?:编号|号)\s*:\s*({_CODE})\s*(?=$|[。;,])")
_REFERENCE_DOCUMENT = re.compile(r"补充|变更|附件|副本|修订|更正|作废")
_OBSERVATION = re.compile(r"^(?:故障现象|报警现象|异常表现)\s*:\s*(.+)")
_WARRANTY = re.compile(
    r"(?:(?:整机|设备)的?)?(?:保修|质保)(?:期)?\s*(?:是)?"
    r"(?:从(?:哪(?:一)?天|什么时候|何时)(?:开始计算|开始算|算起|起算)|"
    r"起算(?:时间|日期|条件)?(?:是)?(?:什么|何时|哪天)?)"
)
_START = re.compile(
    r"^(?:(?:整机|设备)的?)?(?:保修期|质保期)[^。;]{0,26}?"
    r"(?:自|从)([^,。;]{1,36}?)(?:起计算|起算|起计|开始计算)"
)
_WHEN = r"(?:哪(?:一)?天|什么时候|何时)"
_SCHEDULE = re.compile(
    rf"联调(?:日期|时间)?\s*(?:原来|原本|原定)(?:是|为|在)?{_WHEN}"
    rf"(?:\s|[,?]|和|以及)*(?:现在|后来|调整后)(?:改|调整|变更)?(?:到|为|是)?{_WHEN}了?"
)
_DATE = r"\d{4}\s*(?:年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|[-/]\d{1,2}[-/]\d{1,2})(?!\d)"
_ORIGINAL_DATE = re.compile(
    rf"^联调(?:日期|时间)(?:原定|原计划)(?:为|于|在)?\s*({_DATE})"
)
_CHANGED_DATE = re.compile(
    rf"^联调(?:日期|时间)(?:调整为|改为|改到|变更为)\s*({_DATE})"
)
_TITLE = re.compile(
    r"(.{2,56}?)(采购合同|施工合同|合同|协议|补充通知|变更单|补充协议)$"
)
_MATERIAL = re.compile(
    rf"({_CODE})\s*(?:(?:对应)?的?\s*物料名称(?:是(?:什么|哪个))?|(?:是|对应)什么物料)"
)
_CODE_HEADERS = ("物料编号", "物料编码", "备件编号", "备件编码")
_NAME_HEADERS = ("物料名称", "备件名称")
_EMPTY_VALUES = {"", "-", "--", "—", "n/a", "未知", "待定", "待确认", "无", "未填写"}
_SHEET_ROW = re.compile(r"(工作表 .+) · 第 (\d+) 行")
_CSV_ROW = re.compile(r"第 (\d+) 条记录")

_SELECT = """
SELECT e.source, e.position, e.pages, e.body, t.context
FROM terms AS t JOIN evidence AS e ON e.id = t.rowid
"""


def recover(
    db: sqlite3.Connection,
    question: str,
    source: str | None,
    *,
    recover_location: bool = True,
) -> list[Evidence]:
    question = question.strip(" \t?。!！")
    match = _LOCATION.fullmatch(question)
    if match:
        return (
            _contract_location(db, *match.groups(), source) if recover_location else []
        )
    if _WARRANTY.fullmatch(question):
        clauses = {
            (item.source, normalize(match[1])): item
            for item in map(_as_evidence, _body_hits(db, '"保修" OR "质保"', source))
            if _prose(item)
            and (match := _START.match(normalize(item.text)))
            and not re.search(r"待定|待确认|未约定|另行|见附件", match[1])
        }
        return list(clauses.values()) if len(clauses) == 1 else []
    if _SCHEDULE.fullmatch(question):
        return _schedule(db, source)
    match = _MATERIAL.fullmatch(question)
    return _material_name(db, match[1], source) if match else []


def _as_evidence(row: sqlite3.Row) -> Evidence:
    return Evidence(
        row["source"], row["position"], tuple(json.loads(row["pages"])), row["body"]
    )


def _prose(item: Evidence) -> bool:
    return (
        item.source.lower().endswith((".pdf", ".docx"))
        and "#/tables/" not in item.position
    )


def _title(db: sqlite3.Connection, source: str) -> tuple[str, str] | None:
    row = db.execute(
        "SELECT body FROM evidence WHERE source = ? ORDER BY id LIMIT 1", (source,)
    ).fetchone()
    match = _TITLE.fullmatch(normalize(row["body"])) if row is not None else None
    return match.groups() if match else None


def _body_hits(db: sqlite3.Connection, expression: str, source: str | None = None):
    condition = " AND e.source = ?" if source is not None else ""
    params = (f"body : ({expression})",)
    if source is not None:
        params += (source,)
    return db.execute(
        _SELECT + " WHERE terms MATCH ?" + condition + " ORDER BY e.id", params
    )


def _contract_location(
    db: sqlite3.Connection, code: str, field: str, source: str | None
) -> list[Evidence]:
    owners = set()
    for row in _body_hits(db, f'"{code}"'):
        item = _as_evidence(row)
        match = _OWNER.match(normalize(item.text))
        if not _prose(item) or not match or match[1] != code:
            continue
        first = db.execute(
            "SELECT body FROM evidence WHERE source = ? ORDER BY id LIMIT 1",
            (item.source,),
        ).fetchone()
        if first and not _REFERENCE_DOCUMENT.search(
            normalize(item.source + first["body"])
        ):
            owners.add(item.source)
        if len(owners) > 1:
            return []
    if not owners:
        return []
    owner = next(iter(owners))
    if source is not None and source != owner:
        return []
    clauses = {}
    pattern = re.compile(rf"^{field}\s*(?:为|是|:)\s*([^,。;!?]+)")
    for row in db.execute(_SELECT + " WHERE e.source = ? ORDER BY e.id", (owner,)):
        item = _as_evidence(row)
        text = normalize(item.text)
        other = _OWNER.match(text)
        if other and other[1] != code:
            return []
        match = pattern.match(text)
        if (
            _prose(item)
            and match
            and match[1].strip() not in _EMPTY_VALUES
            and not re.search(r"待定|待确认|未约定|另行|见附件", match[1])
        ):
            clauses.setdefault(match[1].strip(), item)
    return list(clauses.values()) if len(clauses) == 1 else []


def record_observation(db: sqlite3.Connection, item: Evidence, label: str) -> str:
    observations = []
    count = 0
    for row in db.execute(
        _SELECT + " WHERE e.source = ? ORDER BY e.id", (item.source,)
    ):
        other = _as_evidence(row)
        if other.pages != item.pages or not _prose(other):
            continue
        text = normalize(other.text)
        if re.search(rf"^(?:{label})\s*[:为是]", text):
            count += 1
        if match := _OBSERVATION.match(text):
            observations.append(re.sub(r"间歇(?:性)?|偶发|持续", "", match[1]))
    # 只有同页的单一现象与单一字段可以通过记录范围关联。
    return observations[0] if count == len(observations) == 1 else ""


def _schedule(db: sqlite3.Connection, source: str | None) -> list[Evidence]:
    original = {}
    amended = {}
    for row in _body_hits(db, '"联调"', source):
        item = _as_evidence(row)
        if not _prose(item):
            continue
        text = normalize(item.text)
        old, new = _ORIGINAL_DATE.match(text), _CHANGED_DATE.match(text)
        if not (old or new):
            continue
        title = _title(db, item.source)
        if not title:
            continue
        project, kind = title
        if old and kind in {"合同", "采购合同", "施工合同", "协议"}:
            original.setdefault((project, item.source, old[1]), item)
        if new and kind in {"补充通知", "变更单", "补充协议"}:
            amended.setdefault((project, item.source, new[1]), item)
    if len(original) == len(amended) == 1:
        before, after = next(iter(original)), next(iter(amended))
        if before[0] == after[0] and before[1] != after[1] and before[2] != after[2]:
            return [original[before], amended[after]]
    return []


def _table_row(item: Evidence) -> tuple[str, int] | None:
    if item.source.lower().endswith(".csv") and (
        match := _CSV_ROW.fullmatch(item.position)
    ):
        return "", int(match[1])
    if item.source.lower().endswith(".xlsx") and (
        match := _SHEET_ROW.fullmatch(item.position)
    ):
        return match[1], int(match[2])
    return None


def _material_name(
    db: sqlite3.Connection, code: str, source: str | None
) -> list[Evidence]:
    matches = []
    for row in _body_hits(db, f'"{code}"', source):
        item = _as_evidence(row)
        scope = _table_row(item)
        if not scope:
            continue
        terms = set(row["context"].split())
        if _FIELDS_PRESENT not in terms or not _matches_field_header(
            "|".join(_CODE_HEADERS), terms
        ):
            continue
        sheet, number = scope
        headers = set()
        for other in db.execute(
            _SELECT + " WHERE e.source = ? ORDER BY e.id", (item.source,)
        ):
            head = _as_evidence(other)
            prior = _table_row(head)
            if prior and prior[0] == sheet and prior[1] < number:
                cols = tuple(normalize(cell) for cell in head.text.split("\t"))
                codes = [i for i, value in enumerate(cols) if value in _CODE_HEADERS]
                names = [i for i, value in enumerate(cols) if value in _NAME_HEADERS]
                if len(codes) == len(names) == 1:
                    headers.add((codes[0], names[0], len(cols)))
        if len(headers) != 1:
            continue
        id_col, name_col, width = next(iter(headers))
        values = [normalize(cell) for cell in item.text.split("\t")]
        if (
            id_col >= len(values)
            or (len(values) != width and not (id_col == 0 and len(values) < width))
            or values[id_col] != code
        ):
            continue
        # 同一编号出现多行时，即使其中一行名称为空，也保留歧义。
        name = values[name_col] if name_col < len(values) else ""
        matches.append(
            (item, name, _matches_field_header("|".join(_NAME_HEADERS), terms))
        )
        if len(matches) > 1:
            return []
    if matches and matches[0][1] not in _EMPTY_VALUES and matches[0][2]:
        return [matches[0][0]]
    return []
