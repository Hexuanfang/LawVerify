"""在生成证据清单前识别案卷文书及其历史版本。"""

import re
import unicodedata
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256

from document_review.docx import read_document_data

from .files import is_digest


PLEADING = re.compile(
    r"(?:民事|刑事|行政|仲裁|二审|一审|原告|被告|上诉人|被上诉人|申请人|被申请人|第三人)*"
    r"(仲裁反请求申请书|仲裁答辩书|仲裁申请书|庭审举证质证意见表|举证质证意见表|"
    r"证据清单|证据目录|质证意见|举证意见|代理词|代理意见|答辩意见|"
    r"再审申请书|起诉状|答辩状|反诉状|上诉状)"
    r"(?:原告方|被告方|申请人方|被申请人方|原告|被告)?"
)
DIRECTORY_KINDS = {"证据清单", "证据目录"}
MIXED_NAME = re.compile(r"(?:及|附|和|与|、).{0,12}(?:附件|证据|相关材料|其他材料)|合集|汇编")
JUDGMENT = re.compile(r"判决书|裁定书|调解书|裁决书")
SOURCE_TITLE = re.compile(r"^(?:银行回单|电子回单|转账回单|付款回单|转账凭证|交易明细|"
                          r"账户明细|证券交易记录|证券成交记录|银行流水|签收记录|签收单|"
                          r"发票|送货单|验收单|微信聊天记录|通话记录)")
DIRECTORY_ENTRY = re.compile(r"证据[一二三四五六七八九十0-9]+[：:]?")
DIRECTORY_CONTINUATION = re.compile(r"证明目的|证据[一二三四五六七八九十0-9]+[：:]?")
CHAT_TIME = re.compile(r"(?:\d{1,2}[:：]\d{2})(?:[:：]\d{2})?")


def compact(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def title(lines):
    headings = [part for line in lines[:12] for part in line.splitlines()][:12]
    for line in headings:
        normalized = compact(line)
        match = PLEADING.fullmatch(normalized)
        if len(normalized) <= 30 and match:
            return match[1]
    return ""


def statement_page_kinds(page_text, count):
    """文书及其续页留给专项对照；证据目录后的独立原件继续纳入。"""
    excluded, active = {}, ""
    last = count if type(count) is int and count > 0 else max(page_text, default=0)
    for page in range(1, last + 1):
        lines = [part for text in page_text.get(page, []) for part in text.splitlines()]
        kind = title(lines)
        head = "".join(lines)[:600]
        independent = any(SOURCE_TITLE.match(compact(line)) for line in lines[:5] if len(compact(line)) <= 40)
        if not kind and not JUDGMENT.search("".join(lines[:3])) and DIRECTORY_ENTRY.search(head) and "证明目的" in head:
            kind = "证据目录"
        if kind:
            active = kind
        elif active in DIRECTORY_KINDS:
            chat = len(lines) > 1 and bool(CHAT_TIME.search(re.sub(r"\s+", "", head))) and sum(len(line) <= 80 for line in lines[:8]) >= 2
            if (independent or chat) and not DIRECTORY_CONTINUATION.search(head):
                active = ""
        elif active and independent:
            active = ""
        if active:
            excluded[page] = active
    return excluded


def shingles(text):
    return frozenset(text[index:index + 5] for index in range(len(text) - 4))


@lru_cache(maxsize=256)
def document_body(workspace, digest):
    try:
        blocks = read_document_data(workspace.blob(digest), "document.docx")["blocks"]
    except (OSError, ValueError):
        return "", ""
    lines = [row["text"] for row in blocks]
    return compact("\n".join(lines)), title(lines)


@lru_cache(maxsize=8)
def history_cache(workspace, case_id):
    return {"revision": 0, "files": {}}


def history_files(workspace, case_id, revision):
    folder = workspace.root / "cases" / case_id
    cache = history_cache(workspace, case_id)
    if revision < cache["revision"]:
        cache.update(revision=0, files={})
    files = cache["files"]
    for version in workspace.versions(folder):
        if not cache["revision"] < version <= revision:
            continue
        snapshot = workspace.read_version(folder, version)["snapshot"]
        for document in snapshot["documents"]:
            for field in ("workingFile", "file"):
                file = document.get(field) or {}
                digest = file.get("hash")
                if is_digest(digest):
                    files[digest] = file.get("name") or document.get("title") or "待核文书"
    cache["revision"] = revision
    return files


def known_documents(workspace, case_id, revision):
    files = history_files(workspace, case_id, revision)
    bodies = {}
    for digest, name in files.items():
        body, kind = document_body(workspace, digest)
        if body and body not in bodies:
            bodies[body] = (name, kind, shingles(body))
    # 已确认的疑似版本只对核对过的历史文书范围有效。
    match_key = sha256("\n".join(sorted(sha256(body.encode()).hexdigest() for body in bodies)).encode()).hexdigest()
    return files, bodies, match_key


def same_body(text, known):
    # 极短的共同标题或固定格式不足以证明文书身份。
    if len(text) >= 30 and text in known:
        return known[text][0]
    return None


def similar_body(text, kind, known):
    if len(text) < 100:
        return None
    grams = shingles(text)
    if len(grams) < 40:
        return None
    best = None
    for body, (name, reference_kind, reference_grams) in known.items():
        if min(len(text), len(body)) < 0.68 * max(len(text), len(body)):
            continue
        if kind and reference_kind and kind != reference_kind:
            continue
        shared = len(grams & reference_grams)
        if not shared:
            continue
        similarity = min(shared / len(grams), shared / len(reference_grams))
        threshold = 0.72 if kind and reference_kind else 0.85
        if similarity >= threshold and (best is None or similarity > best[0]):
            best = (similarity, name)
    return best[1] if best else None


def matched_pages(pages, known):
    """连续页须整体覆盖一份文书，避免单个重合事实或附件页被认成文书。"""
    page_grams = {page: shingles(text) for page, text in pages.items()}
    exact, suspected = set(), set()
    matched = None
    for body, (name, kind, grams) in known.items():
        if len(body) < 30:
            continue
        groups = []
        for page, parts in sorted(page_grams.items()):
            if parts and len(parts & grams) / len(parts) >= 0.65:
                if not groups or groups[-1][-1] + 1 != page:
                    groups.append([])
                groups[-1].append(page)
        for group in groups:
            for left in range(len(group)):
                text = ""
                for right in range(left, len(group)):
                    text += pages[group[right]]
                    if len(text) > len(body) / 0.68:
                        break
                    if text == body:
                        exact.update(group[left:right + 1])
                        matched = name
                        break
                    if len(text) >= 0.68 * len(body) and similar_body(text, kind, {body: (name, kind, grams)}):
                        suspected.update(group[left:right + 1])
                        matched = name
    return exact, suspected - exact, matched


def decision(workspace, material, files, known, match_key):
    file = material.get("file") or {}
    digest, name = file.get("hash"), material.get("name") or file.get("name") or "未命名材料"
    mode = material.get("evidenceScope", "auto")
    confirmed_similarity = mode == "include" and material.get("evidenceScopeMatch") == match_key
    manual_pages = set(material.get("evidenceExcludedPages") or [])
    result = {"materialId": material["id"], "name": name, "mode": mode,
              "excluded": False, "pages": [], "locked": False, "lockedPages": [], "reason": "", "matchKey": match_key}
    if digest in files:
        return {**result, "excluded": True, "locked": True, "reason": "与已登记文书原件或历史稿件相同", "matchedDocument": files[digest]}

    regions = material.get("regions") or []
    lines = [row.get("text", "") for row in regions] or (material.get("parsedText") or "").splitlines()
    body, kind = compact("\n".join(lines)), title(lines)
    native_body, native_kind = "", ""
    if file.get("name", "").lower().endswith(".docx") and is_digest(digest):
        native_body, native_kind = document_body(workspace, digest)
        if material.get("previousRegions") is None and material.get("status") != "error":
            body, kind = native_body or body, native_kind or kind

    page_text = defaultdict(list)
    for row in regions:
        page = (row.get("locator") or {}).get("page")
        if type(page) is int and page > 0:
            page_text[page].append(row.get("text", ""))
    pages = {page: compact("\n".join(values)) for page, values in page_text.items()}
    all_pages_read = not pages or len(pages) == (material.get("coverage") or {}).get("pageCount", len(pages))
    exact = same_body(native_body, known) or (same_body(body, known) if all_pages_read else None)
    if exact:
        return {**result, "excluded": True, "locked": True, "reason": "正文与已登记文书或历史稿件一致", "matchedDocument": exact}

    locked_pages, suspected_pages, matched = matched_pages(pages, known) if pages else (set(), set(), None)
    count = (material.get("coverage") or {}).get("pageCount")
    statement = set(statement_page_kinds(page_text, count)) if page_text else set()
    locked_pages |= statement
    name_kind = PLEADING.search(compact(name))
    named_statement = bool(name_kind and not (JUDGMENT.search(name) and not kind))
    # 已明确识别为当事人陈述的材料不能由历史人工纳入配置恢复。
    if ((not page_text and (kind or native_kind or named_statement))
            or (named_statement and not MIXED_NAME.search(name) and not statement)
            or (named_statement and MIXED_NAME.search(name) and not statement and not locked_pages)
            or (statement and count and set(range(1, count + 1)) <= statement)):
        return {**result, "excluded": True, "locked": True, "lockedPages": sorted(statement),
                "reason": "当事人陈述或证据目录，仅供专项文书对照"}

    if mode == "exclude":
        return {**result, "excluded": True, "lockedPages": sorted(locked_pages), "reason": "人工排除整份材料"}

    suspected = similar_body(native_body, native_kind, known) or (similar_body(body, kind, known) if all_pages_read else None)
    judgment = bool(JUDGMENT.search(name) or any(JUDGMENT.search(line) for line in lines[:4] if len(line) <= 30))
    if suspected and not confirmed_similarity and not judgment and not (locked_pages or suspected_pages):
        return {**result, "excluded": True, "reason": "疑似已登记文书的历史版本", "matchedDocument": suspected}
    effective_pages = manual_pages | locked_pages | (set() if confirmed_similarity else suspected_pages)
    if effective_pages:
        result.update(pages=sorted(effective_pages), lockedPages=sorted(locked_pages),
                      reason="已排除当事人陈述、与文书相符或人工指定的页", matchedDocument=matched)
        if count and set(range(1, count + 1)) <= effective_pages:
            result["excluded"] = True
            result["locked"] = set(range(1, count + 1)) <= locked_pages
        return result

    if mode == "include":
        result["reason"] = "已人工确认为证据材料"
    return result
