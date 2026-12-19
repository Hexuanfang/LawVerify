"""基于业务、版面与原始文字框的独立质量检查。"""

from dataclasses import dataclass
from decimal import Decimal
import re
from statistics import median
import unicodedata

from .hybrid_regions import (Block, FULL_PAGE, Issue, Line, PageView, Region, area,
                             coverage, expand, intersection, normalized, union)
from .hybrid_text import atoms, decimal_value, labeled_values, line_supported, text_similarity

POLICY_VERSION = "hybrid-regions-v3"


def fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower())
                   if not unicodedata.combining(c))


_BANK = re.compile(r"account\s*statement|bank\s*statement|statement\s*of\s*account|sao\s*ke\s*tai\s*khoan|交易流水|银行流水|账户流水|对账单|账户明细|交易明细")
_LEGAL_TITLE = re.compile(r"判决书|裁定书|起诉状|答辩状|上诉状|庭审笔录|裁决书|证据目录|举证通知书|调解协议书|送达回证|买卖合同|\b(?:judgment|court order|affidavit|statement of claim|contract)\b")
_LEGAL_BODY = re.compile(r"原告|被告|本院|法院|诉讼|案号|民事|合同|\b(?:court|judicial|proceedings|statutory|regulations?|sub-paragraph|tribunal|legislation)\b")
_RECEIPT = re.compile(r"发票|付款收据|购物小票|缴费凭证|费用报销单|银行回单|付款凭证|\b(?:receipt|invoice|tax invoice|payment voucher|cash bill)\b|hoa\s*don|phieu\s*thu")
_RECEIPT_FIELDS = re.compile(r"合计|实付|应付|税额|发票号|票据号|\b(?:subtotal|grand total|total|cash|change|gst|vat|tax|amount paid|qty)\b")
_BALANCE = r"余额|so\s*du|balance"
_DEBIT = r"支出|借方|withdraw|debit|\bno\b"
_CREDIT = r"收入|贷方|deposit|credit|\bco\b"


@dataclass(frozen=True)
class PageType:
    business: str
    media: str
    flags: tuple[str, ...]
    reasons: tuple[str, ...]


def row_groups(lines: list[Line]) -> list[list[Line]]:
    if not lines:
        return []
    tolerance = median(line.bbox[3] - line.bbox[1] for line in lines) * .62
    rows = []
    for line in sorted(lines, key=lambda l: ((l.bbox[1] + l.bbox[3]) / 2, l.bbox[0])):
        y = (line.bbox[1] + line.bbox[3]) / 2
        if not rows or abs(y - median((item.bbox[1] + item.bbox[3]) / 2 for item in rows[-1])) > tolerance:
            rows.append([])
        rows[-1].append(line)
    return [sorted(row, key=lambda l: l.bbox[0]) for row in rows]


def number(value: str) -> Decimal | None:
    return decimal_value(value)


def complex_table(block: Block) -> bool:
    grid = block.grid
    return bool(grid and (grid.rows >= 6 and grid.cols >= 4 or grid.rows * grid.cols >= 40 or
                          any(c.rowspan > 1 or c.colspan > 1 for c in grid.cells)))


def aligned_numeric_rows(page: PageView) -> list[list[Line]]:
    rows = [row for row in row_groups(page.lines) if len(row) >= 3 and
            sum(number(line.text) is not None for line in row) >= 2]
    if len(rows) < 3:
        return []
    # 确认至少两个数值列在相邻行之间具有重复的右侧锚点。
    result = []
    for row in rows:
        numerical = [line.bbox[2] for line in row if number(line.text) is not None]
        matching = sum(sum(any(abs(x - other.bbox[2]) < .035 and number(other.text) is not None
                               for other in candidate) for x in numerical) >= 2
                       for candidate in rows)
        if matching >= 3:
            result.append(row)
    return result


def classify(page: PageView) -> PageType:
    source = page.lines or [Line(block.bbox, block.text, True) for block in page.blocks]
    headings = [fold(line.text).strip() for line in source if line.bbox[1] < .32]
    top = " ".join(headings)
    all_text = fold(" ".join(line.text for line in source))
    reasons = []
    business = "unknown"
    flags = []
    legal_title = any(_LEGAL_TITLE.fullmatch(line) or (len(line) <= 45 and _LEGAL_TITLE.search(line)) for line in headings)
    bank_title = any(_BANK.match(line) or (len(line) <= 40 and _BANK.search(line) and not _LEGAL_BODY.search(line)) for line in headings)
    bank_grid = re.search(_BALANCE, all_text) and re.search(_DEBIT, all_text) and re.search(_CREDIT, all_text)
    if bank_title or bank_grid and not legal_title:
        business = "bank_statement"
        reasons.append("statement_title_or_columns")
    elif legal_title or len(_LEGAL_BODY.findall(all_text)) >= 4:
        business = "legal_prose"
        reasons.append("legal_title_or_repeated_legal_context")
    elif _RECEIPT.search(top) or len(set(_RECEIPT_FIELDS.findall(all_text))) >= 2:
        business = "receipt"
        reasons.append("receipt_title_or_totals_fields")
    if any(complex_table(block) for block in page.blocks):
        flags.append("complex_table")
    if aligned_numeric_rows(page):
        flags.append("financial_grid")
    media = page.media
    if re.search(r"扫描(?:件|材料|记录|移交|勘验|会议|收件|送货)|scanned\s+(?:copy|document)", top):
        media = "scan"
        reasons.append("explicit_scan_heading")
    return PageType(business, media, tuple(flags), tuple(reasons))


def _ledger_issues(page: PageView, block: Block) -> list[Issue]:
    if not block.grid:
        return []
    grid = block.grid
    roles = {}
    for cell in grid.cells:
        if cell.row > 2 or cell.colspan != 1:
            continue
        text = fold(cell.text)
        for role, pattern in (("balance", _BALANCE), ("debit", _DEBIT), ("credit", _CREDIT),
                              ("amount", r"金额|amount|so\s*tien|transaction amount")):
            if re.fullmatch(pattern + r"(?:\s*\([^)]*\))?", text.strip()):
                roles[role] = cell.col, cell.row
    separate = {"balance", "debit", "credit"}.issubset(roles)
    selected = ("balance", "debit", "credit") if separate else ("balance", "amount")
    if not all(role in roles for role in selected) or len({roles[role][0] for role in selected}) != len(selected):
        if "balance" not in roles:
            return []  # 同一页可包含账户信息或非流水附表。
        return [Issue("bank_balance_uncheckable", page.number, block.bbox, "未唯一确定流水余额与收支列", "unknown")]
    values = {(cell.row, cell.col): cell.text for cell in grid.cells if cell.rowspan == cell.colspan == 1}
    rows = []
    for row in range(max(roles[role][1] for role in selected) + 1, grid.rows):
        amounts = {}
        for role in selected:
            col, _ = roles[role]
            value = values.get((row, col))
            if value is None:
                break
            if role == "amount":
                mark = re.fullmatch(r"\s*(.*?)\s*(CR|DR)\s*", value, re.I)
                data = number(mark.group(1)) if mark else number(value)
                if mark and data is not None:
                    data = abs(data) * (-1 if mark.group(2).upper() == "DR" else 1)
                amounts[role] = data
            else:
                amounts[role] = Decimal(0) if role != "balance" and not value.strip() else number(value)
        if len(amounts) == len(selected) and all(v is not None for v in amounts.values()):
            if separate:
                amounts["amount"] = amounts["credit"] - amounts["debit"]
            rows.append((row, amounts))
    # 只有两个以上相邻关系可校验时才判定排序方向。
    pairs = [(previous, current) for previous, current in zip(rows, rows[1:]) if previous[0] + 1 == current[0]]
    if len(pairs) < 2:
        return [Issue("bank_balance_uncheckable", page.number, block.bbox, "可比较的连续余额不足", "unknown")]
    forward = [abs(a[1]["balance"] + b[1]["amount"] - b[1]["balance"]) <= Decimal(".01") for a, b in pairs]
    reverse = [abs(b[1]["balance"] + a[1]["amount"] - a[1]["balance"]) <= Decimal(".01") for a, b in pairs]
    if sum(forward) == sum(reverse) or max(sum(forward), sum(reverse)) == 0:
        return [Issue("bank_balance_direction_unknown", page.number, block.bbox, "流水排序或金额语义不唯一", "unknown")]
    hits = forward if sum(forward) > sum(reverse) else reverse
    return [Issue("bank_balance_mismatch", page.number, block.bbox,
                  f"{sum(not hit for hit in hits)} 个连续余额不闭合")] if not all(hits) else []


def _receipt_issues(page: PageView, block: Block) -> list[Issue]:
    if not block.grid:
        return []
    roles = {}
    patterns = {"qty": r"数量|qty|quantity", "unit": r"单价|unit price|price per unit",
                "amount": r"金额|amount|line total|小计"}
    for cell in block.grid.cells:
        if cell.row <= 2 and cell.colspan == 1:
            for role, pattern in patterns.items():
                if re.fullmatch(pattern, fold(cell.text).strip()):
                    roles[role] = (cell.col, cell.row)
    if set(roles) != set(patterns) or len({col for col, _ in roles.values()}) != 3:
        return []
    cells = {(cell.row, cell.col): cell.text for cell in block.grid.cells if cell.rowspan == cell.colspan == 1}
    checked = 0
    mismatched = 0
    for row in range(max(r for _, r in roles.values()) + 1, block.grid.rows):
        values = {role: number(cells.get((row, col), "")) for role, (col, _) in roles.items()}
        if all(value is not None for value in values.values()):
            checked += 1
            mismatched += abs(values["qty"] * values["unit"] - values["amount"]) > Decimal(".01")
    if checked and mismatched:
        return [Issue("receipt_line_arithmetic", page.number, block.bbox,
                      f"{mismatched} 行数量、单价、金额关系不闭合，需核对折扣与舍入")]
    return []


def inspect(page: PageView, kind: PageType, nonblank: bool | None = None,
            corroboration: list[Line] | None = None, independent: list[Line] | None = None,
            verified_tables: set[str] | None = None) -> list[Issue]:
    result = []
    if not page.blocks and nonblank is not False:
        result.append(Issue("missing_page_text", page.number, FULL_PAGE,
                            "无可定位文本且页面并非已确认空白", "issue" if nonblank else "unknown"))
    orphan = []
    for line in page.lines:
        content = normalized(line.text)
        if len(content) < 2:
            continue
        overlapping = [block for block in page.blocks if coverage(line.bbox, expand(block.bbox, .005, .005)) >= .55]
        if not overlapping or not any(line_supported(line.text, block.text) for block in overlapping):
            # 表格有多个列单元格，文字行可横跨多个块。
            together = " ".join(block.text for block in overlapping)
            if line_supported(line.text, together):
                continue
            witnesses = [other for other in corroboration or [] if max(coverage(other.bbox, line.bbox),
                         coverage(line.bbox, other.bbox)) >= .65 and text_similarity(line.text, other.text) >= .55]
            if witnesses and any(line_supported(other.text, together) for other in witnesses):
                continue
            # 云表及原件行列对齐均已验证时，状态/说明列的实际汉字不应因为原始
            # OCR 将其错读成数字而留下伪造的数值冲突。需要同位置复识与唯一格文本共同支持。
            if re.fullmatch(r"\d+",line.text.strip()) and verified_tables:
                stable=[other for other in (corroboration or [])+(independent or []) if not atoms(other.text) and
                        max(coverage(line.bbox,other.bbox),coverage(other.bbox,line.bbox))>=.75]
                resolved_table=False
                for block in overlapping:
                    if block.ref not in verified_tables or block.grid is None:continue
                    descriptive={cell.col for cell in block.grid.cells if cell.row==0 and re.fullmatch(r"状态|结论|说明|备注|名称|项目|摘要|status|description|remarks|item",fold(cell.text).strip())}
                    for other in stable:
                        matches=[cell for cell in block.grid.cells if cell.col in descriptive and cell.row>0 and normalized(cell.text)==normalized(other.text)]
                        if len(matches)==1 and len(normalized(other.text))>=2:
                            resolved_table=True;break
                    if resolved_table:break
                if resolved_table:
                    result.append(Issue("unmapped_ocr_line",page.number,line.bbox,"已核验表格说明列与同位置复识一致，原始数字为 OCR 误识","resolved"))
                    continue
            # 针对残存 OCR 行分歧，真正不同的本地引擎可提供同物理位置的第三观测。
            # 原始关键值、显式带标签字段若与结果冲突，仍交给关键值核验路径。
            if overlapping and not (atoms(line.text)-atoms(together)) and not any(
                    (label,key) not in {(a,d) for a,_,_,d in labeled_values(together)} for label,_,_,key in labeled_values(line.text)):
                third=[other for other in independent or [] if max(coverage(other.bbox,line.bbox),coverage(line.bbox,other.bbox))>=.70
                       and text_similarity(line.text,other.text)>=.45]
                if any(line_supported(other.text,together,threshold=.94) for other in third):
                    result.append(Issue("unmapped_ocr_line",page.number,line.bbox,"异构原件 OCR 在相同物理位置支持保留结果", "resolved"))
                    continue
            orphan.append(line)
    for row in row_groups(orphan):
        result.append(Issue("unmapped_ocr_line", page.number, union(line.bbox for line in row),
                            "原始识别行未在相同物理区域的输出中完整出现"))
    numerical = aligned_numeric_rows(page)
    if numerical:
        bounds = union(line.bbox for row in numerical for line in row)
        tables = [block for block in page.blocks if block.kind == "table" and block.grid]
        if not any(coverage(bounds, expand(table.bbox)) >= .75 and table.grid.rows >= len(numerical) * .75 for table in tables):
            result.append(Issue("numeric_grid_missing_rows", page.number, bounds, "原始对齐数字行未得到相应表格结构"))
    for block in page.blocks:
        if block.kind == "table" and not block.grid:
            result.append(Issue("invalid_local_table", page.number, block.bbox, "本地表格占位结构无效"))
        if kind.business == "bank_statement" and block.kind == "table":
            result.extend(_ledger_issues(page, block))
        elif kind.business == "receipt" and block.kind == "table":
            result.extend(_receipt_issues(page, block))
    for i, block in enumerate(page.blocks):
        for other in page.blocks[:i]:
            if (normalized(block.text) == normalized(other.text) and normalized(block.text) and
                    max(coverage(block.bbox, other.bbox), coverage(other.bbox, block.bbox)) >= .85):
                result.append(Issue("duplicate_block", page.number, union((block.bbox, other.bbox)), "同一原件位置重复输出"))
    return result


def plan_regions(page: PageView, kind: PageType, issues: list[Issue]) -> list[Region]:
    targets = []
    if kind.business in ("bank_statement", "receipt"):
        # 单据及流水包括表头、账户和合计，使用完整页面避免字段错归属。
        targets.append(Region(page.number, FULL_PAGE, (kind.business,)))
    elif kind.media == "scan":
        targets.append(Region(page.number, FULL_PAGE, ("scan",)))
    else:
        complex_blocks=[block for block in page.blocks if complex_table(block)]
        vertical_lines=sum(line.bbox[3]-line.bbox[1]>1.8*(line.bbox[2]-line.bbox[0]) for line in page.lines)
        if complex_blocks and (vertical_lines>=max(4,len(page.lines)*.15) or len(complex_blocks)>1):
            targets.append(Region(page.number,FULL_PAGE,("complex_table_context",)))
        for block in page.blocks:
            if complex_table(block):
                near = [b.bbox for b in page.blocks if b.kind == "text" and
                        0 <= block.bbox[1] - b.bbox[3] <= .035 and
                        min(b.bbox[2], block.bbox[2]) > max(b.bbox[0], block.bbox[0])]
                targets.append(Region(page.number, expand(union([block.bbox, *near])), ("complex_table",)))
        if kind.media == "raster_unknown" and kind.business != "legal_prose" and not targets:
            targets.append(Region(page.number, FULL_PAGE, ("raster_unknown",)))
    for issue in issues:
        bounds = expand(issue.bbox)
        for block in page.blocks:
            if (block.kind == "table" and intersection(issue.bbox, block.bbox) > 0 or
                    coverage(issue.bbox, block.bbox) >= .55):
                bounds = expand(union((bounds, block.bbox)))
        targets.append(Region(page.number, bounds, (issue.rule,)))
    if any(region.bbox == FULL_PAGE for region in targets):
        return [Region(page.number, FULL_PAGE, tuple(sorted({reason for r in targets for reason in r.reasons})))]
    merged = []
    for region in targets:
        matches = [other for other in merged if intersection(region.bbox, other.bbox) > 0 and
                   max(coverage(region.bbox, other.bbox), coverage(other.bbox, region.bbox)) >= .3]
        if not matches:
            merged.append(region)
            continue
        merged = [other for other in merged if other not in matches]
        merged.append(Region(page.number, union([region.bbox, *(r.bbox for r in matches)]),
                             tuple(sorted({reason for r in [region, *matches] for reason in r.reasons}))))
    if len(merged) > 3 or any(area(region.bbox) >= (.48 if "complex_table" in region.reasons else .6) for region in merged):
        return [Region(page.number, FULL_PAGE, tuple(sorted({reason for r in merged for reason in r.reasons})))]
    return merged
