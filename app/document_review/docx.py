import hashlib
import io
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import BadZipFile, ZipFile


PART = "word/document.xml"
NAMESPACES = {
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
}
FILE_LIMIT = 64 * 1024 * 1024
XML_LIMIT = 16 * 1024 * 1024

SECTIONS = {
    "当事人信息": "metadata", "诉讼请求": "request", "答辩请求": "request", "上诉请求": "request",
    "反诉请求": "request", "仲裁请求": "request", "反请求": "request",
    "事实与理由": "fact", "事实和理由": "fact", "事实及理由": "fact",
    "事实经过": "fact", "答辩意见": "fact", "答辩理由": "fact", "上诉理由": "fact", "代理意见": "fact", "争议焦点": "fact",
    "证据目录": "exhibit", "证据清单": "exhibit", "证据和证据来源": "exhibit",
    "附件": "exhibit", "附件清单": "exhibit", "法律依据": "legal", "法律依据及附件": "legal",
}
SECTION = re.compile(
    r"^\s*(?:[一二三四五六七八九十\d]+[、．.]\s*)?"
    r"(?P<label>" + "|".join(sorted(SECTIONS, key=len, reverse=True)) + r")(?:\s*[:：]\s*|\s*$)"
)
METADATA = re.compile(
    r"^\s*(?:原告|被告|答辩人|被答辩人|原审原告|原审被告|上诉人|被上诉人|"
    r"申请人|被申请人|反请求申请人|反请求被申请人|案号|具状人|此致|法定代表人|委托诉讼代理人|住所地|统一社会信用代码)\s*[:：]|^\s*此致\s"
    r"|^\s*[\d〇零一二三四五六七八九十]{4,}年\s*[\d一二三四五六七八九十]{1,3}月"
    r"\s*[\d一二三四五六七八九十]{1,3}日\s*$"
)
REQUEST = re.compile(r"^\s*(?:[一二三四五六七八九十\d]+[、．.]\s*)?判令")
TITLE = re.compile(r"^\s*(?:民事起诉状|起诉状|民事答辩状|答辩状|民事上诉状|上诉状|催款函|还款通知函|仲裁申请书|仲裁答辩书|仲裁反请求申请书)\s*$")
IGNORED = {"pPr", "rPr", "bookmarkStart", "bookmarkEnd", "proofErr", "lastRenderedPageBreak",
           "commentRangeStart", "commentRangeEnd", "commentReference", "permStart", "permEnd"}
REVISIONS = {"ins", "del", "moveFrom", "moveTo", "pPrChange", "rPrChange", "trPrChange",
             "tblPrChange", "tcPrChange", "cellIns", "cellDel", "cellMerge"}
SKIPPED = {"drawing", "pict", "object", "footnoteReference", "endnoteReference", "fldChar",
           "fldSimple", "instrText", "sdt", "AlternateContent", "altChunk"}


class DocumentTree(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("DOCX 正文含不支持的 XML 文档类型声明")


def read_document(path: Path, *, include_structure=False):
    if path.suffix.lower() != ".docx":
        raise ValueError("当前待核文书入口支持 DOCX")
    with path.open("rb") as source:
        data = source.read(FILE_LIMIT + 1)
    return read_document_data(data, path.name, str(path), include_structure=include_structure)


def read_document_data(data, name, path="", *, include_structure=False):
    if len(data) > FILE_LIMIT:
        raise ValueError("DOCX 超过 64 MiB 读取上限")

    try:
        with ZipFile(io.BytesIO(data)) as archive:
            if archive.getinfo(PART).file_size > XML_LIMIT:
                raise ValueError("DOCX 正文超过 16 MiB 读取上限")
            root = ET.fromstring(archive.read(PART), parser=ET.XMLParser(target=DocumentTree()))
            parts = archive.namelist()
    except (BadZipFile, KeyError, RuntimeError, ET.ParseError) as error:
        raise ValueError("无法读取 DOCX 正文，文书可能已损坏或加密") from error

    namespace, _, tag = root.tag.rpartition("}")
    if tag != "document" or namespace[1:] not in NAMESPACES:
        raise ValueError("DOCX 主文档格式不受支持")
    reader = BodyReader(namespace + "}", include_structure=include_structure)
    body = root.find(reader.tag("body"))
    if body is None:
        raise ValueError("DOCX 缺少正文部件")

    blocks = reader.read(body)
    coverage_parts = [part for part in parts if re.fullmatch(r"word/(?:header\d*|footer\d*|footnotes|endnotes)\.xml", part)]
    if coverage_parts:
        reader.limitations.append({"part": PART, "reason": "页眉页脚或注释部件未纳入正文分块"})
    if not blocks and not reader.limitations:
        reader.limitations.append({"part": PART, "reason": "正文为空白"})
    report = {
        "file": name,
        "path": path,
        "sha256": hashlib.sha256(data).hexdigest(),
        "limitations": reader.limitations,
        "blocks": blocks,
        "coverage_parts": coverage_parts,
    }
    if include_structure:
        report["structure_inventory"] = reader.structure
    return report


class BodyReader:
    def __init__(self, namespace, *, include_structure=False):
        self.namespace = namespace
        self.section = None
        self.section_kind = "general"
        self.limitations = []
        self.structure = []
        self.include_structure = include_structure

    def register(self, kind, position, **details):
        if self.include_structure:
            self.structure.append({"kind": kind, "position": position.copy(), **details})

    def tag(self, name):
        return self.namespace + name

    def read(self, body):
        blocks = []
        for index, element in enumerate(body, 1):
            anchor = {"part": PART, "body_index": index}
            if element.tag == self.tag("p"):
                block = self.paragraph(element, anchor)
                if block is not None:
                    blocks.append(block)
            elif element.tag == self.tag("tbl"):
                blocks.extend(self.table(element, anchor))
            elif element.tag != self.tag("sectPr") and element.tag not in map(self.tag, IGNORED):
                self.limitations.append({**anchor, "reason": "未处理的正文元素"})
            else:
                self.register("structural_element", anchor, element=element.tag.rsplit("}", 1)[-1])
        for index, block in enumerate(blocks, 1):
            block["id"] = f"b{index}"
        return blocks

    def text(self, paragraph, issues, anchor=None):
        if {node.tag for node in paragraph.iter()}.intersection(map(self.tag, REVISIONS)):
            issues.add("含未判读的修订")

        offset = 0

        def piece(value):
            nonlocal offset
            offset += len(value)
            return value

        def read(container):
            for node in container:
                name = node.tag.removeprefix(self.namespace)
                if name == "t":
                    yield piece(node.text or "")
                elif name == "tab":
                    yield piece("\t")
                elif name in {"br", "cr"}:
                    if anchor is not None and node.get(self.tag("type")) == "page":
                        self.register("page_break", anchor, offset=offset, basis="explicit")
                    yield piece("\n")
                elif name == "noBreakHyphen":
                    yield piece("‑")
                elif name == "lastRenderedPageBreak" and anchor is not None:
                    # Word 的上次渲染分页仅为定位线索，不能推算稳定物理页号。
                    self.register("page_break", anchor, offset=offset, basis="last_rendered")
                elif name in REVISIONS:
                    issues.add("含未判读的修订")
                elif name in {"r", "hyperlink", "smartTag"}:
                    yield from read(node)
                elif name not in IGNORED:
                    kind = name.rsplit("}", 1)[-1]
                    issues.add(f"未提取正文元素 {kind}" if kind in SKIPPED else "含未处理的行内元素")

        return "".join(read(paragraph))

    def paragraph(self, element, anchor):
        issues = set()
        text = self.text(element, issues, anchor)
        if not text.strip():
            self.limitations.extend({**anchor, "reason": issue} for issue in sorted(issues))
            self.register("empty_paragraph", anchor, limitations=sorted(issues))
            return None
        props = element.find(self.tag("pPr"))
        if props is not None:
            page_break = props.find(self.tag("pageBreakBefore"))
            if page_break is not None and page_break.get(self.tag("val")) not in {"0", "false", "off"}:
                self.register("page_break", anchor, offset=0, basis="paragraph")
        style = self.property_value(props, "pStyle") or ""
        section = SECTION.match(text) if not issues else None
        content_start = 0
        if section:
            self.section = section["label"]
            self.section_kind = SECTIONS[self.section]
            content_start = section.end()
            kind = self.section_kind if text[content_start:].strip() else "heading"
        elif not issues and (TITLE.fullmatch(text) or re.fullmatch(r"(?:Title|Heading\d+|标题\s*\d*)", style, re.I)
                             or self.property_value(props, "outlineLvl") in "0 1 2 3 4 5 6 7 8".split()):
            self.section, self.section_kind = text.strip(), "general"
            kind = "heading"
        elif METADATA.match(text):
            kind = "metadata"
        elif REQUEST.match(text):
            kind = "request"
        else:
            kind = self.section_kind
        block = self.block(text, [{**anchor, "start": 0, "end": len(text)}], kind, content_start, issues)
        numbering = props.find(self.tag("numPr")) if props is not None else None
        number_id = self.property_value(numbering, "numId")
        if number_id and number_id != "0":
            block["list"] = {"id": number_id, "level": self.property_value(numbering, "ilvl") or "0"}
        return block

    def property_value(self, props, name):
        value = props.find(self.tag(name)) if props is not None else None
        return value.get(self.tag("val")) if value is not None else None

    def table(self, element, anchor):
        self.register("table", anchor)
        headers = []
        row_tag = self.tag("tr")
        if any(child.tag not in {row_tag, self.tag("tblPr"), self.tag("tblGrid")} for child in element):
            self.limitations.append({**anchor, "reason": "表格含未处理的行或修订结构"})
        for row_number, row in enumerate(element.findall(row_tag), 1):
            row_anchor = {**anchor, "row": row_number}
            self.register("table_row", row_anchor)
            props = row.find(self.tag("trPr"))
            header = props.find(self.tag("tblHeader")) if props is not None else None
            is_header = header is not None and header.get(self.tag("val")) not in {"0", "false", "off"}
            issues = set()
            tags = {node.tag for node in row.iter()}
            if tags.intersection(map(self.tag, REVISIONS)):
                issues.add("含未判读的修订")
            if tags.intersection(map(self.tag, ("gridSpan", "vMerge", "hMerge", "gridBefore", "gridAfter"))):
                issues.add("表格合并或缺列，字段归属待核")

            segments, texts = [], []
            offset = 0
            for cell_number, cell in enumerate(row.findall(self.tag("tc")), 1):
                self.register("table_cell", {**row_anchor, "cell": cell_number})
                if any(child.tag not in {self.tag("p"), self.tag("tcPr")} for child in cell):
                    issues.add("含未处理的表格单元格内容")
                for paragraph_number, paragraph in enumerate(cell.findall(self.tag("p")), 1):
                    cell_anchor = {**row_anchor, "cell": cell_number, "paragraph": paragraph_number}
                    paragraph_issues = set()
                    text = self.text(paragraph, paragraph_issues, cell_anchor)
                    issues.update(paragraph_issues)
                    if not text.strip():
                        self.register("empty_paragraph", cell_anchor, limitations=sorted(paragraph_issues))
                        continue
                    if texts:
                        separator = "\n" if segments[-1]["cell"] == cell_number else "\t"
                        texts.append(separator)
                        offset += len(separator)
                    segments.append({**row_anchor, "cell": cell_number, "paragraph": paragraph_number,
                                     "start": offset, "end": offset + len(text)})
                    texts.append(text)
                    offset += len(text)
            if not texts:
                self.limitations.extend({**row_anchor, "reason": issue} for issue in sorted(issues))
                continue
            kind = "table_header" if is_header else self.section_kind
            block = self.block("".join(texts), segments, kind, 0, issues)
            if is_header and not issues:
                headers.append(row_anchor)
            elif headers and not issues:
                block["table_headers"] = list(headers)
            yield block

    def block(self, text, segments, kind, content_start, issues):
        self.limitations.extend({**segments[0], "reason": issue} for issue in sorted(issues))
        return {"kind": kind, "section": self.section, "text": text, "segments": segments,
                "content_start": content_start, "limitations": sorted(issues)}
