"""解析的原件区域、表格结构和坐标契约（内部接口）。"""

from collections import defaultdict
from dataclasses import dataclass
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
class Region:
    page: int
    bbox: Box
    reasons: tuple[str, ...]
