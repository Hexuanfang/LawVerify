import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from docling_core.types.doc import (
    DoclingDocument,
    GroupItem,
    SectionHeaderItem,
    TableItem,
    TextItem,
    TitleItem,
)

from docling.datamodel.document import ConversionResult

from ..evidence_v2 import Cell, Record
from ..index import Evidence
from .pdf_rows import PageLine, PageLines, recover_pdf_row

_BREAK = re.compile(r"[。！？；!?;\n]|\.\s")
_MAX_FRAGMENT = 650
_OVERLAP = 48
_VISUAL = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}


def _fragments(text: str):
    start = 0
    while start < len(text):
        end = min(start + _MAX_FRAGMENT, len(text))
        if end < len(text):
            breaks = list(_BREAK.finditer(text, end - 200, end))
            if breaks:
                end = breaks[-1].end()
        fragment = text[start:end].strip()
        if fragment:
            yield fragment
        if end == len(text):
            return
        start = end - _OVERLAP


def _position(doc: DoclingDocument, item, kind: str) -> tuple[str, tuple[int, ...]]:
    pages = tuple(sorted({ref.page_no for ref in item.prov})) if kind in _VISUAL else ()
    if pages:
        page_text = "、".join(map(str, pages))
        return f"第 {page_text} 页 · {item.self_ref}", pages
    if kind == ".xlsx" and item.prov:
        ref = item.prov[0]
        parent = item.parent.resolve(doc) if item.parent is not None else None
        name = getattr(parent, "name", None) or str(ref.page_no)
        return f"工作表 {name} · 第 {int(ref.bbox.t) + 1} 行起", ()
    return item.self_ref, ()


def _table_evidence(
    doc: DoclingDocument,
    item: TableItem,
    source: str,
    kind: str,
    context: str,
    page_lines: PageLines | None,
    *,
    structured: bool,
):
    position, pages = _position(doc, item, kind)
    rows = defaultdict(list)
    headers = []
    header_cells = []
    for cell in item.data.table_cells:
        rows[cell.start_row_offset_idx].append(cell)
        if cell.column_header and cell.text.strip():
            headers.append(cell.text.strip())
            header_cells.append(cell)
    header_context = "\n".join(
        (context, item.caption_text(doc), *dict.fromkeys(headers))
    )
    for row, cells in sorted(rows.items()):
        if kind in _VISUAL:
            # 合并数据单元格同时属于其覆盖的后续物理行。
            cells = [*cells, *(cell for cell in item.data.table_cells
                               if not cell.column_header and cell.start_row_offset_idx < row < cell.end_row_offset_idx)]
        ordered = sorted(cells, key=lambda cell: cell.start_col_offset_idx)
        subrows = (
            recover_pdf_row(ordered, lambda: page_lines(pages[0]))
            if page_lines is not None and len(pages) == 1
            else [[cell.text for cell in ordered]]
        )
        if kind == ".csv":
            location = f"第 {row + 1} 条记录"
        elif kind == ".xlsx" and item.prov:
            sheet = position.split(" · ", 1)[0]
            location = f"{sheet} · 第 {int(item.prov[0].bbox.t) + row + 1} 行"
        else:
            location = f"{position} · 表内第 {row + 1} 行"
        for number, subrow in enumerate(subrows, 1):
            sublocation = (
                f"{location} · 子行 {number}" if len(subrows) > 1 else location
            )
            labels = tuple(
                tuple(
                    dict.fromkeys(
                        header.text
                        for header in header_cells
                        if header.start_row_offset_idx < row
                        and header.start_col_offset_idx
                        <= cell.start_col_offset_idx
                        < header.end_col_offset_idx
                    )
                )
                if value.strip() and not cell.column_header
                else ()
                for cell, value in zip(ordered, subrow, strict=True)
            )
            fields = tuple(dict.fromkeys(label for part in labels for label in part))
            raw_text = "\t".join(subrow)
            text = raw_text.strip()
            if text:
                evidence = Evidence(
                    source, sublocation, pages, text, header_context, fields
                )
                if not structured:
                    yield evidence
                    continue
                cursor = len(raw_text.lstrip()) - len(raw_text)
                bindings = []
                for cell, value, names in zip(ordered, subrow, labels, strict=True):
                    start = cursor + len(value) - len(value.lstrip())
                    if names:
                        end = start + len(value.strip())
                        bindings.extend(
                            Cell(cell.start_col_offset_idx, label, start, end)
                            for label in names
                        )
                    cursor += len(value) + 1
                key = f"{item.self_ref}/row/{row}/{number}"
                yield evidence, Record(key, context, "table", tuple(bindings))


def word_table_runs(doc, table):
    """Docling 将带格式的单元格同时保存在行文本和子节点中。仅排除原文完全相同的副本。"""
    for cell in table.data.table_cells:
        ref = getattr(cell, "ref", None)
        if not ref:
            continue
        pending = [ref.resolve(doc)]
        runs = []
        while pending:
            node = pending.pop()
            if isinstance(node, GroupItem):
                pending.extend(child.resolve(doc) for child in reversed(node.children))
            elif type(node) is TextItem and not node.children:
                runs.append(node)
            else:
                break
        else:
            if "".join(run.text for run in runs) == cell.text:
                yield from (run.self_ref for run in runs)


def extract_evidence(
    doc: DoclingDocument,
    source: str,
    kind: str,
    page_lines: PageLines | None = None,
    *,
    structured: bool = False,
):
    headings = {}
    table_runs = set()
    for item, _ in doc.iterate_items(traverse_pictures=True):
        if isinstance(item, TitleItem):
            headings = {0: (item.text, item.self_ref)}
        elif isinstance(item, SectionHeaderItem):
            headings = {
                level: title for level, title in headings.items() if level < item.level
            }
            headings[item.level] = (item.text, item.self_ref)

        context = "\n".join(heading for heading, _ in headings.values())
        if isinstance(item, TableItem):
            if kind == ".docx":
                table_runs.update(word_table_runs(doc, item))
            yield from _table_evidence(
                doc, item, source, kind, context, page_lines, structured=structured
            )
        elif isinstance(item, TextItem):
            if item.self_ref in table_runs:
                continue
            position, pages = _position(doc, item, kind)
            record_key = "/".join(ref for _, ref in headings.values()) or "document"
            if kind in _VISUAL and item.meta is not None:
                meta = item.meta.get_custom_part()
                side = meta.get("lawverify__chat_side")
                group = meta.get("lawverify__chat_group")
                if side in ("left", "right") and type(group) is int and group > 0 and len(pages) == 1:
                    label = f"聊天{'左' if side == 'left' else '右'}侧第 {group} 条消息区域"
                    if meta.get("lawverify__identity_candidate") is True:
                        label += "（头像位置，身份以原件为准）"
                    position += f" · {label}"
                    context = "\n".join((context, label))
                    record_key = f"chat/{pages[0]}/{group}"
            for fragment in _fragments(item.text):
                evidence = Evidence(source, position, pages, fragment, context)
                yield (
                    (evidence, Record(record_key, context)) if structured else evidence
                )


def extract_conversion(
    result: ConversionResult, path: Path, source: str, *, structured: bool = False
):
    kind = path.suffix.lower()
    if kind != ".pdf" or not result.document.tables:
        yield from extract_evidence(
            result.document, source, kind, structured=structured
        )
        return

    pages = {page.page_no: page for page in result.pages}

    @lru_cache(maxsize=1)
    def page_lines(number: int) -> list[PageLine]:
        page = pages.get(number)
        if page is None or page.size is None:
            return []
        return [
            PageLine(
                cell.text.strip(),
                cell.rect.to_bounding_box().to_top_left_origin(page.size.height),
            )
            for cell in page.cells
            if cell.text.strip()
        ]

    yield from extract_evidence(
        result.document, source, kind, page_lines, structured=structured
    )
