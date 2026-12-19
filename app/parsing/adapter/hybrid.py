"""混合解析区域的统一解析结果及本地原图复识。"""

from dataclasses import asdict, dataclass, replace
from pathlib import Path
import re
from time import perf_counter

from PIL import Image, ImageOps

from .glm_ocr import VisualSource
from .hybrid_regions import Block, Box, Grid, GridCell, Line, box, local_pages, coverage, intersection, union, area, expand
from .hybrid_text import atoms
from .layout_order import reorder_with_layout
from .merge import Decision, merge_region, observed_lines
from .quality import classify, inspect
from .table_alignment import align
from .windows_ocr import chinese_text, read_chinese


class LocalRereader:
    """使用随包 OCR 模型对原件区域进行不同分辨率的复识。"""

    def __init__(self, threads: int = 4):
        from docling.datamodel.accelerator_options import AcceleratorOptions
        from docling.models.stages.ocr.rapid_ocr_model import RapidOcrModel
        from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline

        options = StandardPdfPipeline.get_default_options().ocr_options
        artifacts = Path(__file__).resolve().parents[1] / "docling-cpu" / "models"
        self.model = RapidOcrModel(enabled=True, artifacts_path=artifacts, options=options,
                                   accelerator_options=AcceleratorOptions(device="cpu", num_threads=threads))

    @staticmethod
    def _prepare(image: Image.Image,bounds: Box,quarter: int):
        w, h = image.size
        l, t, r, b = bounds
        left, top = max(0, int(l * w)), max(0, int(t * h))
        right, bottom = min(w, int(r * w + .999)), min(h, int(b * h + .999))
        crop = image.crop((left, top, right, bottom))
        if quarter:crop=crop.rotate(quarter*90,expand=True)
        return crop,(left/w,top/h,right/w,bottom/h)

    @staticmethod
    def _map(lines: list[Line], bounds: Box,quarter: int) -> list[Line]:
        result=[]
        left,top,right,bottom=bounds
        for line in lines:
            l,t,r,b=line.bbox
            if quarter==1:l,t,r,b=1-b,l,1-t,r
            elif quarter==2:l,t,r,b=1-r,1-b,1-l,1-t
            elif quarter==3:l,t,r,b=t,1-r,b,1-l
            try:original=box((left+l*(right-left),top+t*(bottom-top),left+r*(right-left),top+b*(bottom-top)))
            except ValueError:continue
            result.append(replace(line,bbox=original))
        return result

    def read(self, image: Image.Image, bounds: Box, *, quarter: int=0) -> list[Line]:
        import numpy as np

        crop,original_bounds=self._prepare(image,bounds,quarter)
        scale = 1.35 if max(crop.size) < 2000 else .8
        crop = ImageOps.autocontrast(crop.resize((max(1, round(crop.width * scale)),
                                                  max(1, round(crop.height * scale))), Image.Resampling.BICUBIC), cutoff=.5)
        result = self.model.reader(np.asarray(crop), use_det=True, use_cls=True, use_rec=True)
        if result is None or result.boxes is None:
            return []
        lines = []
        for points, text in zip(result.boxes, result.txts, strict=True):
            xs = [float(point[0]) / crop.width for point in points]
            ys = [float(point[1]) / crop.height for point in points]
            try:
                pixel = box((min(xs), min(ys), max(xs), max(ys)))
            except ValueError:
                continue
            if text.strip():
                lines.append(Line(pixel,text,True))
        return self._map(lines,original_bounds,quarter)

    def independent(self,image: Image.Image,bounds: Box,*,quarter: int=0) -> list[Line]:
        crop,original_bounds=self._prepare(image,bounds,quarter)
        return self._map(read_chinese(crop),original_bounds,quarter)


def block_from_dict(value: dict) -> Block:
    data = value.get("grid")
    grid = Grid(data["rows"], data["cols"], tuple(GridCell(**cell) for cell in data["cells"])) if data else None
    if grid and not any(cell.header for cell in grid.cells):
        headers = re.compile(r"日期|时间|摘要|借方|贷方|收入|支出|余额|金额|单价|数量|名称|序号|规格|date|description|debit|credit|balance|qty|amount|unit price", re.I)
        first = [cell for cell in grid.cells if cell.row == 0 and headers.fullmatch(cell.text.strip())]
        if len(first) >= 2:
            grid = replace(grid, cells=tuple(replace(cell, header=True) if cell in first else cell for cell in grid.cells))
    return Block(value["page"], box(value["bbox"]), value["ref"], value["kind"], value["text"],
                 value["order"], grid, value["source"])


@dataclass
class ResolvedDocument:
    markdown: str
    blocks: list[Block]
    decisions: list[Decision]
    requests_needing_review: list[dict]
    seconds: float
    reread_seconds: float
    reread_count: int
    status: str
    post_issues: list[dict]
    rotated_rereads: int=0
    independent_rereads: int=0
    independent_adoptions: int=0


def _pending(choices: list[Decision]) -> bool:
    return any(d.state=="needs_review" or d.observations.get("pending_fields") for d in choices)


def _candidate_rank(choices: list[Decision]):
    pending=sum(d.state=="needs_review" or bool(d.observations.get("pending_fields")) for d in choices)
    accepted=sum(d.state in ("rebuild_table","replace_region","add_region") for d in choices)
    fields=sum(len(d.observations.get("pending_fields",[])) for d in choices if d.state!="keep_local")
    return pending,-accepted,fields


def _prefer_candidate(old_blocks,old_choices,new_blocks,new_choices,source_lines,standard_lines):
    # 不因切换复识引擎/方向而丢弃此前从原件两次识别中共同支持的数值。
    confirmed=atoms("\n".join(l.text for l in source_lines)) & atoms("\n".join(l.text for l in standard_lines))
    older=atoms("\n".join(b.text for b in old_blocks)); newer=atoms("\n".join(b.text for b in new_blocks))
    if (older & confirmed)-newer:return False
    return _candidate_rank(new_choices)<_candidate_rank(old_choices)


def resolve_document(path: Path, source_sha256: str, local: dict, local_markdown: str,
                     region_result: dict, rereader: LocalRereader | None = None) -> ResolvedDocument:
    """复用同一材料哈希绑定的本地数据和已获取的云候选进行区域级合并。"""
    if local.get("sha256") != source_sha256 or region_result.get("sha256") != source_sha256:
        raise ValueError("解析产物与原件版本不符")
    started = perf_counter()
    decisions = []
    unresolved = []
    resolved = []
    reread_seconds = 0.0
    reread_count = 0
    rotated_rereads=0
    independent_rereads=0
    independent_adoptions=0
    post_issues = []
    with VisualSource(path, source_sha256) as source:
        pages = local_pages(local, source.page_count, ["raster_unknown"] * source.page_count)
        for page in pages:
            page.media = source.media(page.number, page.lines)
            current = page.blocks[:]
            image = None
            corroboration = []
            independent_observations=[]
            page_start=len(decisions)
            unresolved_start=len(unresolved)
            for request in region_result.get("requests", []):
                if request["region"]["page"] != page.number:
                    continue
                if request["status"] not in ("success","partial_response"):
                    unresolved.append({"region": request["region"], "status": request["status"],
                                       "request_id": request.get("request_id")})
                    continue
                candidates = [block_from_dict(block) for block in request.get("blocks", [])]
                if request["status"]=="partial_response":
                    bad=[box(item["bbox"]) for item in request.get("invalid_blocks",[])]
                    unresolved.extend({"region":item,"status":"invalid_cloud_table","request_id":request.get("request_id")} for item in request.get("invalid_blocks",[]))
                    # 出错表格的原件区域须继续保留。相邻有效块不得整体覆盖含该表的本地块。
                    protected=[block for block in current if any(intersection(block.bbox,value)>0 for value in bad)]
                    candidates=[block for block in candidates if not any(intersection(block.bbox,value)>0 for value in bad)
                                and not any(max(coverage(block.bbox,guard.bbox),coverage(guard.bbox,block.bbox))>=.50 for guard in protected)]
                if not candidates:
                    unresolved.append({"region": request["region"], "status": "empty_cloud_result",
                                       "request_id": request.get("request_id")})
                    continue
                bounds = box(request["region"]["bbox"])
                selected, choices = merge_region(page, current, candidates, [], bounds)
                if rereader is not None and _pending(choices):
                    before = perf_counter()
                    if image is None:
                        image = source.render(page.number)
                    try:
                        lines = rereader.read(image, bounds)
                        reread_count += 1
                        corroboration.extend(lines)
                        selected, choices = merge_region(page, current, candidates, lines, bounds)
                        source_lines=observed_lines(page.lines,bounds)
                        if _pending(choices):
                            enhanced=list(lines)
                            rotations=[]
                            for block in candidates:
                                if not block.grid:continue
                                observed=observed_lines(source_lines,block.bbox)
                                matched=align(block,observed)
                                if matched.orientation and (matched.row_coverage<.88 or matched.mean_score<.78):
                                    rotations.append((block.bbox,matched.orientation))
                            if not rotations and source_lines and sum(l.bbox[3]-l.bbox[1]>1.8*(l.bbox[2]-l.bbox[0]) for l in source_lines)>=len(source_lines)*.30:
                                rotations.append((bounds,1))
                            for target,quarter in rotations[:2]:
                                turned=rereader.read(image,target,quarter=quarter);rotated_rereads+=1
                                if not turned:continue
                                alternate=[line for line in enhanced if coverage(line.bbox,target)<.7]+turned
                                better,decisions2=merge_region(page,current,candidates,alternate,bounds)
                                if _prefer_candidate(selected,choices,better,decisions2,source_lines,lines):
                                    selected,choices=better,decisions2;enhanced=alternate
                            if enhanced!=lines:corroboration.extend(enhanced)
                        if _pending(choices) and chinese_text(" ".join(b.text for b in candidates)):
                            independent_rereads+=1
                            independent_lines=rereader.independent(image,bounds)
                            if independent_lines:
                                independent_observations.extend(independent_lines)
                                better,decisions2=merge_region(page,current,candidates,independent_lines,bounds)
                                if _prefer_candidate(selected,choices,better,decisions2,source_lines,lines):
                                    selected,choices=better,decisions2;independent_adoptions+=1
                                    corroboration.extend(independent_lines)
                    except (ValueError, RuntimeError) as exc:
                        unresolved.append({"region": request["region"], "status": "reread_failed", "error": str(exc)})
                    reread_seconds += perf_counter() - before
                current = selected
                decisions.extend(choices)
                if area(bounds)>=.98:
                    reordered,observation=reorder_with_layout(current,candidates)
                    if observation:
                        decisions.append(Decision(page.number,union(b.bbox for b in current),tuple(b.ref for b in current),
                                                  tuple(b.ref for b in candidates),"reorder_page","原件栏位几何与云布局共同支持阅读顺序修复",observation))
                        current=reordered
            resolved.extend(current)
            resolved_page = replace(page, blocks=current)
            # 原始文字行仍可核对全部已采纳区域，重新检查有无残留遗漏和结构异常。
            blank = next((p.get("blank", False) for p in region_result.get("pages", []) if p["number"] == page.number), False)
            kind=classify(resolved_page)
            verified_tables={report["ref"] for decision in decisions[page_start:] if decision.state=="rebuild_table" and not decision.observations.get("pending_fields")
                             for report in decision.observations.get("table_alignment",[]) if report["row_coverage"]>=.88 and report["row_score"]>=.78 and report["columns"]>=2}
            checked=inspect(resolved_page,kind,not blank,corroboration,independent_observations,verified_tables)
            # 先保留所有质量问题。在仅有文字覆盖残差的页面上使用异构 OCR 复核，
            # 无法核对的区域仍需人工复核，不因云端已成功而消失。
            remaining=[issue for issue in checked if issue.status=="issue" and issue.rule=="unmapped_ocr_line"]
            if (remaining and rereader is not None and not _pending(decisions[page_start:]) and len(unresolved)==unresolved_start
                    and chinese_text(" ".join(b.text for b in current))):
                before=perf_counter()
                if image is None:image=source.render(page.number)
                target=expand(union(issue.bbox for issue in remaining))
                independently_read=rereader.independent(image,target);independent_rereads+=1
                if independently_read:
                    independent_observations.extend(independently_read)
                    updated=inspect(resolved_page,kind,not blank,corroboration,independent_observations,verified_tables)
                    if sum(i.status=="issue" for i in updated)<sum(i.status=="issue" for i in checked):independent_adoptions+=1
                    checked=updated
                reread_seconds+=perf_counter()-before
            for issue in checked:
                if issue.rule=="numeric_grid_missing_rows" and issue.status=="issue":
                    candidates=[b for b in current if b.grid and coverage(issue.bbox,expand(b.bbox))>=.75]
                    evidence=[align(b,observed_lines(page.lines,b.bbox)) for b in candidates]
                    if any(a.row_coverage>=.88 and a.mean_score>=.78 and len(a.columns)>=2 for a in evidence):
                        issue=replace(issue,status="resolved",detail="经完整原件逻辑行及列锚对齐复核")
                post_issues.append(asdict(issue))
    changed = any(choice.state in ("replace_region", "add_region", "rebuild_table","reorder_page") for choice in decisions)
    markdown = "\n\n".join(block.markdown() for block in resolved) if changed else local_markdown
    actionable = any(issue["status"] == "issue" for issue in post_issues)
    status = "needs_review" if unresolved or actionable or any(choice.state == "needs_review" or choice.observations.get("pending_fields") for choice in decisions) else "success"
    if region_result.get("status") != "completed" or local.get("status") != "success" and not markdown.strip():
        status = "needs_review"
    return ResolvedDocument(markdown, resolved, decisions, unresolved, perf_counter() - started,
                            reread_seconds, reread_count, status, post_issues,rotated_rereads,independent_rereads,independent_adoptions)
