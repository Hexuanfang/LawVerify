"""按真实物理区域进行候选对齐、质量核验及局部合并。"""

from collections import Counter
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from hashlib import sha256
import unicodedata

from .hybrid_regions import Block, Box, Line, PageView, coverage, expand, normalized, union
from .hybrid_text import atoms, formula_signature, identity_values, labeled_values, line_supported, numeric_tokens, text_similarity
from .quality import row_groups
from .table_alignment import align, reconcile


def _f1(a: str, b: str) -> float:
    x, y = Counter(normalized(a)), Counter(normalized(b))
    total = sum(x.values()) + sum(y.values())
    return 2 * sum((x & y).values()) / total if total else 1.0


def _support(text: str, observations: str) -> float:
    a, b = normalized(text), normalized(observations)
    if not a or not b:
        return 0.0
    # 文字多重集检查漏字和重复，顺序检查防止跨栏或错误行拼接。
    sequence = SequenceMatcher(None, a, b, autojunk=len(a) + len(b) > 5000).ratio()
    return .7 * _f1(text, observations) + .3 * sequence


def observed_lines(lines: list[Line], bounds: Box) -> list[Line]:
    return [line for line in lines if coverage(line.bbox, expand(bounds, .006, .006)) >= .65]


def _observations(lines: list[Line]) -> str:
    return "\n".join(" ".join(line.text for line in row) for row in row_groups(lines))


def _grid_shape(blocks: list[Block]) -> tuple[int, int]:
    return sum(b.grid.rows for b in blocks if b.grid), sum(len(b.grid.cells) for b in blocks if b.grid)


def _group_text(blocks: list[Block]) -> str:
    return "\n".join(block.text for block in blocks)


@dataclass(frozen=True)
class Decision:
    page: int
    bbox: Box
    local_refs: tuple[str, ...]
    cloud_refs: tuple[str, ...]
    state: str
    reason: str
    observations: dict


def _groups(local: list[Block], cloud: list[Block]):
    left, right = set(range(len(local))), set(range(len(cloud)))
    # 单元格或原始 OCR 行可能只占整表极小面积，包含关系仍表示同一原件内容。
    # 若忽略这种匹配，会把完整云表作为新增内容附在已存在的正文行后面。
    links_l = {i: {j for j, other in enumerate(cloud) if
                  max(coverage(block.bbox, other.bbox), coverage(other.bbox, block.bbox)) >= .75 or
                  (max(coverage(block.bbox, other.bbox), coverage(other.bbox, block.bbox)) >= .50 and
                   min(coverage(block.bbox, other.bbox), coverage(other.bbox, block.bbox)) >= .02)}
               for i, block in enumerate(local)}
    links_r = {j: {i for i, targets in links_l.items() if j in targets} for j in right}
    while right:
        group_r = {min(right)}
        group_l = set()
        while True:
            new_l = set().union(*(links_r[j] for j in group_r))
            new_r = group_r | set().union(*(links_l[i] for i in new_l))
            if new_l == group_l and new_r == group_r:
                break
            group_l, group_r = new_l, new_r
        left -= group_l
        right -= group_r
        yield sorted(group_l), sorted(group_r)
    for i in sorted(left):
        yield [i], []


def _critical_conflict(local: str, cloud: str, original: str, reread: str, native: bool) -> bool:
    before, after = atoms(local), atoms(cloud)
    if before == after:
        return False
    witness = atoms(reread) if reread else (atoms(original) if native else Counter())
    confirmed = atoms(original) & witness
    # 已由两份原件观测支持的本地数值不因云结果改变或丢失。
    if (before - after) & confirmed:
        return True
    # 云端新增数值须由另一次区域识别或原生文本层提供相同值。
    if (after - before) - witness:
        return True
    return not bool(witness)


def _identity_conflict(local: str, cloud: str, original: str, reread: str, native: bool) -> bool:
    before = {(key,value) for key,values in identity_values(local).items() for value in values}
    after = {(key,value) for key,values in identity_values(cloud).items() for value in values}
    if not before or not after or before == after:
        return False
    first, second = normalized(original), normalized(reread if reread else original if native else "")
    return any(value in first and value in second for _,value in before - after) or any(
        value not in second for _,value in after - before)


def _text_fields(block: Block, page: PageView, reread: list[Line]) -> tuple[Block, list[dict]]:
    """在同一块物理位置对齐关键值；已复识的本地值可保留在云端文字结构中。"""
    if block.kind != "text" or not reread:
        return block, []
    original = _observations(observed_lines(page.lines,block.bbox))
    alternate = _observations(observed_lines(reread,block.bbox))
    if not original or not alternate or min(_support(block.text,original),_support(block.text,alternate)) < .68:
        return block, []
    source = unicodedata.normalize("NFKC",block.text).replace("−","-")
    before = numeric_tokens(original)
    after = numeric_tokens(source)
    witness = numeric_tokens(alternate)
    replacements = []
    if len(before)==len(after)==len(witness) and after:
        for idx,(left,right,value,key) in enumerate(after):
            if key == before[idx][3] or before[idx][3] != witness[idx][3]:
                continue
            # 至少一个相邻文本锚点，或只有一个数字且整行对应。
            previous = after[idx-1][1] if idx else 0
            following = after[idx+1][0] if idx+1<len(after) else len(source)
            old_previous = before[idx-1][1] if idx else 0
            old_following = before[idx+1][0] if idx+1<len(before) else len(original)
            contexts = [(source[previous:left],original[old_previous:before[idx][0]]),
                        (source[right:following],original[before[idx][1]:old_following])]
            anchored = any(len(normalized(a))>=2 and text_similarity(a,b)>=.65 for a,b in contexts)
            if anchored or len(after)==1 and _support(source,original)>=.80:
                replacements.append((left,right,before[idx][2],{"field":idx,"cloud_value":value,"local_value":before[idx][2],"kind":"verified_text_value"}))
    elif atoms(original)==atoms(alternate) and atoms(source)!=atoms(original) and _support(source,original)>=.85:
        # 该小块整体观测一致，但字段分隔不同；保留同位置的原始文字。
        return replace(block,text=original,source="hybrid"), [{"kind":"verified_text_block","cloud_value":block.text,"local_value":original}]
    if identity_values(original) and identity_values(original)==identity_values(alternate) and identity_values(source)!=identity_values(original) and _support(source,original)>=.80:
        return replace(block,text=original,source="hybrid"), [{"kind":"verified_identity_block","cloud_value":block.text,"local_value":original}]
    if not replacements:
        return block, []
    for left,right,value,_ in reversed(replacements):
        source = source[:left]+value+source[right:]
    return replace(block,text=source,source="hybrid"), [item[3] for item in replacements]


def _retain_labeled_lines(local: list[Block], cloud: list[Block], page: PageView,
                          reread: list[Line], request_box: Box) -> tuple[list[Block],list[dict]]:
    """表格恢复时保留两份物理观测支持但云表遗漏的文档级字段。"""
    if not local or not cloud or not reread or not any(block.grid for block in cloud):
        return cloud,[]
    bounds = union(b.bbox for b in local+cloud)
    previous_text=_group_text(local)
    previous = atoms(previous_text)+Counter(key for _,_,_,key in labeled_values(previous_text))
    result = list(cloud)
    retained = []
    alternate_rows = row_groups(observed_lines(reread,bounds))
    for row in row_groups(observed_lines(page.lines,bounds)):
        row_text = " ".join(line.text for line in row)
        for label,phrase,value,key in labeled_values(row_text):
            related = [line.bbox for line in row if label in normalized(line.text) or key in atoms(line.text) or normalized(value) in normalized(line.text)]
            if not related:
                continue
            field_box = union(related)
            if coverage(field_box,request_box)<.95:
                continue
            witnesses = [other for other in alternate_rows if max(coverage(field_box,union(l.bbox for l in other)),
                         coverage(union(l.bbox for l in other),field_box))>=.55]
            text = _group_text(result)
            if not previous[key] or any(a==label and b==key for a,_,_,b in labeled_values(text)):
                continue
            if key in atoms(text) and normalized(phrase) in normalized(text):
                continue
            if not any(any(a==label and b==key for a,_,_,b in labeled_values(" ".join(l.text for l in w))) for w in witnesses):
                continue
            # 保留源行中已核对的字段片段。定位仍为真实原始行框，未估算字符级位置。
            identity = sha256(f"{page.number}/{field_box}/{phrase}".encode("utf-8")).hexdigest()[:18]
            block = Block(page.number,field_box,f"retained/{identity}","text",phrase,0,source="hybrid")
            index = next((i for i,other in enumerate(result) if other.bbox[1]>field_box[3] or
                          other.grid and field_box[1]<other.bbox[1]+(other.bbox[3]-other.bbox[1])*.2),len(result))
            result.insert(index,block)
            retained.append({"ref":block.ref,"label":label,"local_value":value,"source_text":phrase,
                             "bbox":field_box,"kind":"verified_labeled_line_retained"})
    return result,retained


def _retain_verified_cells(local: list[Block], cloud: list[Block], page: PageView,
                           reread: list[Line]) -> tuple[list[Block], list[dict]]:
    """只有唯一匹配的表头、物理行与列才能将已确认本地值移入云表。"""
    if len(local) != 1 or len(cloud) != 1 or not local[0].grid or not cloud[0].grid or not reread:
        return cloud, []
    before, after = local[0].grid, cloud[0].grid
    if before.cols != after.cols:
        return cloud, []
    headers_l = {cell.col: normalized(cell.text) for cell in before.cells if cell.row == 0 and cell.colspan == 1}
    headers_c = {cell.col: normalized(cell.text) for cell in after.cells if cell.row == 0 and cell.colspan == 1}
    if len(headers_l) < 2 or headers_l != headers_c:
        return cloud, []
    previous = {row: {c.col: c for c in before.cells if c.row == row and c.rowspan == c.colspan == 1}
                for row in range(1, before.rows)}
    candidate = {row: {c.col: c for c in after.cells if c.row == row and c.rowspan == c.colspan == 1}
                 for row in range(1, after.rows)}
    physical = [normalized(" ".join(line.text for line in row)) for row in row_groups(observed_lines(page.lines, cloud[0].bbox))]
    second = [normalized(" ".join(line.text for line in row)) for row in row_groups(observed_lines(reread, cloud[0].bbox))]
    cells = {(cell.row, cell.col): cell for cell in after.cells}
    changes = []
    matched_rows = set()
    for row, columns in candidate.items():
        options = []
        for old_row, old_cols in previous.items():
            anchors = {normalized(cell.text) for col, cell in columns.items() if col in old_cols and
                       normalized(cell.text) and normalized(cell.text) == normalized(old_cols[col].text)}
            if len(anchors) >= 2 and any(len(a) >= 4 for a in anchors):
                options.append((old_row, old_cols, anchors))
        if len(options) != 1 or options[0][0] in matched_rows:
            continue
        old_row, old_cols, anchors = options[0]
        matched_rows.add(old_row)
        original_rows = [line for line in physical if all(anchor in line for anchor in anchors)]
        reread_rows = [line for line in second if all(anchor in line for anchor in anchors)]
        if len(original_rows) != 1 or len(reread_rows) != 1:
            continue
        for col, cell in columns.items():
            previous_cell = old_cols.get(col)
            if previous_cell is None or atoms(previous_cell.text) == atoms(cell.text) or not atoms(previous_cell.text):
                continue
            value = normalized(previous_cell.text)
            if value and value in original_rows[0] and value in reread_rows[0]:
                changes.append({"local_ref": local[0].ref, "local_row": old_row, "cloud_row": row,
                                "col": col, "local_value": previous_cell.text, "cloud_value": cell.text})
                cells[(row, col)] = replace(cell, text=previous_cell.text)
    if not changes:
        return cloud, []
    grid = replace(after, cells=tuple(cells[(cell.row, cell.col)] for cell in after.cells))
    return [replace(cloud[0], grid=grid, text=grid.text(), source="hybrid")], changes


def _choose(page: PageView, local: list[Block], cloud: list[Block], reread: list[Line], request_box: Box,
            table_repairs: list, field_changes: list[dict]) -> Decision:
    bounds = union(b.bbox for b in [*local, *cloud])
    refs_l = tuple(block.ref for block in local)
    refs_c = tuple(block.ref for block in cloud)
    original = _observations(observed_lines(page.lines, bounds))
    alternate = _observations(observed_lines(reread, bounds))
    before, after = _group_text(local), _group_text(cloud)
    native = page.media == "native_text" and any(not line.from_ocr for line in observed_lines(page.lines, bounds))
    support_l = max(_support(before, original), _support(before, alternate))
    support_c = max(_support(after, original), _support(after, alternate))
    original_support = _support(after, original)
    alternate_support = _support(after, alternate)
    alternate_local_support = _support(before, alternate)
    old_shape, new_shape = _grid_shape(local), _grid_shape(cloud)
    stable_local = bool(reread or native) and support_l >= .90 and (alternate_local_support >= .86 or native and _support(before,original)>=.95)
    metadata = {"local_support": support_l, "cloud_support": support_c, "original_support": original_support,
                "reread_support": alternate_support, "reread_local_support": alternate_local_support,
                "local_shape": old_shape, "cloud_shape": new_shape,
                "original_observation": original, "reread_observation": alternate}
    if field_changes:
        metadata["retained_fields"] = field_changes

    def decision(state, reason):
        return Decision(page.number, bounds, refs_l, refs_c, state, reason, metadata)

    if not cloud:
        return decision("keep_local", "云区域没有对应候选")
    if any(block.source != "local" for block in local):
        return decision("keep_local", "已采纳区域避免重复覆盖")
    if any(coverage(block.bbox, request_box) < .85 for block in local):
        return decision("needs_review", "本地块跨越请求范围，不能整体替换")
    def grid_signature(blocks):
        return [tuple((cell.row,cell.col,cell.rowspan,cell.colspan,normalized(cell.text)) for cell in block.grid.cells)
                for block in blocks if block.grid]

    if normalized(before) == normalized(after) and grid_signature(local)==grid_signature(cloud):
        return decision("keep_local", "两侧内容及结构一致")
    if any(block.kind == "formula" for block in [*local, *cloud]):
        if before and formula_signature(before)==formula_signature(after):
            return decision("keep_local","公式的运算符与数值等价")
        if not local and cloud and support_c>=.73 and atoms(after)<=atoms(original+"\n"+alternate):
            # 云公式只作为保留原位置的候选，仍需确认数学结构。
            metadata["pending_fields"]=[{"reason":"formula_structure_unverified"}]
            return decision("add_region","原件局部文字支持新增公式候选，公式结构待核")
        return decision("needs_review", "公式差异需原件确认")
    critical_conflict = (_critical_conflict(before, after, original, alternate, native) or
                         _identity_conflict(before, after, original, alternate, native))
    if table_repairs:
        reports = [{"ref":repair.block.ref,"row_coverage":repair.row_coverage,"row_score":repair.row_score,
                    "columns":repair.columns,"orientation":repair.orientation,"verified_fields":repair.verified_fields,
                    "changes":repair.changes,"pending_fields":repair.pending_fields} for repair in table_repairs]
        metadata["table_alignment"] = reports
        pending = [{"ref":repair.block.ref,**field} for repair in table_repairs for field in repair.pending_fields]
        # 表格结构可以先恢复，未核实的单元格或整块遗漏值仍保持待复核，不能发布为确认字段。
        missing = (atoms(before) & atoms(original) & (atoms(alternate) if reread else atoms(original) if native else Counter())) - atoms(after)
        if missing:
            pending.extend({"key":key,"count":count,"reason":"confirmed_original_value_missing"} for key,count in missing.items())
        if critical_conflict and not pending:
            pending.append({"reason":"group_critical_fields_unresolved"})
        if pending:
            metadata["pending_fields"] = pending
        row_ok = all((r.row_coverage>=.70 and r.row_score>=.62 and (r.columns>=2 or r.row_score>=.80)) or
                     (r.row_coverage>=.85 and r.row_score>=.75) for r in table_repairs)
        # 旋转、折叠的复杂表可保留结构候选，前提是大部分原件行和多个列锚已得到支持。
        recovery = all(r.row_coverage>=.64 and r.row_score>=.50 and r.columns>=3 for r in table_repairs) and support_c>=.72
        if recovery and not row_ok and (old_shape!=new_shape or any(r.orientation for r in table_repairs)):
            metadata.setdefault("pending_fields",[]).append({"reason":"complex_table_alignment_unverified"})
            return decision("rebuild_table","原件行列证据支持复杂表格候选，残余映射待核")
        # 多行表格修复以空间和行序为依据，整表词频受本地重复及 OCR 换行的影响。
        if row_ok and support_c>=.68 and (not old_shape[0] or grid_signature(local)!=grid_signature(cloud) or support_c>support_l+.02):
            return decision("rebuild_table", "原件行列对齐支持表格重建，逐格保留核验及冲突记录")
        if stable_local and not critical_conflict and old_shape[0] and support_l>=support_c-.02:
            local_tables = [align(block,observed_lines(page.lines,block.bbox)) for block in local if block.grid]
            if all(table.row_coverage>=.72 and table.mean_score>=.65 for table in local_tables):
                metadata.pop("pending_fields",None)  # 云表未采纳，已验证的本地表保留其原始字段。
                return decision("keep_local", "现有表格经原件行列验证，保留已有结构")
        return decision("needs_review", "表格行列或原件文字支撑不足")
    if critical_conflict:
        return decision("needs_review", "关键数字或主体冲突未获得独立区域复核")
    if not local:
        if support_c >= .86 and (alternate_support >= .72 or native or original_support >= .95):
            return decision("add_region", "原始文字框或区域复识支持遗漏块")
        return decision("needs_review", "新增区域缺少足够的原件复核")
    if old_shape[0]:
        if stable_local:
            return decision("keep_local", "本地表格内容经原件复识支持")
        return decision("needs_review", "云正文不能覆盖本地可定位的结构化表格")
    if support_c >= .83 and support_c > support_l + .025:
        return decision("replace_region", "独立区域观察更支持云端文字")
    if alternate_support >= .88 and alternate_support > alternate_local_support + .035:
        return decision("replace_region", "不同分辨率的原件复识支持云端文字")
    if alternate_support>=.80 and alternate_support>alternate_local_support+.07 and support_c>=.80:
        return decision("replace_region","局部复识对云端候选的支持明显优于本地")
    if original_support >= .92 and support_c >= support_l - .005 and len(cloud) != len(local):
        return decision("replace_region", "原始文字框支持修复重复或分块")
    if field_changes and support_c>=.85 and alternate_support>=.80:
        return decision("replace_region", "已复识关键字段与云端文字结构完成细粒度合并")
    if stable_local:
        return decision("keep_local", "本地正文经不同分辨率复识支持，云端差异未采纳")
    if page.media in ("scan","raster_unknown") and support_c>=.67 and support_c>support_l+.09:
        metadata["pending_fields"]=[{"reason":"scan_text_transcription_unverified"}]
        return decision("replace_region","原件局部文字支持云端扫描候选，剩余字词待核")
    return decision("needs_review", "不同文本未达到局部采纳条件")


def merge_region(page: PageView, current: list[Block], candidates: list[Block], reread: list[Line],
                 request_box: Box) -> tuple[list[Block], list[Decision]]:
    if any(block.page != page.number for block in candidates):
        raise ValueError("云候选物理页不一致")
    local = [block for block in current if coverage(block.bbox, request_box) >= .15]
    positions = {block.ref: i for i, block in enumerate(current)}
    replacements = {}
    removed = set()
    additions = []
    decisions = []
    for indices_l, indices_c in _groups(local, candidates):
        group_l = [local[i] for i in indices_l]
        group_c = [candidates[j] for j in indices_c]
        group_c, retained = _retain_verified_cells(group_l, group_c, page, reread)
        repairs = []
        field_changes = []
        new_candidates = []
        for block in group_c:
            if block.grid:
                # 原件框仅用于关联实际观测，云表不生成虚构的单元格框。
                repair = reconcile(block,observed_lines(page.lines,block.bbox),observed_lines(reread,block.bbox),native=page.media=="native_text")
                repairs.append(repair)
                new_candidates.append(repair.block)
            else:
                resolved,changes = _text_fields(block,page,reread)
                field_changes.extend({"ref":block.ref,**change} for change in changes)
                new_candidates.append(resolved)
        group_c, retained_lines = _retain_labeled_lines(group_l,new_candidates,page,reread,request_box)
        field_changes.extend(retained_lines)
        decision = _choose(page, group_l, group_c, reread, request_box, repairs, field_changes)
        if retained:
            decision.observations["retained_local_cells"] = retained
        decisions.append(decision)
        if decision.state not in ("replace_region", "add_region", "rebuild_table"):
            continue
        if group_l:
            indices = [positions[block.ref] for block in group_l]
            # 不允许将中间不相关的栏目或材料搬到其他区域。
            if len(indices) > 1 and max(indices) - min(indices) + 1 != len(indices):
                decisions[-1] = Decision(decision.page, decision.bbox, decision.local_refs,
                                         decision.cloud_refs, "needs_review", "局部阅读顺序不连续", decision.observations)
                continue
            replacements[min(indices)] = group_c
            removed.update(indices)
        else:
            additions.extend(group_c)
    output = []
    for i, block in enumerate(current):
        output.extend(replacements.get(i, []))
        if i not in removed:
            output.append(block)
    for block in additions:
        # 新区域按同列附近的物理顺序插入，不重新排序已经存在的本地证据。
        next_index = next((i for i, other in enumerate(output) if other.bbox[1] > block.bbox[3] and
                           min(other.bbox[2], block.bbox[2]) > max(other.bbox[0], block.bbox[0])), len(output))
        output.insert(next_index, block)
    return output, decisions
