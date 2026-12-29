"""从案卷原件建立专项文书对照来源，不经过证据索引。"""

from collections import defaultdict
from hashlib import sha256
import json

from document_review.docx import read_document_data
from .material_scope import PLEADING, statement_page_kinds, title
from .files import is_digest, is_id, RequestError


MAX_EXCERPT = 4000
MAX_SOURCES = 500


def canonical_kind(kind, name):
    if kind in {"起诉状", "答辩状", "反诉状"}:
        if kind == "答辩状" and "二审" in name:
            return "二审答辩状"
        if "刑事" not in name and "行政" not in name:
            return "民事" + kind
    return "证据清单" if kind == "证据目录" else kind


def institution_rule(name, lines):
    header = "\n".join(lines[:5])
    # 仅处理已排除普通证据检索、且标题明确为机构规则的材料。
    return "机构仲裁规则" if "仲裁规则" in name or any("仲裁规则" in line and len(line) <= 80 for line in header.splitlines()) else ""


def excerpts(lines):
    text = "\n".join(line.strip() for line in lines if line.strip())
    while text:
        end = min(len(text), MAX_EXCERPT)
        if end < len(text):
            split = text.rfind("\n", end // 2, end)
            if split > 0:
                end = split + 1
        value = text[:end].strip()
        if value:
            yield value
        text = text[end:]


def document_lines(workspace, file):
    digest = file.get("hash")
    if not is_digest(digest) or not file.get("name", "").lower().endswith(".docx"):
        return []
    try:
        return [row["text"] for row in read_document_data(workspace.blob(digest), "document.docx")["blocks"]]
    except (OSError, ValueError):
        return []


def source_rows(workspace, snapshot, manifest, restrictions, current_document, current_hash):
    by_id = {row["document_id"]: row for row in manifest["documents"]}
    restricted = {row["materialId"]: row for row in restrictions}
    result = []

    def add(source_id, version, path, kind, name, page, lines, file_hash):
        for number, value in enumerate(excerpts(lines), 1):
            location = {"position": f"专项文书第{page}页 · 片段{number}" if page else f"专项文书片段{number}",
                        "pages": [page] if page else []}
            locator = {"location": location}
            identity = [source_id, version, file_hash, locator, value]
            key = "procedure-" + sha256(json.dumps(identity, ensure_ascii=True, sort_keys=True).encode("ascii")).hexdigest()
            result.append({"evidence_id": key, "document_id": source_id, "document_version": version,
                           "path": path, "kind": canonical_kind(kind, name + "\n" + "\n".join(lines[:5])),
                           "locator": locator, "text": value})
            if len(result) > MAX_SOURCES:
                raise RequestError("专项文书来源超过 500 个片段，请缩小核验案卷范围。")

    for material in snapshot["materials"]:
        source_id = material["id"]
        restriction = restricted.get(source_id)
        if not restriction or not (restriction["excluded"] or restriction["lockedPages"]):
            continue
        file = material.get("file") or {}
        file_hash = file.get("hash")
        if not is_id(source_id) or not is_digest(file_hash) or file_hash == current_hash:
            continue
        name = material.get("name") or file.get("name", "")
        path = by_id.get(source_id, {}).get("path", f"procedure/{source_id}")
        version = str(material.get("parseRevision") or 1)
        regions = material.get("regions") or []
        pages = defaultdict(list)
        for region in regions:
            page = (region.get("locator") or {}).get("page")
            if type(page) is int and page > 0:
                pages[page].append(region.get("text", ""))
        if pages:
            kinds = statement_page_kinds(pages, (material.get("coverage") or {}).get("pageCount"))
            if restriction["excluded"] and institution_rule(name, pages[min(pages)]):
                for page, lines in sorted(pages.items()):
                    add(source_id, version, path, "机构仲裁规则", name, page, lines, file_hash)
                continue
            for page, kind in kinds.items():
                if page in pages and (restriction["excluded"] or page in restriction["lockedPages"]):
                    add(source_id, version, path, kind, name, page, pages[page], file_hash)
            continue
        lines = [row.get("text", "") for row in regions] or (material.get("parsedText") or "").splitlines()
        native = document_lines(workspace, file)
        lines = lines or native
        match = PLEADING.search(name)
        kind = institution_rule(name, lines) or title(native) or title(lines) or (match[1] if match else "")
        if kind:
            add(source_id, version, path, kind, name, None, lines, file_hash)

    for document in snapshot["documents"]:
        source_id = document["id"]
        file = document.get("workingFile") or document.get("file") or {}
        if source_id == current_document or not is_id(source_id) or not is_digest(file.get("hash")) or file["hash"] == current_hash:
            continue
        lines = document_lines(workspace, file)
        kind = title(lines)
        if kind:
            add(source_id, file["hash"], f"procedure/{source_id}", kind, file.get("name", ""), None, lines, file["hash"])
    return result
