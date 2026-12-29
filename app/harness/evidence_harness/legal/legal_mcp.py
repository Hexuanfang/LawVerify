import json
import os
import re
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from copy import deepcopy
from datetime import date, datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
from threading import Lock
from time import monotonic
from unicodedata import normalize
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4

from evidence_harness.adapters.mcp import MCPConnection, QUOTA_EXHAUSTED
from evidence_harness.runtime.config import env_name, read_env_key
from evidence_harness.core.contracts import HarnessError, require
from evidence_harness.core.service_contracts import bounded_int, fields
from evidence_harness.legal.citations import approved_source
from evidence_harness.legal.source_queries import DocumentConnections, ProviderQuota, QuotaConnection, SourceQueries
from evidence_harness.legal.statute_cache import STATUTE_CACHE_TTL, StatuteSourceCache


URLS = {
    "yuandian": {"law": "https://open.chineselaw.com/mcp/law/stream",
                 "case": "https://open.chineselaw.com/mcp/case/stream"},
    "pkulaw": {"law": "https://apim-gateway.pkulaw.com/mcp-law-search-service",
               "case": "https://apim-gateway.pkulaw.com/mcp-case-search-service"},
}
YUANDIAN_UNIFIED = "https://open.chineselaw.com/mcp"
PKULAW_CASE_KEYWORD = "https://apim-gateway.pkulaw.com/mcp-case"
PKULAW_STATUTE_HISTORY = "https://apim-gateway.pkulaw.com/pkulaw-statute-history/mcp"
PKULAW_ARTICLE_DETAIL = "https://apim-gateway.pkulaw.com/mcp-fatiao"
# 北大法宝同任务重复资源的真实成本及准确度验收通过前默认关闭。
_ENABLE_STATUTE_RESOURCE_REUSE = True
PKULAW_HISTORY_CACHE_SECONDS = 60
PKULAW_HISTORY_CACHE_CAPACITY = 64
SEMANTIC_CASE_PROVIDER_MAX_SECONDS = 18
PROVIDER_NAMES = {"yuandian": "元典", "pkulaw": "北大法宝"}
FAILURES = {"MCP_ACCESS_DENIED": "ACCESS_DENIED", "MCP_TIMEOUT": "TIMEOUT", "MCP_RATE_LIMITED": "RATE_LIMITED",
            QUOTA_EXHAUSTED: "RATE_LIMITED", "AI_CONCURRENCY_LIMIT": "AI_CONCURRENCY_LIMIT",
            "MODEL_REQUEST_UNCONFIRMED": "MODEL_REQUEST_UNCONFIRMED",
            "MCP_GATEWAY_STATUS_UNKNOWN": "MCP_GATEWAY_STATUS_UNKNOWN",
            "CASE_BALANCE_INSUFFICIENT": "CASE_BALANCE_INSUFFICIENT",
            "CASE_ACCOUNT_MISMATCH": "CASE_ACCOUNT_MISMATCH"}
ART_NUM = "零〇一二三四五六七八九十百千万两0123456789"
SUBPART_ADDRESS = re.compile(rf"第([{ART_NUM}０１２３４５６７８９]+)(款|项)")
LAW_REVISION_SUFFIX = re.compile(r"\((?:19|20)\d{2}年?(?:修正|修订)\)$")
YUANDIAN_HISTORICAL_STATES = ("失效", "已被修改")


PKULAW_CASE_REVISION = re.compile(r"[0-9a-fA-F]{52}")
YUANDIAN_CASE_IDS = ("case_id", "scid", "id", "doc_id", "wenshu_id")
CASE_SOURCE_IDS = (*YUANDIAN_CASE_IDS, "gid")
CASE_DETAIL_OPERATIONS = {"case", "case_from_yuandian_hit", "case_from_pkulaw_candidate", "case_from_pkulaw_revision"}
_RESOURCE_SCOPE = ContextVar("mcp_resource_scope", default=None)


def _get(row, *keys):
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if type(value) is int:
            return str(value)
    return ""


def _norm(text):
    return "".join(normalize("NFKC", text).split())


def _title(text):
    return _norm(text).strip("《》")


def _law_title_matches(actual, requested):
    title, query = _title(actual), _title(requested)
    return title == query or LAW_REVISION_SUFFIX.sub("", title) == query


def _art(text):
    normalized = _norm(text)
    normalized = re.sub(r"^((?:第)?\d{1,8})\.0+(?=条|\(|$)", r"\1", normalized)
    hit = re.fullmatch(rf"(?:第)?([{ART_NUM}]+)(?:条)?(.*)", normalized)
    if not hit:
        return normalized
    digits, tail = hit.groups()
    tail = SUBPART_ADDRESS.sub(lambda part: f"第{_art(part[1])}{part[2]}", tail)
    if digits.isascii():
        return str(int(digits)) + tail if len(digits) <= 8 else normalized
    values = dict(zip("零〇一二三四五六七八九两", (0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 2)))
    units = {"十": 10, "百": 100, "千": 1000}
    total = 0
    pending = 0
    for character in digits:
        if character in values:
            pending = values[character]
        elif character in units:
            total += (pending or 1) * units[character]
            pending = 0
        else:
            return normalized
    return str(total + pending) + tail


def same_provision_address(actual, requested):
    return isinstance(actual, str) and _art(actual) == _art(requested)


def _pkulaw_article(text):
    number, separator, suffix = _art(text).partition("之")
    if separator:
        number = f"{number}.{_art(suffix)}"
    return number if re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,8})?", number) else ""


def _rows(body, keys):
    for key in keys:
        if key not in body:
            continue
        raw = body[key]
        if isinstance(raw, list) and all(isinstance(item, dict) for item in raw):
            return raw
        if isinstance(raw, dict):
            nested = _rows(raw, ("law_article_list", "case_document_list", "lst", "items", "list", "cases"))
            if nested is not None:
                return nested
    return None


def _search_rows(body, provider, kind):
    require(body.get("success") is not False, "MCP_TOOL_ERROR")
    if provider == "yuandian" and kind == "case" and isinstance(body.get("results"), dict):
        result = _rows(body["results"], ("document",))
        if result is not None:
            return result
    if provider == "pkulaw" and kind == "case":
        present = [key for key in ("authoritative_cases", "ordinary_cases") if key in body]
        if present:
            groups = [_rows(body, (key,)) for key in present]
            require(all(group is not None for group in groups), "MCP_INVALID_TOOL_CONTENT")
            return [item for group in groups for item in group]
    result = _rows(body, ("results", "result", "data", "items"))
    require(result is not None, "MCP_INVALID_TOOL_CONTENT")
    return result


def _date(text):
    if not text:
        return None
    try:
        local = re.fullmatch(r"(\d{4})(?:年|[./])(\d{1,2})(?:月|[./])(\d{1,2})日?", text)
        if local:
            return date(*map(int, local.groups())).isoformat()
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _link(row):
    if _get(row, "share_expires_at") or "private" in _get(row, "share_access").lower():
        return ""
    raw = _get(row, "public_url", "url", "link", "detail_url", "article_url", "case_url", "citation")
    citation = row.get("citation")
    if not raw and isinstance(citation, dict):
        raw = _get(citation, "url", "href", "link")
    try:
        parsed = urlsplit(raw)
        if parsed.scheme == "https" and parsed.hostname and not (parsed.username or parsed.password):
            # 供应商给出的短期签名地址只保留定位参数，避免把凭据带回报告。
            allowed = {"gid", "id", "article_id", "case_id", "doc_id", "version"}
            query = urlencode([(key, value) for key, value in parse_qsl(parsed.query) if key.lower() in allowed])
            return parsed._replace(query=query, fragment="").geturl()
    except ValueError:
        pass
    return ""


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden = True
        elif tag == "br" and not self.hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = False
        elif tag in {"p", "div", "li", "tr"} and not self.hidden:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _plain(value):
    if not re.search(r"</?[a-zA-Z][a-zA-Z0-9]*(?:\s|/?>)|&(?:#\d+|[a-zA-Z]+);", value):
        return value
    cleaner = _PlainText()
    cleaner.feed(value)
    cleaner.close()
    return "".join(cleaner.parts).strip()


def _paragraph_address(provision):
    match = SUBPART_ADDRESS.search(provision)
    if match is None or match[2] != "款" or match.end() != len(provision):
        return None
    number = _art(match[1])
    return (provision[:match.start()].rstrip(), int(number)) if number.isascii() and number.isdigit() and int(number) > 0 else None


def _paragraph_text(text, article, ordinal):
    # 只使用权威返回中实际存在的段落边界；无分段的连续条文不能靠标点猜测款次。
    paragraphs = [part.strip() for part in text.splitlines() if part.strip()]
    if paragraphs and same_provision_address(paragraphs[0], article):
        paragraphs.pop(0)
    if len(paragraphs) < 2 or ordinal > len(paragraphs):
        return None
    if not all(part.endswith(("。", "；", "！", "？")) for part in paragraphs):
        return None
    if any(re.match(r"^[（(][一二三四五六七八九十0-9]+[）)]", part) for part in paragraphs):
        return None
    return paragraphs[ordinal - 1]


def _document(row, base, provider, kind, source_id):
    article = kind == "law"
    version = _get(row, "regulation_id", "doc_no", "law_gid", "version", "revision") if article else (
        _get(row, "version", "revision") or _get(base, "version", "revision")
    )
    return {
        "provider": provider, "source_id": source_id, "version": version or source_id,
        "authority": PROVIDER_NAMES[provider], "url": _link(row) or _link(base),
        "authority_verified": True, "detail_kind": "FULL_TEXT",
    }


def _law_record(row, base, provider, source_id, provision):
    text = _plain(_get(row, "article_content", "content", "full_text", "full_content"))
    if not text:
        return None
    dates = {_date(value) for key in ("effective_date", "implementation_date", "implement_date")
             if (value := _get(row, key))}
    effective = next(iter(dates)) if len(dates) == 1 and not row.get("implement_date_unknown") else None
    expiry = _date(_get(row, "expiry_date", "invalidity_date", "effective_until", "end"))
    state = _get(row, "validity_status", "validity", "timeliness", "effectiveness")
    current = state in {"现行有效", "有效", "current", "active"}
    identity = _document(row, base, provider, "law", source_id)
    if not identity["url"]:
        return None
    version_verified = bool(_get(row, "regulation_id", "law_gid", "version", "revision")
                            or provider == "pkulaw" and _get(row, "gid"))
    return {**identity, "text": text, "locator": provision, "effective_from": effective,
            "effective_until": expiry, "current": current, "end_unknown": not (expiry or current),
            "_explicit_version": version_verified}


def _has_law_window(record):
    return bool(record["effective_from"]) and not record["end_unknown"]


def _select_law_records(records, version, event):
    if version:
        return [item for item in records if item["version"] == version]
    if event is None:
        return records
    day = event.isoformat()
    dated = [item for item in records if _has_law_window(item) and item["effective_from"] <= day
             and (not item["effective_until"] or day < item["effective_until"])]
    return dated or [item for item in records if not _has_law_window(item)]


def _pkulaw_history_window(chain, article, entry, previous):
    start = None if entry.get("implement_date_unknown") else _date(_get(entry, "implement_date"))
    article_start = None if article.get("implement_date_unknown") else _date(_get(article, "implement_date"))
    raw_end = _get(entry, "superseded_on")
    current = entry.get("is_current_anchor") is True
    last = chain.get("current_version")
    repeal = chain.get("repealed_by")
    if (not current and isinstance(last, dict) and last.get("gid") == entry["gid"]
            and isinstance(repeal, dict) and repeal.get("relation") == "repealed_by"):
        repeal_day = _get(repeal, "since")
        if raw_end and repeal_day and _date(raw_end) != _date(repeal_day):
            return None, None, True
        raw_end = raw_end or repeal_day

    end = _date(raw_end)
    if ((start and article_start and start != article_start)
            or (current and (not isinstance(last, dict) or last.get("gid") != entry["gid"]))
            or (previous and ((start and previous["effective_from"] not in (None, start))
                             or (end and previous["effective_until"] not in (None, end))))
            or (raw_end and (not end or current or (start and end <= start)))):
        return None, None, True

    full_chain = (chain.get("chain_coverage", "graph") == "graph"
                  and chain.get("missing_library_cards", 0) == 0
                  and chain.get("total_versions") == len(chain["versions"]))
    if not full_chain:
        return start, None, True
    return start, end, not (start and (end or current))


def _pkulaw_exact_history_article(row, target, family, provision, article_number):
    citation = row.get("citation")
    if (_get(row, "gid") != target["source_id"] or not _law_title_matches(_get(row, "law_title"), family)
            or _pkulaw_article(_get(row, "article_number", "article_label")) != article_number
            or not isinstance(citation, dict) or not _law_title_matches(_get(citation, "law_title"), family)):
        return None
    cited_number = _get(citation, "article_number", "article_label")
    supplied_date = _get(row, "implement_date")
    if ((cited_number and _pkulaw_article(cited_number) != article_number)
            or (supplied_date and _date(supplied_date) != target["effective_from"])):
        return None
    original = _law_record(row, row, "pkulaw", target["source_id"], provision)
    return {**original, **target} if original else None


def _pkulaw_history_records(conn, name, provision, article_number, version, event, ordinary, get_exact_article):
    family = LAW_REVISION_SUFFIX.sub("", _title(name))

    def complete_version_list(chain):
        versions = _rows(chain, ("versions",))
        if (chain.get("success") is False or _title(_get(chain, "law_title")) != family or not versions):
            return False
        ids = {_get(entry, "gid") for entry in versions}
        return (len(ids) == len(versions) and "" not in ids
                and all(_get(entry, "version_ref") and not _pkulaw_history_window(chain, {}, entry, None)[2]
                        for entry in versions))

    chain = conn.shared_tool("list_law_versions", {"law_title": name}, complete_version_list)
    require(_title(_get(chain, "law_title")) == family, "MCP_IDENTITY_MISMATCH")
    versions = _rows(chain, ("versions",))
    require(versions is not None, "MCP_INVALID_TOOL_CONTENT")
    entries = {}
    for entry in versions:
        gid = _get(entry, "gid")
        require(gid and gid not in entries, "MCP_VERSION_MISMATCH")
        entries[gid] = entry

    prior = {row["source_id"]: row for row in ordinary}
    version_refs = set()
    if version:
        for gid, entry in entries.items():
            ref = _get(entry, "version_ref")
            if ref and version in (gid, ref, prior.get(gid, {}).get("version")):
                version_refs.add(ref)
    args = {"law_title": name, "article_number": article_number}
    if len(version_refs) == 1:
        args["as_of"] = version_refs.pop()
    elif event:
        args["as_of"] = event.isoformat()
    history = conn.tool("get_law_article_history", args)
    require(_title(_get(history, "law_title")) == family
            and _pkulaw_article(_get(history, "article_number")) == article_number, "MCP_IDENTITY_MISMATCH")
    rows = _rows(history, ("timeline",))
    require(rows is not None, "MCP_INVALID_TOOL_CONTENT")
    alternate = history.get("cited_as_of_alternate")
    if isinstance(alternate, dict) and isinstance(alternate.get("as_of_version"), dict):
        rows = [*rows, alternate["as_of_version"]]

    records = {}
    for row in rows:
        gid = _get(row, "gid")
        entry = entries.get(gid)
        citation = row.get("citation")
        if (entry is None or row.get("text_unavailable") is True or row.get("covers_article_numbers")
                or not isinstance(citation, dict)
                or _pkulaw_article(_get(row, "article_number", "article_label")) != article_number
                or not _law_title_matches(_get(citation, "law_title"), family)):
            continue
        cited_number = _get(citation, "article_number", "article_label")
        if cited_number and _pkulaw_article(cited_number) != article_number:
            continue
        ref = _get(entry, "version_ref")
        if (not ref or ref != _get(row, "version_ref")
                or _title(name) not in (family, f"{family}({_norm(ref)})")):
            continue
        previous = prior.get(gid)
        canonical = previous["version"] if previous else gid
        if version and version not in (canonical, gid, ref):
            continue
        record = _law_record(row, row, "pkulaw", gid, provision)
        if record is None:
            continue
        start, end, unknown = _pkulaw_history_window(chain, row, entry, previous)
        normalized = {**record, "version": version or canonical, "effective_from": start, "effective_until": end,
                      "current": entry.get("is_current_anchor") is True, "end_unknown": unknown}
        require(gid not in records or records[gid] == normalized, "MCP_VERSION_MISMATCH")
        records[gid] = normalized
    result = list(records.values())
    if _select_law_records(result, version, event) or (rows and history.get("as_of_status") != "no_row_in_histiao"):
        return result

    # 沿革有同版日期却缺条文时，只接受精准接口回传的同一 gid。
    windows = []
    for gid, entry in entries.items():
        previous = prior.get(gid)
        canonical = previous["version"] if previous else gid
        ref = _get(entry, "version_ref")
        if (not ref or (version and version not in (canonical, gid, ref))
                or _title(name) not in (family, f"{family}({_norm(ref)})")):
            continue
        start, end, unknown = _pkulaw_history_window(chain, {}, entry, previous)
        if not unknown:
            windows.append({"source_id": gid, "version": version or canonical, "effective_from": start,
                            "effective_until": end, "current": entry.get("is_current_anchor") is True,
                            "end_unknown": False})
    selected = _select_law_records(windows, version, event)
    if len(selected) != 1:
        return result
    target = selected[0]
    row = get_exact_article(target)
    original = _pkulaw_exact_history_article(row, target, family, provision, article_number)
    return [original] if original else result


def _yuandian_historical_window(conn, row, record):
    regulation_id = _get(row, "regulation_id")
    if not regulation_id or not record["end_unknown"] or _get(row, "validity_status") not in YUANDIAN_HISTORICAL_STATES:
        return record
    name = _get(row, "regulation_name", "law_title")
    article = _get(row, "article_number", "number")
    lookup_title = LAW_REVISION_SUFFIX.sub("", _title(name))
    effective = record["effective_from"]
    search_filter = {"validity_status": list(YUANDIAN_HISTORICAL_STATES)}
    if effective:
        search_filter["effective_date_to"] = effective
    try:
        body = conn.tool("yuandian_semantic_search_legal_articles", {
            "query": f"《{lookup_title}》{article} {record['text'][:36]}", "limit": 15,
            "rewrite_enabled": False, "law_article_filter": search_filter,
        })
        rows = _search_rows(body, "yuandian", "law")
    except HarnessError:
        return record

    windows = set()
    for candidate in rows[:15]:
        indexed_name = _get(candidate, "regulation_name")
        if (_get(candidate, "article_id") != record["source_id"] or _get(candidate, "regulation_id") != regulation_id
                or not (_law_title_matches(indexed_name, name) or _law_title_matches(name, indexed_name))
                or _art(_get(candidate, "article_number")) != _art(article)):
            continue
        start = _date(_get(candidate, "effective_date"))
        end = _date(_get(candidate, "end"))
        if start and end and start < end:
            windows.add((start, end))
    if len(windows) != 1:
        return record
    start, end = windows.pop()
    if effective and start != effective:
        return record
    return {**record, "effective_from": start, "effective_until": end, "end_unknown": False}


def _case_parts(row, *, from_detail=False):
    if _get(row, "truncation_note"):
        return {}
    reasoning = _plain(_get(row, "reasoning_text", "court_reasoning", "identified"))
    outcome = _plain(_get(row, "disposition_text", "judgment_text", "judgment_result"))
    full = _plain(_get(row, "full_text", "full_content", "document_content", "body"))
    if not full and from_detail:
        content = _plain(_get(row, "content"))
        if "本院认为" in content and re.search(r"(?:判决|裁定|决定)如下\s*[：:]", content):
            full = content
    if full:
        court = re.search(r"本院认为", full)
        order = re.search(r"(?:判决|裁定|决定)如下\s*[：:]", full)
        if court and not reasoning:
            reasoning = full[court.start():order.start() if order and order.start() > court.start() else court.start()]
        if order and not outcome:
            outcome = re.split(r"如不服本|\n\s*审判长|\n\s*审判员", full[order.end():], maxsplit=1)[0].strip()
    return {part: {"locator": label, "text": text}
            for part, label, text in (("reasoning", "裁判理由", reasoning), ("disposition", "裁判主文", outcome))
            if text}


def _complete_case(row, source_id, number, court, version, *, from_detail=False):
    if row is None or not source_id or not _link(row):
        return False
    actual_court = _get(row, "court", "court_name", "courtName", "courthouse_name")
    actual_version = _get(row, "version", "revision") or source_id
    return (_norm(_get(row, "case_number", "caseNumber", "ah")) == _norm(number)
            and bool(actual_court) and (not court or _norm(actual_court) == _norm(court))
            and (not version or actual_version == version)
            and _case_parts(row, from_detail=from_detail).keys() >= {"reasoning", "disposition"})


class LegalMCP:
    def __init__(self, options=None, connect=MCPConnection, get_key=read_env_key):
        url_fields = tuple(f"{provider}_{kind}_url" for provider, branches in URLS.items() for kind in branches)
        opts = fields({} if options is None else options, "INVALID_LEGAL_MCP_CONFIG", (),
                      ("primary", "timeout_seconds", "yuandian_key_env", "pkulaw_key_env", *url_fields))
        primary = opts.get("primary", "yuandian")
        require(primary in ("yuandian", "pkulaw"), "INVALID_LEGAL_MCP_CONFIG")
        self.order = (primary, next(name for name in URLS if name != primary))
        self.keys = {name: env_name(opts.get(name + "_key_env", name.upper() + "_MCP_TOKEN")) for name in URLS}
        self.urls = {}
        for provider, branches in URLS.items():
            for kind, default in branches.items():
                allowed = (default, YUANDIAN_UNIFIED) if provider == "yuandian" else (default,)
                configured = opts.get(f"{provider}_{kind}_url", default)
                require(isinstance(configured, str) and configured.rstrip("/") in allowed,
                        "INVALID_LEGAL_MCP_ENDPOINT")
                self.urls[provider, kind] = configured.rstrip("/")
        self.timeout = bounded_int(opts.get("timeout_seconds", 18), "INVALID_LEGAL_MCP_CONFIG", 1, 60)
        self.case_timeout = self.timeout
        if os.environ.get("LAWVERIFY_DESKTOP_GATEWAY") == "1":
            # 单供应商桌面网关需容纳协议协商、检索和结算。保留显式自定义时限及外层截止时间。
            if self.timeout == SEMANTIC_CASE_PROVIDER_MAX_SECONDS:
                self.case_timeout = 50
            if os.environ.get("LAWVERIFY_MCP_PROVIDERS") != "all":
                self.order = ("pkulaw",)
            from desktop_backend.gateway import gateway_origin
            from desktop_backend.files import RequestError
            from evidence_harness.adapters.http import gateway_admission
            from evidence_harness.adapters.mcp import exchange
            self.keys = {provider:"LAWVERIFY_CLOUD_TOKEN" for provider in URLS}

            def gateway_connect(endpoint, token, deadline):
                provider = "pkulaw" if endpoint.startswith("https://apim-gateway.pkulaw.com/") else "yuandian"
                require(provider in self.order, "NOT_CONFIGURED")
                branches = {
                    URLS["pkulaw"]["law"]: "statute", PKULAW_STATUTE_HISTORY: "statute-history",
                    PKULAW_ARTICLE_DETAIL: "article-detail", PKULAW_CASE_KEYWORD: "case-keyword",
                    URLS["yuandian"]["law"]: "statute", URLS["yuandian"]["case"]: "case",
                }
                branch = branches.get(endpoint)

                def transport(_url, headers, payload, limit, method="POST"):
                    if method == "DELETE":
                        return None, None
                    headers = {**headers, "X-Ai-Request-Id":str(uuid4())}
                    if branch:
                        payload = {**payload, "params":{**payload.get("params", {}),
                            "_meta":{**payload.get("params", {}).get("_meta", {}), "lawverify/source":branch}}}
                    def send(_remaining):
                        if payload.get("method") != "tools/call":
                            return exchange(url, headers, payload, limit)
                        from evidence_harness.runtime.plugins import metered
                        with metered("case_reference", headers["X-Ai-Request-Id"]) as review_id:
                            if review_id:
                                headers["X-Ai-Review-Run-Id"] = review_id
                            return exchange(url, headers, payload, limit)

                    try:
                        url = gateway_origin()+"/api/ai/mcp/"+provider
                    except RequestError:
                        raise HarnessError("MCP_NOT_CONFIGURED") from None
                    try:
                        return gateway_admission(send, limit)
                    except ValueError as error:
                        failure = HarnessError(getattr(error, "reason", "MODEL_REQUEST_UNCONFIRMED"))
                        failure.before_send = getattr(error, "before_send", False)
                        raise failure from error
                    except HarnessError as error:
                        if (payload.get("method") == "tools/call" and error.code in {"MCP_TIMEOUT", "MCP_UNAVAILABLE"}
                                and not getattr(error, "before_send", False) and not getattr(error, "charge_state", None)):
                            raise HarnessError("MCP_GATEWAY_STATUS_UNKNOWN") from None
                        raise

                return MCPConnection(endpoint, token, deadline, transport=transport)

            connect = gateway_connect
        self.connect = connect
        self.get_key = get_key
        self.source_queries = SourceQueries()
        self.resources = SourceQueries()
        self.provider_quota = ProviderQuota()
        self._history_cache = OrderedDict()
        self._history_lock = Lock()
        self._document_cache = None
        self._document_connections = None
        self._statute_locks = {}
        self._case_locks = {}
        self._case_details = OrderedDict()
        self._statute_locks_guard = Lock()

    @property
    def has_document_sessions(self):
        return self._document_connections is not None

    @contextmanager
    def document_sources(self, path=None, *, legacy_path=None, refresh=False):
        self._document_cache = StatuteSourceCache(path, legacy_path=legacy_path, refresh=refresh)
        self._document_connections = DocumentConnections()
        self.provider_quota = ProviderQuota(stop_for_run=True)
        self.source_queries = SourceQueries(ttl=STATUTE_CACHE_TTL)
        self.resources = SourceQueries(ttl=STATUTE_CACHE_TTL)
        try:
            yield
        finally:
            self._document_connections.close()
            self._document_connections = None
            self._document_cache = None
            self._statute_locks.clear()
            self._case_locks.clear()
            self._case_details.clear()
            self.provider_quota = ProviderQuota()
            self.source_queries = SourceQueries()
            self.resources = SourceQueries()

    def _statute_key(self, args, credentials):
        name, provision, version, event = args
        identity = [1, _title(name), _art(provision), version, event.isoformat() if event else None,
                    self.order, sorted((provider, kind, url) for (provider, kind), url in self.urls.items()),
                    [item.hex() if item is not None else None for item in credentials]]
        return sha256(json.dumps(identity, ensure_ascii=True).encode("ascii")).hexdigest()

    @staticmethod
    def _validated_statute(value, provision, version):
        if not isinstance(value, (tuple, list)) or len(value) != 2:
            return False
        attempts, records = value
        if not isinstance(attempts, list) or not isinstance(records, list) or len(records) != 1:
            return False
        row = records[0]
        if (not isinstance(row, dict) or not same_provision_address(row.get("locator"), provision)
                or not isinstance(row.get("text"), str) or not row["text"]
                or not isinstance(row.get("source_id"), str) or not row["source_id"]
                or not isinstance(row.get("provider"), str) or row.get("provider") not in PROVIDER_NAMES
                or (version is not None and row.get("version") != version)
                or not any(isinstance(attempt, dict) and attempt.get("status") == "LOCATED"
                           and attempt.get("provider") == row.get("provider") for attempt in attempts)):
            return False
        try:
            return approved_source(row) is not None
        except HarnessError:
            return False

    @staticmethod
    def _window_contains(row, event, fetched_at):
        try:
            if row.get("end_unknown") is not False or not row.get("effective_from"):
                return None
            snapshot_day = datetime.fromtimestamp(fetched_at, timezone.utc).date()
            if event > snapshot_day:
                return None
            start = date.fromisoformat(row["effective_from"])
            end = date.fromisoformat(row["effective_until"]) if row.get("effective_until") else None
            if end is not None and start >= end:
                return None
            if event < start or end is not None and event >= end:
                return False
            return True if end is not None or row.get("current") is True else None
        except (OSError, OverflowError, ValueError, TypeError):
            return None

    def _range_verified(self, value, event):
        attempts, records = value
        row = records[0]
        if (attempts != [{"provider": self.order[0], "status": "LOCATED"}]
                or row.get("_explicit_version") is not True):
            return False
        fetched_at = self._document_cache.clock()
        if event is None:
            if row.get("current") is not True:
                return False
            event = datetime.fromtimestamp(fetched_at, timezone.utc).date()
        elif not row.get("effective_until"):
            # 按事实日取源的“有效”可能只是该日状态，不能据此推断此后仍是同一版本。
            return False
        return self._window_contains(row, event, fetched_at) is True

    def _matching_window(self, family, provision, version, event):
        if event is None:
            return None
        matches, uncertain = [], []
        for fetched_at, value, range_verified in self._document_cache.candidates(family):
            if not self._validated_statute(value, provision, version):
                return None
            attempts, records = value
            row = records[0]
            coverage = self._window_contains(row, event, fetched_at)
            if coverage is False:
                continue
            normalized = attempts, [row | {"locator": provision}]
            if coverage is True and range_verified and row.get("_explicit_version") is True:
                matches.append(normalized)
            else:
                uncertain.append(normalized)
        # 不同权威记录、重叠版本或无法排除的未定区间需要重新查询。
        if matches and all(value == matches[0] for value in (*matches, *uncertain)):
            return matches[0]
        return None

    def _lookup_document_statute(self, scope, args, credentials, timeout):
        name, provision, version, event = args
        paragraph = _paragraph_address(provision)
        article = paragraph[0] if paragraph is not None else provision
        article_key = self._statute_key((name, article, version, event), credentials)
        key = self._statute_key(args, credentials)
        article_family = self._statute_key((name, article, version, None), credentials)
        family = self._statute_key((name, provision, version, None), credentials)
        with self._statute_locks_guard:
            lock = self._statute_locks.setdefault(article_family, Lock())
        deadline = monotonic() + timeout
        require(lock.acquire(timeout=max(0, timeout)), "RUN_DEADLINE")
        try:
            base = None
            if paragraph is not None:
                base = self._document_cache.read(article_key, family=article_family)
                if self._validated_statute(base, article, version):
                    attempts, records = base
                    text = _paragraph_text(records[0]["text"], article, paragraph[1])
                    if text is not None:
                        value = attempts, [records[0] | {"locator": provision, "text": text}]
                        self._document_cache.remember(key, value, persist=False)
                        return value
                else:
                    base = None
            cached = self._document_cache.read(key, family=family)
            if self._validated_statute(cached, provision, version):
                attempts, records = cached
                if (not self._validated_statute(base, article, version)
                        or all(records[0].get(field) == base[1][0].get(field)
                               for field in ("provider", "source_id", "version"))):
                    return attempts, [records[0] | {"locator": provision}]

            if paragraph is not None and not self._validated_statute(base, article, version):
                base = self._matching_window(article_family, article, version, event)
                if base is not None:
                    attempts, records = base
                    text = _paragraph_text(records[0]["text"], article, paragraph[1])
                    if text is not None:
                        value = attempts, [records[0] | {"locator": provision, "text": text}]
                        self._document_cache.remember(key, value, persist=False)
                        return value
            window = self._matching_window(family, provision, version, event)
            if window is not None and (base is None or all(window[1][0].get(field) == base[1][0].get(field)
                                                            for field in ("provider", "source_id", "version"))):
                self._document_cache.remember(key, window, persist=False)
                return window

            require(deadline > monotonic(), "RUN_DEADLINE")
            previous = _RESOURCE_SCOPE.set(scope)
            try:
                attempts, records = self.statute(*args, timeout=deadline - monotonic())
            finally:
                _RESOURCE_SCOPE.reset(previous)
            whole = records[0].get("_whole_article") if len(records) == 1 else None
            records = [{key: value for key, value in row.items() if key != "_whole_article"} for row in records]
            value = attempts, records
            if self._validated_statute(value, provision, version):
                reusable_whole = paragraph is not None and self._validated_statute((attempts, [whole]), article, version)
                self._document_cache.remember(key, value, family=family if not reusable_whole else None,
                                              range_verified=self._range_verified(value, event), persist=not reusable_whole)
                if reusable_whole:
                    whole_value = attempts, [whole]
                    self._document_cache.remember(article_key, whole_value, family=article_family,
                                                  range_verified=self._range_verified(whole_value, event))
            return value
        finally:
            lock.release()

    @staticmethod
    def _complete_public_case(value):
        attempts, records = value
        if len(records) != 1:
            return False
        row = records[0]
        if (not row.get("case_number") or not row.get("court") or not row.get("source_id")
                or not any(attempt.get("provider") == row.get("provider") and attempt.get("status") == "LOCATED"
                           for attempt in attempts)):
            return False
        for part in ("reasoning", "disposition"):
            content = row.get(part)
            if not isinstance(content, dict) or not content.get("locator") or not content.get("text"):
                return False
        try:
            return approved_source(row) is not None
        except HarnessError:
            return False

    def _compatible_case(self, operation, args, previous):
        old_operation, old_args, value = previous
        number, court, version, part = args[:4]
        attempts, records = value
        row = records[0]
        if (_norm(row["case_number"]) != _norm(number) or court and _norm(row["court"]) != _norm(court)
                or version and row["version"] != version):
            return None
        if not court or not version:
            # 未指定法院或版本的请求只能复用相同检索条件的完整回包。
            if operation != old_operation or args[:3] != old_args[:3] or args[4:] != old_args[4:]:
                return None
        expected = "pkulaw" if operation == "case_from_pkulaw_revision" else self.order[0]
        if not attempts or attempts[0]["provider"] != expected:
            return None
        if operation == "case_from_yuandian_hit" and (operation != old_operation or args[4:] != old_args[4:]):
            if row["provider"] != "yuandian" or row["source_id"] != args[4]:
                return None
        if operation == "case_from_pkulaw_revision" and operation != old_operation and row["provider"] != "pkulaw":
            return None
        selected = part or "reasoning"
        if selected not in {"reasoning", "disposition"} or selected not in row:
            return None
        return attempts, [row | {"case_number": number, "court": court or row["court"],
                                 "locator": row[selected]["locator"]}]

    def _lookup_document_case(self, scope, operation, args, credentials, timeout, fetch):
        if operation == "case_from_yuandian_hit":
            require(re.fullmatch(r"[0-9a-fA-F]{32}", args[4]) is not None, "MCP_IDENTITY_MISMATCH")
        if operation == "case_from_pkulaw_revision":
            require(PKULAW_CASE_REVISION.fullmatch(args[2]) is not None, "MCP_VERSION_MISMATCH")
        key = (scope, _norm(args[0]), credentials)
        with self._statute_locks_guard:
            lock = self._case_locks.setdefault(key, Lock())
        deadline = monotonic() + timeout
        require(lock.acquire(timeout=max(0, timeout)), "RUN_DEADLINE")
        try:
            with self._statute_locks_guard:
                previous = list(self._case_details.get(key, ()))
            matches = [value for entry in previous if (value := self._compatible_case(operation, args, entry)) is not None]
            if matches and all(value == matches[0] for value in matches):
                return deepcopy(matches[0])
            require(deadline > monotonic(), "RUN_DEADLINE")
            result = fetch(deadline - monotonic())
            if self._complete_public_case(result):
                with self._statute_locks_guard:
                    entries = self._case_details.setdefault(key, [])
                    entries[:] = [entry for entry in entries if entry[:2] != (operation, args)]
                    entries.append((operation, args, deepcopy(result)))
                    self._case_details.move_to_end(key)
                    if len(self._case_details) > 128:
                        self._case_details.popitem(last=False)
            return result
        finally:
            lock.release()

    def credential_signature(self):
        credentials = []
        for provider in self.order:
            try:
                token = self.get_key(self.keys[provider])
            except HarnessError:
                credentials.append(None)
            else:
                credentials.append(sha256(token.encode("utf-8")).digest())
        return tuple(credentials)

    def lookup(self, scope, operation, args, *, timeout):
        credentials = self.credential_signature()
        if operation == "statute" and self._document_cache is not None:
            return self._lookup_document_statute(scope, args, credentials, timeout)

        def cacheable(result):
            attempts, records = result
            exact_case = (self._document_connections is not None and operation.startswith("case")
                          and len(records) == 1 and records[0].get("authority_verified") is True
                          and records[0].get("version") and records[0].get("source_id"))
            return (bool(records) and any(row["status"] == "LOCATED" for row in attempts)
                    and (exact_case or all(row["status"] in {"LOCATED", "NOT_FOUND"} for row in attempts))
                    and (operation != "statute" or (len(records) == 1 and _has_law_window(records[0]))))

        key = (scope, operation, args, credentials)

        def fetch(remaining):
            def execute():
                previous = _RESOURCE_SCOPE.set(scope)
                try:
                    return getattr(self, operation)(*args, timeout=remaining)
                finally:
                    _RESOURCE_SCOPE.reset(previous)

            return self.source_queries.fetch(key, execute, remaining=remaining, share_pending=remaining >= self.timeout,
                                             cacheable=cacheable)

        if self._document_connections is not None and operation in CASE_DETAIL_OPERATIONS:
            return self._lookup_document_case(scope, operation, args, credentials, timeout, fetch)
        return fetch(timeout)

    def _cached_history(self, key, deadline):
        with self._history_lock:
            entry = self._history_cache.get(key)
            if entry is None:
                return None
            expiry, record = entry
            now = monotonic()
            if now >= expiry:
                del self._history_cache[key]
                return None
            if now >= deadline:
                return None
            self._history_cache.move_to_end(key)
            return record.copy()

    def _remember_history(self, key, record, deadline):
        with self._history_lock:
            now = monotonic()
            if now >= deadline:
                return
            self._history_cache[key] = (now + PKULAW_HISTORY_CACHE_SECONDS, record.copy())
            self._history_cache.move_to_end(key)
            if len(self._history_cache) > PKULAW_HISTORY_CACHE_CAPACITY:
                self._history_cache.popitem(last=False)

    def _attempt(self, provider, url, deadline, run, supplement=None):
        try:
            token = self.get_key(self.keys[provider])
        except HarnessError:
            return "NOT_CONFIGURED", []

        credential = sha256(token.encode("utf-8")).digest()
        quota_key = (provider, credential)
        scope = _RESOURCE_SCOPE.get()

        @contextmanager
        def open_connection(endpoint=url):
            def share(name, args, tool, cacheable):
                def run():
                    require(monotonic() < deadline, "MCP_TIMEOUT")
                    return tool()

                remaining = deadline - monotonic()
                require(remaining > 0, "MCP_TIMEOUT")
                key = (scope, quota_key, endpoint, name, tuple(sorted(args.items())))
                try:
                    return self.resources.fetch(key, run, remaining=remaining, share_pending=True,
                                                cacheable=cacheable, validated_only=True)
                except HarnessError as error:
                    if error.code == "RUN_DEADLINE":
                        raise HarnessError("MCP_TIMEOUT") from None
                    raise

            self.provider_quota.check(quota_key)
            try:
                def connect_available(address, key, limit):
                    # 并发请求等待会话期间，其他调用可能已经耗尽本凭据额度。
                    self.provider_quota.check(quota_key)
                    return self.connect(address, key, limit)

                manager = (self._document_connections.open((scope, quota_key, endpoint), connect_available,
                                                            endpoint, token, deadline)
                           if self._document_connections is not None else self.connect(endpoint, token, deadline))
                with manager as connection:
                    yield QuotaConnection(connection, self.provider_quota, quota_key, share if scope is not None else None)
            except HarnessError as error:
                self.provider_quota.record(quota_key, error)
                raise

        try:
            if supplement:
                return supplement(open_connection, credential, deadline)
            with open_connection() as connection:
                return run(provider, connection)
        except HarnessError as error:
            return FAILURES.get(error.code, "SOURCE_UNAVAILABLE"), []

    def _iterate(self, kind, run, *, exact_case=False, pkulaw_supplement=None, prefer_law_window=False,
                 timeout=None, order=None):
        limit = self.case_timeout if kind == "case" else self.timeout
        budget = limit if timeout is None else min(limit, timeout)
        deadline = monotonic() + budget
        attempts, output = [], []
        providers = [provider for provider in (order or self.order) if provider in self.order]
        for provider in providers:
            # 留一部分总预算给回退供应商。
            time_limit = min(deadline, monotonic() + budget / 2) if len(providers) > 1 and not attempts else deadline
            url = PKULAW_CASE_KEYWORD if exact_case and provider == "pkulaw" else self.urls[provider, kind]
            supplement = pkulaw_supplement if provider == "pkulaw" else None
            status, values = self._attempt(provider, url, time_limit, run, supplement)
            attempts.append({"provider": provider, "status": status})
            if values and status == "LOCATED":
                if not prefer_law_window or any(_has_law_window(item) for item in values):
                    return attempts, values
                if not output:
                    output = values
        return attempts, output

    def _parallel_case_attempts(self, process, timeout, *, exact=False):
        budget = self.case_timeout if timeout is None else min(self.case_timeout, timeout)
        started = monotonic()
        ceiling = budget if exact or len(self.order) == 1 else min(budget, SEMANTIC_CASE_PROVIDER_MAX_SECONDS)
        deadlines = (started + ceiling,) if len(self.order) == 1 else (started + min(budget / 2, ceiling), started + ceiling)
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="harness-case-provider") as providers:
            pending = []
            for provider, deadline in zip(self.order, deadlines, strict=True):
                url = PKULAW_CASE_KEYWORD if exact and provider == "pkulaw" else self.urls[provider, "case"]
                pending.append((provider, providers.submit(copy_context().run, self._attempt,
                                                           provider, url, deadline, process)))
            for provider, task in pending:
                status, records = task.result()
                yield {"provider": provider, "status": status}, records

    def statute(self, name, provision, version=None, event=None, *, timeout=None):
        paragraph = _paragraph_address(provision)
        query_provision = paragraph[0] if paragraph is not None else provision
        def read_records(provider, conn):
            refetch_by_id = False
            if provider == "pkulaw":
                arguments = {"query_text": f"《{name}》{query_provision}", "size": 3}
                def verified_search(body):
                    try:
                        rows = _search_rows(body, "pkulaw", "law")
                        exact = [row for row in rows[:12] if _law_title_matches(_get(row, "law_title"), name)
                                 and same_provision_address(_get(row, "article_number", "article_label", "number"), query_provision)]
                        ids = {_get(row, "gid") for row in exact}
                        return (bool(exact) and "" not in ids and len(ids) == len(exact)
                                and all(_law_record(row, row, "pkulaw", _get(row, "gid"), query_provision) is not None
                                        for row in exact))
                    except (HarnessError, TypeError, ValueError, KeyError, RecursionError):
                        return False
                if _ENABLE_STATUTE_RESOURCE_REUSE:
                    response = conn.shared_tool("search_law_articles", arguments, verified_search)
                else:
                    response = conn.tool("search_law_articles", arguments)
            else:
                args = {"regulation_name": name, "article_number": query_provision}
                if event:
                    args["reference_date"] = event.isoformat()
                detail = conn.tool("yuandian_get_legal_article_detail", args)
                item = detail.get("data")
                response = {**detail, "data": [item]} if isinstance(item, dict) else detail
            rows = _search_rows(response, provider, "law")
            if provider == "yuandian" and version and not any(
                _get(row, "regulation_id", "doc_no", "law_gid", "version", "revision") == version for row in rows
            ):
                response = conn.tool("yuandian_search_legal_articles",
                                     {"regulation_name": name, "keyword": query_provision, "top_k": 3})
                rows = _search_rows(response, provider, "law")
                refetch_by_id = True
            result, exact = [], False
            for row in rows[:12]:
                address = _get(row, "article_number", "article_label", "number")
                if (not _law_title_matches(_get(row, "regulation_name", "law_title"), name)
                        or not any(same_provision_address(address, target) for target in (provision, query_provision))):
                    continue
                source_id = _get(row, "article_id", "gid")
                if not source_id:
                    continue
                exact = True
                original = row
                if refetch_by_id:
                    detail = conn.tool("yuandian_get_legal_article_detail", {"article_id": source_id})
                    original = _detail_row(detail, source_id, ("article_id",))
                    if original is None:
                        continue
                    require(_law_title_matches(_get(original, "regulation_name", "law_title"), name)
                            and same_provision_address(_get(original, "article_number", "number"), address),
                            "MCP_IDENTITY_MISMATCH")
                    candidate_version = _get(row, "version", "regulation_id", "doc_no")
                    require(not candidate_version or candidate_version == _get(original, "version", "regulation_id", "doc_no"),
                            "MCP_VERSION_MISMATCH")
                normalized = _law_record(original, row, provider, source_id, provision)
                whole_text = None
                if normalized and paragraph is not None and not same_provision_address(address, provision):
                    whole_text = normalized["text"]
                    text = _paragraph_text(normalized["text"], paragraph[0], paragraph[1])
                    normalized = normalized | {"text": text} if text is not None else None
                if normalized and all(item["version"] != normalized["version"] for item in result):
                    if provider == "yuandian":
                        normalized = _yuandian_historical_window(conn, original, normalized)
                        raw_revision = _get(original, "regulation_id", "doc_no", "law_gid", "version", "revision")
                        if (not refetch_by_id and raw_revision and normalized["current"]
                                and _has_law_window(normalized)):
                            normalized["_reusable_pinned_revision"] = raw_revision
                    if whole_text is not None and self._document_cache is not None:
                        normalized["_whole_article"] = normalized | {"locator": query_provision, "text": whole_text}
                    result.append(normalized)
                if len(result) == 3:
                    break
            return exact, result

        def process(provider, conn):
            exact, records = read_records(provider, conn)
            selected = _select_law_records(records, version, event)
            return ("LOCATED" if selected else "AUTHORITATIVE_DETAIL_REQUIRED" if exact else "NOT_FOUND", selected)

        def pkulaw_with_history(connect, credential, deadline):
            exact, ordinary, search_failure = False, [], None
            try:
                with connect() as conn:
                    exact, ordinary = read_records("pkulaw", conn)
            except HarnessError as error:
                if error.code == QUOTA_EXHAUSTED:
                    raise
                search_failure = error
            selected = _select_law_records(ordinary, version, event)
            article_number = _pkulaw_article(query_provision)
            historical_request = bool(event or version) or (bool(ordinary) and not any(r["current"] for r in ordinary))
            if article_number and len(name) <= 200 and historical_request and not any(
                _has_law_window(row) for row in selected
            ):
                cache_key = None
                if search_failure is None:
                    # 先用本次真实回包确认常规候选一致，再复用已验证的历史记录。
                    candidates = sha256(json.dumps(ordinary, sort_keys=True).encode("ascii")).digest()
                    cache_key = (credential, name, provision, version, event, candidates)
                    cached = self._cached_history(cache_key, deadline)
                    if cached is not None:
                        return "LOCATED", [cached]
                def get_exact_article(target):
                    with connect(PKULAW_ARTICLE_DETAIL) as detail:
                        arguments = {"law_title": name, "article_number": article_number}
                        if not _ENABLE_STATUTE_RESOURCE_REUSE:
                            return detail.tool("get_law_article", arguments)
                        family = LAW_REVISION_SUFFIX.sub("", _title(name))
                        def verified_detail(row):
                            try:
                                return _pkulaw_exact_history_article(row, target, family, query_provision, article_number) is not None
                            except (HarnessError, TypeError, ValueError, KeyError, RecursionError):
                                return False
                        return detail.shared_tool("get_law_article", arguments, verified_detail)

                try:
                    with connect(PKULAW_STATUTE_HISTORY) as conn:
                        records = _pkulaw_history_records(conn, name, query_provision, article_number, version, event,
                                                          ordinary, get_exact_article)
                except HarnessError:
                    if not selected:
                        raise
                    records = []
                else:
                    if paragraph is not None:
                        narrowed = []
                        for record in records:
                            text = _paragraph_text(record["text"], query_provision, paragraph[1])
                            if text is not None:
                                item = record | {"locator": provision, "text": text}
                                if self._document_cache is not None:
                                    item["_whole_article"] = record
                                narrowed.append(item)
                        records = narrowed
                    historical = _select_law_records(records, version, event)
                    if historical and (not selected or any(_has_law_window(row) for row in historical)):
                        if cache_key is not None and len(historical) == 1 and _has_law_window(historical[0]):
                            self._remember_history(cache_key, historical[0], deadline)
                        return "LOCATED", historical[:20]
                    if records and not selected:
                        return "VERSION_NOT_AVAILABLE", []

                # 语义检索缺日期时，精准取条只能补齐同一法规版本的同一条完整原文。
                if (not records and event and not version and paragraph is None and len(ordinary) == len(selected) == 1
                        and not selected[0]["effective_from"] and not selected[0]["effective_until"]):
                    target = selected[0]
                    try:
                        with connect(PKULAW_ARTICLE_DETAIL) as detail:
                            row = detail.tool("get_law_article", {"law_title": name, "article_number": article_number})
                        if (_get(row, "gid") == target["source_id"]
                                and _law_title_matches(_get(row, "law_title"), name)
                                and same_provision_address(_get(row, "article_number", "article_label"), query_provision)):
                            record = _law_record(row, row, "pkulaw", target["source_id"], provision)
                            if (record and record["text"] == target["text"] and record["current"]
                                    and not record["effective_until"] and _has_law_window(record)
                                    and _select_law_records([record], None, event)
                                    and (not _get(row, "doc_no", "version", "revision")
                                         or record["version"] == target["version"])):
                                return "LOCATED", [{**target, "effective_from": record["effective_from"],
                                                    "current": True, "end_unknown": False}]
                    except HarnessError as error:
                        if error.code == QUOTA_EXHAUSTED:
                            raise
            if search_failure:
                raise search_failure
            return ("LOCATED" if selected else "AUTHORITATIVE_DETAIL_REQUIRED" if exact else "NOT_FOUND", selected)

        return self._iterate("law", process, pkulaw_supplement=pkulaw_with_history,
                             prefer_law_window=event is not None, timeout=timeout)

    def case(self, number, court=None, version=None, part="disposition", *, timeout=None):
        return self._case(number, court, version, part, timeout=timeout)

    def case_from_yuandian_hit(self, number, court, version, part, hit_id, *, timeout=None):
        require(re.fullmatch(r"[0-9a-fA-F]{32}", hit_id) is not None, "MCP_IDENTITY_MISMATCH")
        return self._case(number, court, version, part, timeout=timeout, yuandian_hit=hit_id)

    def case_from_pkulaw_candidate(self, number, court, version, part, *, timeout=None):
        return self._case(number, court, version, part, timeout=timeout, preload_pkulaw=True)

    def case_from_pkulaw_revision(self, number, court, version, part, *, timeout=None):
        require(PKULAW_CASE_REVISION.fullmatch(version) is not None, "MCP_VERSION_MISMATCH")
        return self._case(number, court, version, part, timeout=timeout, order=("pkulaw", "yuandian"))

    def _case(self, number, court, version, part, *, timeout, yuandian_hit=None, preload_pkulaw=False, order=None):
        identity = (number, court, version)

        def verify(provider, row, detail, source_id):
            require(_norm(_get(detail, "case_number", "caseNumber", "ah")) == _norm(number),
                    "MCP_IDENTITY_MISMATCH")
            row_court = _get(row, "court", "court_name", "courtName", "courthouse_name")
            detail_court = _get(detail, "court", "court_name", "courtName", "courthouse_name")
            require(not (row_court and detail_court) or _norm(row_court) == _norm(detail_court),
                    "MCP_IDENTITY_MISMATCH")
            actual_court = detail_court or row_court
            if not actual_court or (court and _norm(actual_court) != _norm(court)):
                return "IDENTITY_MISMATCH", []
            supplied_version, exact_version = _get(row, "version", "revision"), _get(detail, "version", "revision")
            require(not supplied_version or supplied_version == exact_version, "MCP_VERSION_MISMATCH")
            record = _document(detail, row, provider, "case", source_id)
            if version and record["version"] != version:
                return "VERSION_NOT_AVAILABLE", []
            parts = _case_parts(detail, from_detail=detail is not row)
            selected_part = part or next(iter(parts), None)
            if not record["url"] or selected_part not in parts:
                return "AUTHORITATIVE_DETAIL_REQUIRED", []
            status = _get(detail, "case_kind", "case_source", "level") or "案例类型待确认"
            decided_on = _date(_get(detail, "judgment_date", "decision_date", "judgement_date"))
            effective = _get(detail, "effective_status", "judgment_status", "effectiveness")
            return "LOCATED", [{**record, **parts, "case_number": number, "court": court or actual_court,
                                "case_status": status, "locator": parts[selected_part]["locator"],
                                **({"effective_status": effective} if effective else {}),
                                **({"decision_year": int(decided_on[:4])} if decided_on else {})}]

        def process(provider, conn):
            if provider == "yuandian" and yuandian_hit:
                detail = _fetch_case(conn, provider, yuandian_hit, {}, part, identity)
                if detail is not None:
                    return verify(provider, {}, detail, yuandian_hit)
            if provider == "yuandian":
                response = conn.tool("yuandian_search_judicial_cases", {"case_number": number, "top_k": 3})
            else:
                def complete_exact_case(body):
                    try:
                        exact = [row for row in _search_rows(body, provider, "case")
                                 if _norm(_get(row, "case_number", "caseNumber", "ah")) == _norm(number)]
                    except HarnessError:
                        return False
                    return len(exact) == 1 and _complete_case(exact[0], _get(exact[0], *CASE_SOURCE_IDS), *identity)

                response = conn.shared_tool("search_cases_by_keyword", {"case_number": _norm(number), "page_size": 3},
                                            complete_exact_case)
            rows = _search_rows(response, provider, "case")
            missing = "NOT_FOUND"
            for row in rows[:12]:
                if _norm(_get(row, "case_number", "caseNumber", "ah")) != _norm(number):
                    continue
                source_id = _get(row, *CASE_SOURCE_IDS)
                if not source_id:
                    continue
                row_court = _get(row, "court", "court_name", "courtName", "courthouse_name")
                if court and row_court and _norm(row_court) != _norm(court):
                    continue
                detail = _fetch_case(conn, provider, source_id, row, part, identity)
                if detail is None:
                    missing = "AUTHORITATIVE_DETAIL_REQUIRED"
                    continue
                missing, records = verify(provider, row, detail, source_id)
                if records:
                    return missing, records
            return missing, []
        if preload_pkulaw and self.order[0] == "yuandian" and self._document_connections is None:
            attempts, output = [], []
            for attempt, records in self._parallel_case_attempts(process, timeout, exact=True):
                if not output:
                    attempts.append(attempt)
                    if attempt["status"] == "LOCATED":
                        output = records
            return attempts, output
        return self._iterate("case", process, exact_case=True, timeout=timeout, order=order)

    def search_statutes(self, query, *, timeout=None):
        """Semantic leads only. Never populate the verified citation cache from search hits."""
        def process(provider, conn):
            response = (conn.tool("yuandian_semantic_search_legal_articles",
                                  {"query": query, "limit": 3, "rewrite_enabled": False})
                        if provider == "yuandian" else conn.tool("search_law_articles", {"query_text": query, "size": 3}))
            leads, seen = [], set()
            for row in _search_rows(response, provider, "law")[:12]:
                name = _get(row, "law_title", "regulation_name")
                article = _get(row, "article_number", "article_label", "number")
                source_id = _get(row, "article_id", "gid")
                text = _plain(_get(row, "article_content", "content", "full_text", "full_content"))
                if not (name and article and text and (source_id or _link(row))) or (name, article) in seen:
                    continue
                seen.add((name, article))
                leads.append({"name": name[:240], "article": article[:80], "source_id": source_id[:160],
                              "provider": provider, "url": _link(row), "text": text[:1600],
                              "effective": _get(row, "effective_date", "implementation_date", "implement_date")[:40],
                              "validity": _get(row, "validity_status", "timeliness", "effectiveness")[:40],
                              "version": _get(row, "regulation_id", "doc_no", "law_gid", "version", "revision")[:120],
                              "status": "CANDIDATE_ONLY"})
                if len(leads) == 3:
                    break
            return ("LOCATED" if leads else "NOT_FOUND", leads)
        return self._iterate("law", process, timeout=timeout)

    def search_cases(self, query, *, timeout=None, include_excerpt=False):
        def process(provider, conn):
            result = (conn.tool("yuandian_semantic_search_cases", {"query": query, "limit": 3, "rewrite_enabled": False})
                      if provider == "yuandian" else conn.tool("search_cases", {"text": query, "size": 3}))
            leads, seen = [], set()
            for row in _search_rows(result, provider, "case"):
                number = _get(row, "case_number", "caseNumber", "ah")
                identity = _norm(number)
                if not identity or identity in seen:
                    continue
                seen.add(identity)
                leads.append({"provider": provider, "case_number": number,
                              "court": _get(row, "court", "court_name", "courthouse_name"),
                              "url": _link(row) or None, "status": "CANDIDATE_ONLY"})
                if include_excerpt:
                    excerpt = _get(row, "reasoning_text", "court_reasoning", "referee_result", "judgment_result",
                                   "identified", "snippet", "summary", "excerpt", "abstract", "content")
                    leads[-1]["excerpt"] = _plain(excerpt)[:800]
                    leads[-1]["source_id"] = _get(row, "gid", "case_id", "scid", "doc_id", "id")[:160]
                if len(leads) == 3:
                    break
            return ("LOCATED" if leads else "NOT_FOUND", leads)
        attempts, leads = [], []
        for attempt, records in self._parallel_case_attempts(process, timeout):
            attempts.append(attempt)
            leads.extend(records)
        return attempts, leads


def _detail_row(body, source_id, keys):
    require(body.get("success") is not False, "MCP_TOOL_ERROR")
    data = body.get("data", body.get("result", body))
    rows = data if isinstance(data, list) else [data]
    return next((item for item in rows if isinstance(item, dict) and _get(item, *keys) == source_id), None)


def _fetch_case_detail(conn, tool, args, source_id, keys, identity):
    def cacheable(body):
        try:
            detail = _detail_row(body, source_id, keys)
        except HarnessError:
            return False
        return _complete_case(detail, source_id, *identity, from_detail=True)

    data = conn.shared_tool(tool, args, cacheable)
    return _detail_row(data, source_id, keys)


def _fetch_case(conn, provider, source_id, row, part, identity):
    if provider == "yuandian":
        return _fetch_case_detail(conn, "yuandian_get_case_detail", {"case_id": source_id}, source_id,
                                  YUANDIAN_CASE_IDS, identity)
    # 精确案号接口的明确裁判段落可用于引文核验，搜索摘要不作正文。
    sections = _case_parts(row)
    if part in sections or (part is None and sections):
        return row
    tools = conn.tools()
    for name in ("get_case_detail", "get_judicial_case_detail", "get_case_fulltext"):
        schema = tools.get(name, {}).get("inputSchema", {})
        if not isinstance(schema, dict):
            continue
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            continue
        needed = schema.get("required", [])
        arg = next((key for key in ("gid", "case_id", "id") if key in properties), None)
        if arg and isinstance(needed, list) and all(key == arg for key in needed):
            return _fetch_case_detail(conn, name, {arg: source_id}, source_id, ("gid", "case_id", "id"), identity)
    return None


def unresolved(attempts):
    statuses = {item["status"] for item in attempts}
    for candidate in ("MODEL_REQUEST_UNCONFIRMED", "MCP_GATEWAY_STATUS_UNKNOWN",
                      "CASE_BALANCE_INSUFFICIENT", "CASE_ACCOUNT_MISMATCH", "AI_CONCURRENCY_LIMIT",
                      "ACCESS_DENIED", "TIMEOUT", "RATE_LIMITED", "SOURCE_UNAVAILABLE",
                      "IDENTITY_MISMATCH", "VERSION_NOT_AVAILABLE", "AUTHORITATIVE_DETAIL_REQUIRED",
                      "AUTHORITY_NO_RECORD", "NOT_FOUND", "NOT_CONFIGURED"):
        if candidate in statuses:
            return candidate
    return "SOURCE_UNAVAILABLE"
