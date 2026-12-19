"""表格逻辑行与原件物理行/列对齐，以及受位置约束的关键单元格修复。"""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from statistics import median
import re

from .hybrid_regions import Block, GridCell, Line, normalized
from .hybrid_text import atoms, labeled_values, line_supported, text_similarity
from .quality import fold, row_groups


def _row_text(lines):
    return " ".join(line.text for line in lines)


def _cell_match(cell: GridCell, line: Line) -> bool:
    if normalized(cell.text) == normalized(line.text) and normalized(cell.text):
        return atoms(cell.text) == atoms(line.text)
    return bool(atoms(cell.text) and _numeric_cell(cell.text) and _numeric_cell(line.text)
                and atoms(cell.text) == atoms(line.text))


def _numeric_cell(text: str) -> bool:
    return bool(re.fullmatch(r"\s*[¥￥$€£]?[+−-]?\d+(?:[.,/:\-]\d+)*\s*(?:CR|DR|%)?\s*", text, re.I))


def _roles(block: Block) -> dict[int,str]:
    patterns = {"description":r"摘要|交易摘要|description|dien\s*giai|details|particulars", "amount":r"金额|amount|so\s*tien|transaction amount",
                "credit":r"收入|贷方|credit|deposit|co", "debit":r"支出|借方|debit|withdrawal|no",
                "balance":r"余额|balance|so\s*du", "date":r"日期|交易日期|date|ngay",
                "identity":r"对方户名|账户名称|户名|账号|账户号|案号|交易流水号|流水号|凭证号|交易编号|票据编号|counterparty|account\s*(?:holder|no\.?)|reference\s*(?:no\.?)?|transaction\s*id"}
    result = {}
    for cell in block.grid.cells:
        if cell.row>1 or cell.colspan!=1:
            continue
        text = fold(cell.text).strip()
        for role,pattern in patterns.items():
            if re.fullmatch(pattern+r"(?:\s*\([^)]*\))?",text):
                result[cell.col] = role
    return result


def _row_order_supported(cells, row: list[Line], target: GridCell) -> bool:
    """无独立列框时，完整的原件行序仍可核验无空格歧义的逻辑字段。"""
    if not row or any(not cell.text.strip() or cell.colspan!=1 or cell.rowspan!=1 for cell in cells):
        return False
    values = [normalized(cell.text) for cell in cells]
    if values.count(normalized(target.text))!=1:
        return False
    physical = normalized(_row_text(row))
    cursor=0
    for value in values:
        offset=physical.find(value,cursor)
        if offset<0:
            return False
        cursor=offset+len(value)
    return atoms(" ".join(cell.text for cell in cells)) <= atoms(_row_text(row))


def _row_score(cells: list[GridCell], lines: list[Line]) -> float:
    values = [cell.text for cell in cells if normalized(cell.text)]
    if not values or not lines:
        return 0.
    logical = " ".join(values)
    physical = _row_text(lines)
    x, y = Counter(normalized(logical)), Counter(normalized(physical))
    bag = 2 * sum((x & y).values()) / max(1, sum(x.values()) + sum(y.values()))
    anchored = sum(len(normalized(v)) for v in values if line_supported(v, physical, threshold=.94))
    ratio = anchored / max(1, sum(len(normalized(v)) for v in values))
    return .45 * bag + .3 * text_similarity(logical, physical) + .25 * ratio


def _orient(lines: list[Line], quarter: int) -> list[Line]:
    if not quarter:
        return lines
    result = []
    for line in lines:
        l, t, r, b = line.bbox
        if quarter==1: bounds=(t,1-r,b,1-l)
        elif quarter==2: bounds=(1-r,1-b,1-l,1-t)
        else: bounds=(1-b,l,1-t,r)
        result.append(replace(line, bbox=bounds))
    return result


def _match_rows(logical: list[list[GridCell]], physical: list[list[Line]]) -> dict[int, tuple[list[Line], float]]:
    """单调对齐，允许原件换行的一条逻辑记录占两个连续物理行。"""
    n, m = len(logical), len(physical)
    if not n or not m or n * m > 200_000:
        return {}
    scores = [[0.] * (m + 1) for _ in range(n + 1)]
    moves = [bytearray(m + 1) for _ in range(n + 1)]
    row_scores = [[_row_score(cells, row) for row in physical] for cells in logical]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            best, move = scores[i-1][j], 1
            if scores[i][j-1] > best:
                best, move = scores[i][j-1], 2
            one = row_scores[i-1][j-1]
            if one >= .49 and scores[i-1][j-1] + one - .30 > best:
                best, move = scores[i-1][j-1] + one - .30, 3
            if j > 1 and max(one, row_scores[i-1][j-2]) < .87:
                combined = _row_score(logical[i-1], physical[j-2] + physical[j-1])
                if combined >= .57 and combined >= max(one, row_scores[i-1][j-2]) + .09:
                    if scores[i-1][j-2] + combined - .36 > best:
                        best, move = scores[i-1][j-2] + combined - .36, 4
            scores[i][j], moves[i][j] = best, move
    result = {}
    i, j = n, m
    while i and j:
        move = moves[i][j]
        if move == 3:
            result[i-1] = (physical[j-1], row_scores[i-1][j-1])
            i, j = i-1, j-1
        elif move == 4:
            lines = physical[j-2] + physical[j-1]
            result[i-1] = (lines, _row_score(logical[i-1], lines))
            i, j = i-1, j-2
        elif move == 2:
            j -= 1
        else:
            i -= 1
    return result


def _columns(logical, mapping) -> dict[int, float]:
    samples = defaultdict(list)
    first = {}
    for row_index, (lines, score) in mapping.items():
        if score < .60:
            continue
        for cell in logical[row_index]:
            if cell.rowspan != 1 or cell.colspan != 1 or not normalized(cell.text):
                continue
            matches = [line for line in lines if _cell_match(cell, line)]
            if len(matches) == 1:
                b = matches[0].bbox
                center = (b[0] + b[2]) / 2
                samples[cell.col].append(center)
                if row_index == 0 and not _numeric_cell(cell.text):
                    first[cell.col] = center
    anchors = {}
    for col, values in samples.items():
        if col in first and len(first) >= 2:
            anchors[col] = first[col]
        elif len(values) >= 2 and max(values) - min(values) < .12:
            anchors[col] = median(values)
    # 单调性是物理列和逻辑列对应的必要条件。
    if any(a >= b for a, b in zip([anchors[c] for c in sorted(anchors)],
                                  [anchors[c] for c in sorted(anchors)][1:])):
        return {}
    return anchors if len(anchors) >= 2 else {}


def _column_of(line: Line, anchors: dict[int, float]) -> int | None:
    if len(anchors) < 2:
        return None
    l, _, r, _ = line.bbox
    center = (l + r) / 2
    # 跨两个已校准的列锚点的 OCR 合并行不可作为单格证据。
    if sum(l <= x <= r for x in anchors.values()) > 1:
        return None
    distances = sorted((abs(x-center), col, x) for col,x in anchors.items())
    distance, col, x = distances[0]
    other, other_col, other_x = distances[1]
    if abs(col-other_col) > 1 and min(x, other_x) < center < max(x, other_x):
        return None
    if distance > .095 or other-distance < .012:
        return None
    return col


@dataclass
class Alignment:
    mapping: dict[int, tuple[list[Line], float]]
    columns: dict[int, float]
    orientation: int
    row_coverage: float
    mean_score: float


def align(block: Block, lines: list[Line]) -> Alignment:
    if not block.grid:
        raise ValueError("需要有效表格")
    logical = [[] for _ in range(block.grid.rows)]
    for cell in sorted(block.grid.cells, key=lambda c: (c.row, c.col)):
        logical[cell.row].append(cell)
    vertical = sum(line.bbox[3]-line.bbox[1] > 1.8*(line.bbox[2]-line.bbox[0]) for line in lines)
    best = Alignment({}, {}, 0, 0., 0.)
    # 混合方向的表格可能只有少数长文字为竖向框。常规方向无法可靠对齐时，
    # 复核三个旋转方向；选择同一页实际观测行的最优单调匹配，不凭表格形状猜方向。
    for orientation in (0,1,3,2):
        if orientation and best.row_coverage>=.85 and best.mean_score>=.78 and vertical<max(3,len(lines)*.18):break
        physical = row_groups(_orient(lines, orientation))
        matches = _match_rows(logical, physical)
        denominator = max(1, sum(any(normalized(c.text) for c in row) for row in logical))
        coverage = sum(score >= .56 for _,score in matches.values()) / denominator
        mean = sum(score for _,score in matches.values()) / denominator
        if mean > best.mean_score+.015:
            best = Alignment(matches, _columns(logical,matches), orientation, coverage, mean)
    return best


@dataclass
class TableRepair:
    block: Block
    row_coverage: float
    row_score: float
    columns: int
    orientation: int
    verified_fields: int
    changes: list[dict]
    pending_fields: list[dict]


def reconcile(block: Block, original: list[Line], alternate: list[Line], *, native: bool = False) -> TableRepair:
    if block.grid is None:
        raise ValueError("需要有效表格")
    first, second = align(block,original), align(block,alternate)
    strongest = max((first,second),key=lambda a:a.mean_score)
    cells = {(cell.row,cell.col):cell for cell in block.grid.cells}
    roles = _roles(block)
    changes, pending = [], []
    verified = 0

    def row_observations(alignment, row, col):
        physical, score = alignment.mapping.get(row,([],0.))
        if score < .49:
            return [], []
        located = [line for line in physical if _column_of(line,alignment.columns)==col]
        return physical, located

    # 总计、日期等带明确标签的整行，有时被云端合并为只含标签的跨列格。
    # 同一逻辑行的两次物理复识均给出同一值时，可恢复标签后的原始数值。
    for row in range(block.grid.rows):
        raw_a, _ = first.mapping.get(row,([],0.))
        raw_b, _ = second.mapping.get(row,([],0.))
        if not raw_a or (not raw_b and not native):
            continue
        row_cells = [c for c in cells.values() if c.row==row]
        fields_a = labeled_values(_row_text(raw_a))
        fields_b = labeled_values(_row_text(raw_b)) if raw_b else fields_a
        for label, phrase, value, value_key in fields_a:
            if not any(other_label==label and other_key==value_key for other_label,_,_,other_key in fields_b):
                continue
            targets = [c for c in row_cells if normalized(c.text)==label or normalized(c.text).rstrip()==label]
            if len(targets)!=1 or value_key in atoms(" ".join(c.text for c in row_cells)):
                continue
            target = targets[0]
            numeric = [c for c in row_cells if c.col>target.col and _numeric_cell(c.text)]
            empty = [c for c in row_cells if c.col>target.col and not c.text.strip()]
            if len(numeric)==1:
                selected = numeric[0]
                cells[(row,selected.col)] = replace(selected,text=value)
            elif not numeric and len(empty)==1:
                selected = empty[0]
                cells[(row,selected.col)] = replace(selected,text=value)
            elif len(row_cells)==1:
                selected = target
                cells[(row,target.col)] = replace(target,text=phrase)
            else:
                continue
            changes.append({"row":row,"col":selected.col,"candidate":selected.text,"value":value,"kind":"verified_labeled_row_value"})
            verified += 1

    # 先处理明确错列的单个数字。仅当原件同一物理行、列有唯一锚点且目标格明确为空时移动。
    for cell in list(block.grid.cells):
        if cell.rowspan != 1 or cell.colspan != 1 or not _numeric_cell(cell.text):
            continue
        physical, score = strongest.mapping.get(cell.row,([],0.))
        matches = [line for line in physical if _cell_match(cell,line)]
        if score < .60 or len(matches) != 1:
            continue
        col = _column_of(matches[0],strongest.columns)
        destination = cells.get((cell.row,col))
        if col is None or col == cell.col or destination is None or destination.text.strip() or destination.colspan != 1 or destination.rowspan != 1:
            continue
        other = second if strongest is first else first
        _, witness = row_observations(other,cell.row,col)
        if native or any(_cell_match(cell,line) for line in witness):
            cells[(cell.row,col)] = replace(destination,text=cell.text)
            cells[(cell.row,cell.col)] = replace(cell,text="")
            changes.append({"row":cell.row,"from_col":cell.col,"col":col,"value":cell.text,"kind":"verified_column_move"})

    # 流水摘要末尾的带方向金额有时被识别成摘要文字。仅使用有列标题、
    # 明确空目标格及原件确切金额观测的情况，拆出整个金额值。
    for key,cell in list(cells.items()):
        if roles.get(cell.col)!="description" or cell.rowspan!=1 or cell.colspan!=1:
            continue
        match = re.fullmatch(r"(.+?)\s+([-+]?\d+(?:[,.]\d+)*\s*(CR|DR))",cell.text,re.I)
        if not match:
            continue
        role = "credit" if match.group(3).upper()=="CR" else "debit"
        candidates = [c for c,r in roles.items() if r in (role,"amount")]
        if len(candidates)!=1:
            continue
        dest_col = candidates[0]
        target = cells.get((cell.row,dest_col))
        if target is None or target.text.strip() or target.colspan!=1 or target.rowspan!=1:
            continue
        _, located_a = row_observations(first,cell.row,dest_col)
        _, located_b = row_observations(second,cell.row,dest_col)
        value = match.group(2).strip()
        matched_a = any(atoms(line.text)==atoms(value) and _numeric_cell(line.text) for line in located_a)
        matched_b = any(atoms(line.text)==atoms(value) and _numeric_cell(line.text) for line in located_b)
        if matched_a or matched_b:
            cells[key] = replace(cell,text=match.group(1).strip())
            cells[(cell.row,dest_col)] = replace(target,text=value)
            changes.append({"row":cell.row,"from_col":cell.col,"col":dest_col,"value":value,"kind":"verified_description_amount_split"})

    for key, cell in list(cells.items()):
        if cell.rowspan != 1 or cell.colspan != 1:
            # 跨格内容仍可按已匹配原件行核验；不可推断单格几何。
            observations = [line for a in (first,second) for line in a.mapping.get(cell.row,([],0.))[0]]
            if atoms(cell.text) and not any(line_supported(cell.text,line.text) for line in observations):
                pending.append({"row":cell.row,"col":cell.col,"candidate":cell.text,"reason":"merged_cell_unverified"})
            continue
        row_a, col_a = row_observations(first,*key)
        row_b, col_b = row_observations(second,*key)
        if not cell.text.strip():
            a = [line for line in col_a if _numeric_cell(line.text)]
            b = [line for line in col_b if _numeric_cell(line.text)]
            if len(a)==1 and (native or len(b)==1 and atoms(a[0].text)==atoms(b[0].text)):
                value = a[0].text.strip()
                peers = [other for other_key,other in cells.items() if other_key[0]==cell.row and other_key!=key]
                # 防止同一物理值已经被另一个格保留。明确错列由前一阶段处理。
                if not any(atoms(value) & atoms(other.text) for other in peers):
                    cells[key] = replace(cell,text=value)
                    changes.append({"row":cell.row,"col":cell.col,"candidate":"","value":value,"kind":"verified_missing_cell"})
                    verified += 1
            continue
        identity = roles.get(cell.col)=="identity" and cell.row>0
        if not atoms(cell.text) and not identity:
            continue
        # 已有列锚定时要求该列；没有可靠列锚时要求完整值在唯一行内出现。
        evidence_a = col_a if cell.col in first.columns else row_a
        evidence_b = col_b if cell.col in second.columns else row_b
        supported = any(_cell_match(cell,line) or (normalized(cell.text) in normalized(line.text) if identity else line_supported(cell.text,line.text)) for line in evidence_a+evidence_b)
        peers = sorted((other for other in cells.values() if other.row==cell.row),key=lambda c:c.col)
        if not supported and not col_a and not col_b and not identity:
            supported = any(_row_order_supported(peers,row,cell) for row in (row_a,row_b))
        if supported:
            verified += 1
            continue
        a = [line for line in col_a if _numeric_cell(line.text)]
        b = [line for line in col_b if _numeric_cell(line.text)]
        if _numeric_cell(cell.text) and len(a)==1 and (native or len(b)==1 and atoms(a[0].text)==atoms(b[0].text)):
            value = a[0].text.strip()
            cells[key] = replace(cell,text=value)
            changes.append({"row":cell.row,"col":cell.col,"candidate":cell.text,"value":value,"kind":"verified_local_value"})
            verified += 1
        elif identity and len(col_a)==len(col_b)==1 and normalized(col_a[0].text)==normalized(col_b[0].text) and normalized(col_a[0].text):
            value = col_a[0].text.strip()
            cells[key] = replace(cell,text=value)
            changes.append({"row":cell.row,"col":cell.col,"candidate":cell.text,"value":value,"kind":"verified_local_identity"})
            verified += 1
        elif not identity and atoms(cell.text) and any(atoms(cell.text) <= atoms(_row_text(row)) for row in (row_a,row_b) if row) and not col_a and not col_b:
            # OCR 合并物理行可证明值存在，列位置仍待确认。
            pending.append({"row":cell.row,"col":cell.col,"candidate":cell.text,"reason":"value_seen_column_unverified"})
        else:
            pending.append({"row":cell.row,"col":cell.col,"candidate":cell.text,"reason":"independent_value_unverified"})
    grid = replace(block.grid,cells=tuple(cells[(c.row,c.col)] for c in block.grid.cells))
    repaired = replace(block,grid=grid,text=grid.text(),source="hybrid" if changes else block.source)
    return TableRepair(repaired,strongest.row_coverage,strongest.mean_score,len(strongest.columns),strongest.orientation,
                       verified,changes,pending)
