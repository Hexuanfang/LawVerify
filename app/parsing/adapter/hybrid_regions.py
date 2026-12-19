"""混合解析的原件区域、表格结构和坐标契约（内部接口）。"""

from collections import defaultdict
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
from math import isfinite
import re
import unicodedata

Box = tuple[float, float, float, float]
FULL_PAGE: Box = (0.0, 0.0, 1.0, 1.0)


def box(values) -> Box:
    result = tuple(float(value) for value in values)
    if len(result) != 4 or not all(isfinite(v) and -0.002 <= v <= 1.002 for v in result):
        raise ValueError("无效的原件区域")
    l, t, r, b = (min(1.0, max(0.0, v)) for v in result)
    if l >= r or t >= b:
        raise ValueError("空区域")
    return l, t, r, b


def area(region: Box) -> float:
    return (region[2] - region[0]) * (region[3] - region[1])


def intersection(a: Box, b: Box) -> float:
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def coverage(region: Box, container: Box) -> float:
    return intersection(region, container) / area(region)


def union(regions) -> Box:
    regions = list(regions)
    return (min(r[0] for r in regions), min(r[1] for r in regions),
            max(r[2] for r in regions), max(r[3] for r in regions))


def expand(region: Box, x: float = .02, y: float = .025) -> Box:
    return max(0, region[0] - x), max(0, region[1] - y), min(1, region[2] + x), min(1, region[3] + y)


def normalized(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


@dataclass(frozen=True)
class GridCell:
    row: int
    col: int
    rowspan: int
    colspan: int
    text: str
    header: bool = False


@dataclass(frozen=True)
class Grid:
    rows: int
    cols: int
    cells: tuple[GridCell, ...]

    def __post_init__(self):
        if not (0 < self.rows <= 1000 and 0 < self.cols <= 128 and self.rows * self.cols <= 50000):
            raise ValueError("表格超出结构限制")
        used = set()
        for cell in self.cells:
            if not (0 <= cell.row < self.rows and 0 <= cell.col < self.cols and
                    0 < cell.rowspan <= self.rows - cell.row and 0 < cell.colspan <= self.cols - cell.col):
                raise ValueError("表格跨度越界")
            for r in range(cell.row, cell.row + cell.rowspan):
                for c in range(cell.col, cell.col + cell.colspan):
                    if (r, c) in used:
                        raise ValueError("表格单元格重叠")
                    used.add((r, c))

    def row_values(self) -> list[list[str]]:
        rows = [[] for _ in range(self.rows)]
        for cell in sorted(self.cells, key=lambda c: (c.row, c.col)):
            rows[cell.row].append(cell.text)
        return rows

    def text(self) -> str:
        return "\n".join("\t".join(row) for row in self.row_values())

    def html(self) -> str:
        anchors = {(cell.row, cell.col): cell for cell in self.cells}
        occupied = {(r, c) for cell in self.cells for r in range(cell.row, cell.row + cell.rowspan)
                    for c in range(cell.col, cell.col + cell.colspan)}
        rows = defaultdict(list)
        for r in range(self.rows):
            for c in range(self.cols):
                cell = anchors.get((r, c))
                if cell is None:
                    if (r, c) not in occupied:
                        rows[r].append("<td></td>")
                    continue
                tag = "th" if cell.header else "td"
                spans = (f' rowspan="{cell.rowspan}"' if cell.rowspan > 1 else "")
                spans += f' colspan="{cell.colspan}"' if cell.colspan > 1 else ""
                rows[r].append(f"<{tag}{spans}>{escape(cell.text)}</{tag}>")
        return "<table>" + "".join("<tr>" + "".join(rows[r]) + "</tr>" for r in range(self.rows)) + "</table>"


class _TableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.cell = None
        self.tables = 0
        self.in_row = False
        self.closed = False

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables += 1
            if self.tables != 1:
                raise ValueError("多重或嵌套表格")
        elif tag == "tr":
            if self.tables != 1 or self.closed or self.in_row or len(self.rows) >= 1000:
                raise ValueError("无效表格行")
            self.rows.append([])
            self.in_row = True
        elif tag in ("td", "th"):
            if not self.in_row or self.cell is not None or len(self.rows[-1]) >= 128:
                raise ValueError("无效表格单元格")
            attrs = dict(attrs)
            spans = [attrs.get(key, "1") for key in ("rowspan", "colspan")]
            if any(not re.fullmatch(r"[1-9]\d{0,3}", str(v)) for v in spans):
                raise ValueError("无效表格跨度")
            self.cell = (int(spans[0]), int(spans[1]), tag == "th", [])
        elif tag == "br" and self.cell:
            self.cell[3].append(" ")
        elif tag not in ("thead", "tbody", "tfoot", "b", "strong", "i", "em", "span", "sup", "sub", "p"):
            raise ValueError("不支持的表格内容")

    def handle_data(self, data):
        if self.cell:
            self.cell[3].append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            if self.cell is None:
                raise ValueError("缺少单元格")
            rs, cs, header, parts = self.cell
            self.rows[-1].append((rs, cs, header, "".join(parts).strip()))
            self.cell = None
        elif tag == "tr":
            if not self.in_row or self.cell:
                raise ValueError("表格行未闭合")
            self.in_row = False
        elif tag == "table":
            if self.in_row or self.cell or self.closed:
                raise ValueError("表格未闭合")
            self.closed = True


def parse_table(html: str) -> Grid:
    if len(html) > 2_000_000:
        raise ValueError("表格内容超限")
    parser = _TableParser()
    parser.feed(html)
    parser.close()
    if not parser.closed or not parser.rows:
        raise ValueError("表格不完整")
    used = set()
    cells = []
    for row, values in enumerate(parser.rows):
        col = 0
        for rs, cs, header, text in values:
            while (row, col) in used:
                col += 1
            if row + rs > len(parser.rows) or col + cs > 128:
                raise ValueError("表格跨度越界")
            cells.append(GridCell(row, col, rs, cs, text, header))
            for r in range(row, row + rs):
                for c in range(col, col + cs):
                    if (r, c) in used or len(used) >= 50000:
                        raise ValueError("表格跨度重叠或超限")
                    used.add((r, c))
            col += cs
    cols = max((c.col + c.colspan for c in cells), default=0)
    return Grid(len(parser.rows), cols, tuple(cells))


@dataclass(frozen=True)
class Block:
    page: int
    bbox: Box
    ref: str
    kind: str
    text: str
    order: int
    grid: Grid | None = None
    source: str = "local"

    def markdown(self) -> str:
        if self.grid:
            return self.grid.html()
        if self.kind == "formula":
            return self.text
        return escape(self.text).replace("\n", "\n\n")


@dataclass(frozen=True)
class Line:
    bbox: Box
    text: str
    from_ocr: bool


@dataclass
class PageView:
    number: int
    blocks: list[Block] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    media: str = "raster_unknown"


@dataclass(frozen=True)
class Issue:
    rule: str
    page: int
    bbox: Box
    detail: str
    status: str = "issue"


@dataclass(frozen=True)
class Region:
    page: int
    bbox: Box
    reasons: tuple[str, ...]


def local_pages(record: dict, page_count: int, media: list[str]) -> list[PageView]:
    pages = [PageView(n + 1, media=media[n]) for n in range(page_count)]
    doc = record.get("document", {})
    nodes = {node["self_ref"]: node for key in ("texts", "tables") for node in doc.get(key, [])}
    order = record.get("reading_order", list(nodes))
    for idx, ref in enumerate(order):
        node = nodes.get(ref)
        if not node:
            continue
        for prov_index, p in enumerate(node.get("prov", [])):
            number = p["page_no"]
            if not 1 <= number <= len(pages):
                continue
            size = doc.get("pages", {}).get(str(number), {}).get("size", {})
            try:
                w, h = size["width"], size["height"]
                b = p["bbox"]
                top, bottom = b["t"], b["b"]
                if b.get("coord_origin") == "BOTTOMLEFT":
                    top, bottom = h - top, h - bottom
                bounds = box((b["l"] / w, top / h, b["r"] / w, bottom / h))
            except (ValueError, TypeError, KeyError, ZeroDivisionError):
                continue
            grid = None
            if ref.startswith("#/tables/"):
                data = node["data"]
                try:
                    grid = Grid(data["num_rows"], data["num_cols"], tuple(
                        GridCell(c["start_row_offset_idx"], c["start_col_offset_idx"],
                                 c["end_row_offset_idx"] - c["start_row_offset_idx"],
                                 c["end_col_offset_idx"] - c["start_col_offset_idx"],
                                 c["text"], c.get("column_header", False))
                        for c in data["table_cells"]))
                except (ValueError, KeyError):
                    pass
                text = grid.text() if grid else "\n".join(c["text"] for c in data.get("table_cells", []))
                kind = "table"
            else:
                text = node.get("text", "")
                kind = "formula" if node.get("label") == "formula" else "text"
                span = p.get("charspan")
                if span and len(node["prov"]) > 1:
                    text = text[span[0]:span[1]]
                # Docling 的列表标号存放在 marker 而非正文 text 中。标号属于原件，
                # 否则覆盖规则会把正确识别的列表号当作数字缺失，产生虚假异常。
                marker=node.get("marker","") if node.get("label")=="list_item" and prov_index==0 else ""
                if marker and not text.lstrip().startswith(marker):
                    text=f"{marker} {text}"
            if text or grid:
                # 同一 Docling 文本节点可以由多个具有独立 charspan 的物理框组成。
                # 每个框必须有独立的内部标识，才能安全地移除或替换一个子块。
                region_ref = ref if len(node["prov"]) == 1 else f"{ref}/prov/{prov_index}"
                pages[number - 1].blocks.append(Block(number, bounds, region_ref, kind, text, idx, grid))
    for page in pages:
        for line in record.get("lines", {}).get(str(page.number), []):
            if line.get("text", "").strip():
                try:
                    page.lines.append(Line(box(line["bbox"]), line["text"], bool(line["from_ocr"])))
                except (ValueError, KeyError):
                    continue
    return pages
