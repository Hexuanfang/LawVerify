import re
from html import unescape
from urllib.parse import parse_qs, urlsplit

from .files import RequestError


NUMBER = r"[一二三四五六七八九十百千零〇0-9０-９]{1,12}"
TITLE = re.compile(r"《([^《》\r\n]{1,80}(?:法典|法|条例|规定|解释|规则|办法|细则))》|"
                   r"(?:^|[\s，。；、：:（(]|根据|依据|依照|按照|适用|参照)((?:中华人民共和国)?(?:民法典|生态环境法典))")
ARTICLE = re.compile(rf"\s*第\s*({NUMBER}(?:\s*[、,，]\s*第?{NUMBER})*)\s*条(?:之({NUMBER}))?"
                     rf"(?:\s*第[（(]?{NUMBER}[）)]?(?:款|项|目))*")
LIST_SEPARATOR = re.compile(r"\s*(?:、|，|,|以及|及|和|与|或|至)")
CASE_REFERENCE = re.compile(r"[(（][0-9]{4}[)）][\u3400-\u9fff0-9]{2,22}[0-9]+号")
NUMBERS = str.maketrans("零〇一二三四五六七八九０１２３４５６７８９", "001234567890123456789")
WIDTH = str.maketrans("０１２３４５６７８９", "0123456789")
TERMS = ("民间借贷", "买卖合同", "劳动合同", "建设工程", "房屋租赁", "保证责任", "合同解除", "违约金", "违约责任", "诉讼时效",
         "管辖异议", "不当得利", "知识产权", "损害赔偿", "举证责任", "利息", "退款", "欠款", "买卖", "借款", "解除", "抵押", "继承", "劳动争议", "侵权")


def legal_title(name):
    name = name.strip().strip("《》").strip()
    return "中华人民共和国" + name if name in ("民法典", "生态环境法典") else name


def normalize_number(value):
    digits = value.translate(NUMBERS)
    if digits.isdecimal():
        return str(int(digits))
    total, digit, previous = 0, 0, 10000
    for index, char in enumerate(digits):
        if char.isdecimal():
            if digit:
                return value
            digit = int(char)
        else:
            unit = {"十": 10, "百": 100, "千": 1000}.get(char, 0)
            if index == 0 and unit == 10:
                digit = 1
            if not digit or not unit or unit >= previous:
                return value
            total += digit * unit
            digit, previous = 0, unit
    return str(total + digit)


def normalize_article(label):
    match = re.fullmatch(rf"第?({NUMBER})条?(?:之({NUMBER}))?", re.sub(r"\s+", "", label))
    if not match:
        return ""
    main, appendix = match.groups()
    return f"第{normalize_number(main)}条" + (f"之{normalize_number(appendix)}" if appendix else "")


def statute_citations(text):
    entries = {}
    for hit in TITLE.finditer(text):
        name = legal_title(hit[1] or hit[2])
        cursor = hit.end()
        while match := ARTICLE.match(text, cursor):
            for label in re.findall(NUMBER, match[1]):
                article = f"第{label.translate(WIDTH)}条" + (f"之{match[2].translate(WIDTH)}" if match[2] else "")
                key = f"《{name}》{normalize_article(article)}"
                entry = entries.setdefault(key, {"key": key, "regulation": name, "article": article, "references": []})
                reference = match[0].strip()
                if reference not in entry["references"]:
                    entry["references"].append(reference)
            separator = LIST_SEPARATOR.match(text, match.end())
            cursor = separator.end() if separator else match.end()
    return list(entries.values())


def source_query(text, kind):
    number = CASE_REFERENCE.search(text) if kind == "case" else None
    if number:
        return "yuandian_search_judicial_cases", {"case_number": number[0], "top_k": 3}
    terms = []
    for term in TERMS:
        if term in text and not any(term in prior for prior in terms):
            terms.append(term)
            if len(terms) == 4:
                break
    if not terms:
        return "", {}
    tool = "yuandian_semantic_search_cases" if kind == "case" else "yuandian_semantic_search_legal_articles"
    return tool, {"query": " ".join(terms), "limit": 3, "rewrite_enabled": False}


def backup_query(query, kind):
    _, fields = query
    if kind == "statute":
        text = f"《{fields['regulation_name']}》{fields['keyword']}" if "regulation_name" in fields else fields["query"]
        return "search_law_articles", {"query_text": text, "size": 3}
    return "search_cases", {"text": fields.get("case_number") or fields["query"], "size": 3}


def provider(tool):
    return "pkulaw" if tool in ("search_law_articles", "search_cases") else "yuandian"


def value(row, *keys):
    if isinstance(row, dict):
        for key in keys:
            found = row.get(key)
            if isinstance(found, str) and found.strip():
                return found.strip()
    return ""


def public_url(row):
    try:
        address = urlsplit(value(row, "url", "citation"))
        if (address.scheme == "https" and address.hostname and address.username is None and address.password is None
                and not value(row, "share_expires_at") and "private" not in value(row, "share_access").lower()
                and not any(word in key.lower() for key in parse_qs(address.query, keep_blank_values=True)
                            for word in ("token", "auth", "signature", "key", "session", "expire"))):
            return address.geturl()
    except ValueError:
        pass
    return ""


def clean_text(text):
    if not text.startswith("<"):
        return text
    text = re.sub(r"</[^>]+>|<br\s*/?\s*>", "\n", text, flags=re.I)
    return unescape(re.sub(r"<[a-z][^>]*>", "", text, flags=re.I)).strip()


def yuandian_source(row, kind):
    result = {"kind": kind, "url": public_url(row), "excerpt": value(row, "snippet", "summary", "excerpt", "abstract")}
    if kind == "statute":
        result.update(id=value(row, "article_id"), name=value(row, "regulation_name"),
                      location=value(row, "article_number", "number"), version=value(row, "regulation_id"),
                      date=value(row, "effective_date"), level=value(row, "validity_status"))
    else:
        result.update(id=value(row, "case_id", "scid", "id", "doc_id", "wenshu_id"), name=value(row, "case_title", "title", "name"),
                      location=value(row, "case_number", "caseNumber", "ah"), date=value(row, "decision_date", "judgment_date"),
                      court=value(row, "court", "court_name", "courtName"), level=value(row, "case_kind", "case_source", "level"),
                      version=value(row, "version", "revision"))
    result["name"] = result["name"] or result["location"]
    return {key: val for key, val in result.items() if val or key in ("name", "id")}


def normalize_case(value):
    return value.translate(str.maketrans("（）", "()")).replace(" ", "").replace("\u3000", "")


def matches_article(source, name, article):
    def canonical(title):
        title = re.sub(r"\s*[（(](?:19|20)[0-9]{2}年?\s*(?:修订|修正|修改|版)[）)]$", "", title.strip().strip("《》").strip())
        return legal_title(title).removeprefix("中华人民共和国")

    return (canonical(source["name"]) == canonical(name)
            and normalize_article(source.get("location", "")) == normalize_article(article))


def pkulaw_source(row, kind):
    gid = value(row, "gid")
    result = {"id": f"pkulaw:{gid}", "kind": kind, "url": public_url(row), "level": "北大法宝"}
    if kind == "statute":
        location = value(row, "article_label", "article_number")
        result.update(id=f"pkulaw:{gid}:{location}", name=value(row, "law_title"), location=location,
                      version=value(row, "doc_no"), date=value(row, "implementation_date", "issue_date"),
                      text=clean_text(value(row, "article_content")))
    else:
        excerpt = clean_text(value(row, "content", "identified", "referee_result", "ascertain"))
        result.update(name=value(row, "title"), location=value(row, "case_number"), court=value(row, "courthouse_name"),
                      date=value(row, "decision_date"), excerpt=excerpt[:1000] + ("…" if len(excerpt) > 1000 else ""))
    if not gid or not result["name"] or len(result["id"]) > 200 or not any(result.get(key) for key in ("text", "excerpt", "url")):
        return None
    return {key: val for key, val in result.items() if val}


def search_sources(body, query, kind):
    tool, args = query
    pkulaw = provider(tool) == "pkulaw"
    name, article, number = args.get("regulation_name"), args.get("keyword"), None
    if pkulaw:
        keys = ("result",) if kind == "statute" else ("authoritative_cases", "ordinary_cases")
        lists = [body[key] for key in keys if key in body]
        if not lists or any(not isinstance(rows, list) for rows in lists):
            raise RequestError("北大法宝返回的法源列表格式无法识别。")
        rows = [row for group in lists for row in group]
        articles = statute_citations(args.get("query_text", ""))
        if articles:
            name, article = articles[0]["regulation"], articles[0]["article"]
        number = CASE_REFERENCE.search(args.get("text", ""))
    else:
        rows = body.get("results") if kind == "statute" else next((body[key] for key in ("result", "results", "data") if body.get(key) is not None), None)
        if isinstance(rows, dict):
            rows = next((rows[key] for key in ("law_article_list", "lst", "document", "case_document_list", "cases", "items")
                         if rows.get(key) is not None), None)
        if not isinstance(rows, list):
            raise RequestError("供应商返回的法源列表格式无法识别。")
    found, usable = {}, False
    for row in rows:
        source = pkulaw_source(row, kind) if pkulaw else yuandian_source(row, kind)
        if not source or not source["id"] or not source["name"]:
            continue
        usable = True
        if (name and not matches_article(source, name, article)
                or number and normalize_case(source.get("location", "")) != normalize_case(number[0])):
            continue
        found.setdefault((source["id"], source.get("version", "")), source)
        if len(found) == 3:
            break
    if rows and not usable:
        raise RequestError("供应商未返回可关联的法源标识。")
    return list(found.values())


def source_detail(body, source):
    rows = body.get("data")
    for row in rows if isinstance(rows, list) else [rows]:
        detail = yuandian_source(row, source["kind"])
        if detail["id"] != source["id"] or source.get("version") and detail.get("version") != source["version"]:
            continue
        if source["kind"] == "case":
            if source.get("location") and normalize_case(detail.get("location", "")) != normalize_case(source["location"]):
                continue
            text = value(row, "full_text", "full_content", "document_content", "body")
            content = value(row, "content")
            if not text and any(marker in content for marker in ("裁判如下", "判决如下", "裁定如下", "本院认为")):
                text = content
        else:
            text = value(row, "content", "full_text", "full_content")
        text = clean_text(text)
        if not (text or detail.get("excerpt") or source.get("excerpt")):
            raise RequestError("该来源暂未提供可查看的原文。")
        return {**source, **detail, "text": text}
    raise RequestError("详情回执未返回所选来源及版本。")
