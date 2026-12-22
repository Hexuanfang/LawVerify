import re
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise

from docling_core.types.doc import BoundingBox, CoordOrigin, TableCell

from ..index import normalize


@dataclass(frozen=True)
class PageLine:
    text: str
    box: BoundingBox

    @property
    def middle(self) -> float:
        return (self.box.t + self.box.b) / 2


PageLines = Callable[[int], list[PageLine]]

_NUMBER = re.compile(r"[+−-]?\d[\d,]*(?:\.\d+)?%?")
_MIN_COLUMNS = 3


def _cell_lines(cell: TableCell, page: list[PageLine]) -> list[PageLine]:
    box = cell.bbox
    if box is None or box.coord_origin != CoordOrigin.TOPLEFT:
        return []
    enclosed = [
        line
        for line in page
        if box.l - 1 <= (line.box.l + line.box.r) / 2 <= box.r + 1
        and box.t - 1 <= line.middle <= box.b + 1
        and box.l - 2 <= line.box.l <= line.box.r <= box.r + 2
    ]
    enclosed.sort(key=lambda line: (line.middle, line.box.l))
    if normalize(" ".join(line.text for line in enclosed)) == normalize(cell.text):
        return enclosed
    return []


def recover_pdf_row(
    cells: list[TableCell], page_lines: Callable[[], list[PageLine]]
) -> list[list[str]]:
    original = [[cell.text for cell in cells]]
    if len(cells) < _MIN_COLUMNS or any(cell.column_header for cell in cells):
        return original
    if (
        sum(
            len(words) >= 2 and all(_NUMBER.fullmatch(word) for word in words)
            for words in (cell.text.split() for cell in cells)
        )
        < 2
    ):
        return original
    # 至少两个数值列和一个标签列呈现同样的纵向分组，普通文字换行沿用原单元格。
    page = page_lines()
    columns = [_cell_lines(cell, page) for cell in cells]
    numeric = [
        lines
        for lines in columns
        if len(lines) >= 2 and all(_NUMBER.fullmatch(line.text) for line in lines)
    ]
    if len(numeric) < 2:
        return original
    guides = [line.middle for line in numeric[0]]
    gap = min(b - a for a, b in pairwise(guides))
    if gap < 5:
        return original
    tolerance = min(3.0, gap / 3)
    anchored_labels = 0
    recovered = [[] for _ in guides]
    for cell, lines in zip(cells, columns, strict=True):
        if not cell.text.strip():
            values = [""] * len(guides)
        elif len(lines) == len(guides) and all(
            abs(line.middle - y) <= tolerance
            for line, y in zip(lines, guides, strict=True)
        ):
            values = [line.text for line in lines]
            anchored_labels += any(not _NUMBER.fullmatch(value) for value in values)
        elif len(lines) == 1:
            y = lines[0].middle
            nearest = min(range(len(guides)), key=lambda i: abs(y - guides[i]))
            if abs(y - guides[nearest]) <= tolerance:
                values = [""] * len(guides)
                values[nearest] = cell.text
            elif len(guides) == 2 and abs(y - (guides[0] + guides[1]) / 2) <= tolerance:
                values = [cell.text] * len(guides)
            else:
                return original
        else:
            return original
        for row, value in zip(recovered, values, strict=True):
            row.append(value)
    return recovered if anchored_labels else original
