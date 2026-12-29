"""案卷准备的上下文、自动候选和律师批准项。"""

import re
from datetime import date
from hashlib import sha256
from unicodedata import normalize

from .statement_patterns import AMOUNT, DATES, EVENT_PATTERNS, IDENTIFIER, LAW
from .context_candidates import case_details, fact_candidates, material_metadata, specialty_options, specialty_candidates, suggested_template
from .specialty_context import SpecialtyCompiler, known_case_numbers


DOCUMENT_TYPES = ("民事起诉状", "答辩状", "代理词", "上诉状", "二审答辩状", "反诉状", "证据清单", "质证意见",
                  "仲裁申请书", "仲裁答辩书", "仲裁反请求申请书", "其他文书")
MATERIAL_TYPES = ("民事判决书", "民事裁定书", "送达回证", "借款合同", "买卖合同", "补充协议", "合同", "银行回单", "银行流水", "放款及还款流水", "货款分配流水", "合同对账单", "送货单", "交付记录", "签收单", "验收单", "发票", "仲裁协议", "仲裁通知", "仲裁受理通知书", "仲裁答辩通知书", "仲裁反请求通知书", "仲裁补充协议", "仲裁异议提交记录", "仲裁庭审记录", "补正裁定书", "民事送达回证", "法条", "案例", "当事人登记表", "未分类")
JUDGMENTS = {"民事判决书", "民事裁定书"}
CASE_NUMBER = re.compile(r"[(（][0-9]{4}[)）][\u3400-\u9fff0-9]{2,22}[0-9]+号")
REVIEW_CATEGORIES = ("facts", "amounts", "legal")
SCOPE_KINDS = {"full": None, "facts": {"fact", "legal", "exhibit", "general"}, "requests": {"request"},
               "facts_evidence": {"request", "fact", "exhibit", "general"},
               "facts_amounts": {"request", "fact", "exhibit", "general"}}
EVENT_KINDS = ("PAYMENT", "DELIVERY", "CONTRACT", "LOAN_DRAW", "PRINCIPAL_REPAYMENT", "REFUND", "REVERSAL", "SERVICE", "DECISION", "CLAIM", "OTHER")
EVENT_FACT_FIELDS = ("amount", "date", "identifier", "currency")
FACT_FIELDS = (*EVENT_FACT_FIELDS, "subject", "counterparty", "matter", "case_number", "rate")
RATE = re.compile(r"(?:年利率|月利率|利率)[：:\s]*(?:为\s*)?\d+(?:\.\d+)?[%％]")
CALCULATION_FIELD = re.compile(r"(?:送达日期|签收日期|送达方式|受送达人|上诉期限|合同本金|实际放款日|年利率|月利率|计息截止日|余额截止日|核算截止日|账期起日|覆盖起日|覆盖截止日|币种|已到期货款|还款金额)\s*[:：]\s*[^\n，；。]{1,100}")
DATE_PARTS = re.compile(r"\d+")
MATERIAL_SIGNALS = {
    "当事人登记表": ("当事人登记表",),
    "民事判决书": ("民事判决书", "判决书"), "民事裁定书": ("民事裁定书", "裁定书"),
    "送达回证": ("送达回证", "送达凭证"), "借款合同": ("借款合同", "借条"),
    "买卖合同": ("买卖合同", "采购合同"), "补充协议": ("补充协议",), "合同": ("合同", "协议书"),
    "银行回单": ("银行回单", "电子回单", "转账回单", "付款回单"), "银行流水": ("银行流水", "交易明细", "账户明细"),
    "放款及还款流水": ("放款及还款流水", "借款本金流水"), "货款分配流水": ("货款分配流水",),
    "合同对账单": ("对账单", "结算单"), "送货单": ("送货单", "发货单"), "交付记录": ("交付记录",),
    "签收单": ("签收单",), "验收单": ("验收单", "验收报告"), "发票": ("发票",),
    "仲裁协议": ("仲裁协议",), "仲裁通知": ("仲裁通知", "受理通知", "答辩通知"),
    "仲裁受理通知书": ("仲裁受理通知书",), "仲裁答辩通知书": ("仲裁答辩通知书",),
    "仲裁反请求通知书": ("仲裁反请求通知书",), "仲裁补充协议": ("仲裁补充协议",),
    "仲裁异议提交记录": ("仲裁异议提交记录",), "仲裁庭审记录": ("仲裁庭审记录",), "补正裁定书": ("补正裁定书",),
    "民事送达回证": ("民事送达回证",),
}
FIRST_INSTANCE_PURPOSES = {"民事起诉状": "original_claim", "民事答辩状": "original_defense",
                           "民事反诉状": "counterclaim_filing", "证据清单": "evidence_list"}
CASE_FIELDS = ("type", "plaintiff", "defendant", "side", "court", "range", "document_roles")


def clean_text(value, limit=500):
    return value.strip()[:limit] if isinstance(value, str) else ""


def case_identity(value):
    return "".join(normalize("NFKC", value).split())


def date_value(value):
    try:
        return date(*map(int, DATE_PARTS.findall(value))).isoformat()
    except (TypeError, ValueError):
        return None


def candidates_in(text, origin, *, service_record=False):
    result = []
    for hit in DATES.finditer(text):
        parsed = date_value(hit[0])
        if not parsed:
            continue
        before = text[max(0, hit.start() - 26):hit.start()]
        label = re.search(r"(送达|签收)(?:日期|时间|日)?[：:为\s]*$", before)
        explicit = label and (label[1] == "送达" or service_record)
        if explicit and re.search(r"未|否认|假设|拟|预计|计划", before[max(0, label.start() - 5):label.start()]):
            explicit = False
        start = hit.start() - len(before) + label.start() if explicit else hit.start() - len(before)
        end = hit.end() if explicit else min(len(text), hit.end() + 26)
        result.append({"value": parsed, "quote": text[start:end], "source": origin,
                       "purpose": "service" if explicit else "fact"})
    return result


def material_dates(material, name, kind):
    rows = material.get("regions") or [{"text": material.get("parsedText", "")}]
    dates = []
    for row in rows[:150]:
        source = {"regionId": row.get("id"), "locator": row.get("locator"),
                  "parseRevision": material.get("parseRevision")}
        for entry in candidates_in(clean_text(row.get("text"), 4000), name,
                                   service_record=kind in {"送达回证", "民事送达回证"}):
            dates.append({**entry, **source})
    return sorted(dates, key=lambda row: row["purpose"] != "service")[:30]


def material_text(material):
    regions = material.get("regions") or []
    return "\n".join(clean_text(region.get("text"), 4000) for region in regions[:150])[:120_000] or clean_text(material.get("parsedText"), 120_000)


def material_candidate(material):
    name = clean_text(material.get("name") or (material.get("file") or {}).get("name"))
    text = material_text(material)
    head = "\n".join(text.splitlines()[:5])[:600]
    label = material.get("type")
    name_matches = [kind for kind, signals in MATERIAL_SIGNALS.items() if any(signal in name for signal in signals)]
    title_lines = [line.strip() for line in head.splitlines() if len(line.strip()) <= 32]
    matches = name_matches or [kind for kind, signals in MATERIAL_SIGNALS.items()
                               if any(any(signal in line for signal in signals) for line in title_lines)]
    # 更具体的合同和仲裁协议不再与泛称合同竞争。
    if any(kind in matches for kind in ("借款合同", "买卖合同", "补充协议", "仲裁协议", "合同对账单")) and "合同" in matches:
        matches.remove("合同")
    for general, specifics in {"仲裁通知": ("仲裁受理通知书", "仲裁答辩通知书", "仲裁反请求通知书"),
                              "补充协议": ("仲裁补充协议",), "送达回证": ("民事送达回证",),
                              "民事裁定书": ("补正裁定书",)}.items():
        if general in matches and any(kind in matches for kind in specifics):
            matches.remove(general)
    if label == "law":
        matches = ["法条"]
    elif label == "case" and not any(kind in JUDGMENTS for kind in matches):
        matches = ["案例"]
    kind = matches[0] if len(matches) == 1 else "未分类"
    metadata = material_metadata(material)
    numbers = list(dict.fromkeys([*(hit[0] for hit in CASE_NUMBER.finditer(head)),
                                  *(row["value"] for key in ("caseNumber", "originalNumber", "arbitrationNumber") for row in metadata.get(key, []))])) if any(item in JUDGMENTS or item in {"补正裁定书", "送达回证", "民事送达回证"} or item.startswith("仲裁") for item in matches) else []
    fields = {}
    for key, label in (("subject", "主体|付款人|借款人"), ("matter", "合同编号|合同号|交易事项"),
                       ("account", "账号|账户号"), ("channel", "渠道|支付渠道")):
        values = {match[1].strip() for match in re.finditer(rf"(?:^|\n)(?:{label})\s*[:：]\s*([^\n，；]{{1,100}})", text)}
        if len(values) == 1:
            fields[key] = next(iter(values))
    period = {}
    for key, label in (("first", "覆盖起日"), ("last", "覆盖截止日")):
        values = {parsed for field in re.findall(rf"(?:^|\n){label}\s*[:：]\s*([^\n，；。]{{1,100}})", text)
                  if (parsed := date_value(field.strip()))}
        if len(values) == 1:
            period[key] = next(iter(values))
    if set(period) != {"first", "last"} or period["first"] > period["last"]:
        period = {}
    return {"id": material["id"], "name": name, "kind": kind, "kinds": matches, "quote": head or name,
            "numbers": numbers, "fields": fields, "dates": material_dates(material, name, kind),
            "calculationFields": list(dict.fromkeys(CALCULATION_FIELD.findall(text)))[:30], "period": period,
            "metadataCandidates": metadata}


def context_input(snapshot, document, manifest, source_key, stage):
    previous = (document or {}).get("reviewContext") or {}
    previous = previous if isinstance(previous, dict) else {}
    selected = previous
    if not isinstance(selected, dict) or selected.get("sourceKey") != source_key or selected.get("confirmed") is not True:
        selected = {}
    else:
        selected = {key: value for key, value in selected.items() if key not in {"confirmedAt", "confirmedBy"}}
    case = {key: clean_text(snapshot.get(key)) for key in CASE_FIELDS}
    choices = selected.get("case")
    if isinstance(choices, dict):
        case.update({key: clean_text(choices[key]) for key in CASE_FIELDS if key in choices})
    details = selected.get("caseDetails")
    if isinstance(details, dict) and isinstance(details.get("parties"), list):
        roles = [f"{clean_text(row.get('role'), 60)}：{clean_text(row.get('name'), 160)}" +
                 (f"（别名：{'、'.join(clean_text(alias, 160) for alias in row['aliases'][:10] if clean_text(alias, 160))}）"
                  if isinstance(row.get("aliases"), list) and row["aliases"] else "")
                 for row in details["parties"][:80] if isinstance(row, dict) and clean_text(row.get("role")) and clean_text(row.get("name"))]
        if roles:
            case["document_roles"] = clean_text("；".join(filter(None, [case["document_roles"], *roles])))
    case["document_type"] = clean_text(selected.get("documentType") or (document or {}).get("documentType"), 60)
    case["stage"] = {"first_instance": "民事一审", "second_instance": "民事二审", "final_award": "商事仲裁"}[stage]
    material_ids = {row["document_id"] for row in manifest["documents"]}
    materials = [material_candidate(row) for row in snapshot["materials"] if row.get("id") in material_ids]
    stale = []
    if not selected and previous.get("confirmed") is True and isinstance(previous.get("specialties"), dict):
        for key, value in list(previous["specialties"].items())[:200]:
            if isinstance(value, dict) and value.get("requested") is True:
                stale.append({"id": key, "kind": clean_text(value.get("kind"), 60), "checkId": clean_text(value.get("checkId"), 160),
                              "state": "STALE", "reason": "本轮文书或材料版本已变化，请重新绑定专项原文"})
    roles = previous.get("caseDetails")
    reference_only = previous.get("confirmed") is True and isinstance(roles, dict) and roles.get("documentPurpose") in {"historical", "opponent"}
    document = document or {}
    working_file = document.get("workingFile") or document.get("file") or {}
    decomposition_context = {"case_id": manifest.get("case_id"), "document_id": document.get("id"),
                             "document_version": working_file.get("hash"), "filename": working_file.get("name"),
                             "block_revision": document.get("boxRevision"), "import_type": document.get("documentType"),
                             "confirmed_type": selected.get("documentType"), "case": case,
                             "document_purpose": details.get("documentPurpose") if isinstance(details, dict) else None}
    return {"sourceKey": source_key, "case": case, "stage": stage, "materials": materials, "confirmed": selected,
            "preparationScope": previous.get("scope", "full"), "modelDisabled": previous.get("modelTransfer") is False,
            "staleSpecialties": stale, "referenceOnly": reference_only, "decompositionContext": decomposition_context}


def confirmed_materials(upstream):
    confirmed = upstream.get("confirmed", {}).get("materials", {})
    if not isinstance(confirmed, dict):
        return {}
    scopes = {}
    for row in upstream.get("materials", []):
        record = confirmed.get(row["id"])
        if not isinstance(record, dict) or record.get("kind") not in MATERIAL_TYPES:
            continue
        scopes[row["id"]] = {"kind": record["kind"], **{key: clean_text(record.get(key)) for key in ("subject", "matter", "account", "channel")
                                                       if clean_text(record.get(key))}}
    return scopes


def review_categories(upstream):
    selected = upstream.get("confirmed", {})
    categories = selected.get("checkCategories", list(REVIEW_CATEGORIES))
    if not isinstance(categories, list) or not categories or any(value not in REVIEW_CATEGORIES for value in categories):
        raise ValueError("请选择有效的核验检查项。")
    return [value for value in REVIEW_CATEGORIES if value in categories]


def scope_mode(upstream):
    mode = upstream.get("confirmed", {}).get("scope", upstream.get("preparationScope", "full"))
    if not isinstance(mode, str) or mode not in SCOPE_KINDS:
        raise ValueError("核验范围无效，请在准备页重新确认。")
    return mode


def document_dates(report):
    return [{**entry, "blockId": row["id"], "position": row.get("position") or row.get("locator")}
            for row in report["blocks"] for entry in candidates_in(row["text"], row["id"])]


def event_date(upstream, report=None):
    selected = upstream.get("confirmed", {})
    value = selected.get("eventDate")
    source = selected.get("eventDateSource")
    if source is not None:
        if not isinstance(source, dict) or source.get("value") != value or source.get("purpose") != "service":
            return None
        if source.get("materialId") and not source.get("blockId"):
            matches = [entry for material in upstream.get("materials", []) if material["id"] == source["materialId"]
                       for entry in material["dates"] if {**entry, "materialId": material["id"]} == source]
        elif source.get("blockId") and report and not source.get("materialId"):
            matches = [entry for entry in document_dates(report) if entry == source]
        else:
            return None
        if len(matches) != 1:
            return None
    return value if isinstance(value, str) and value == date_value(value) else None


def confirmed_period(choice):
    first, last = choice.get("first"), choice.get("last")
    if (isinstance(first, str) and isinstance(last, str) and first == date_value(first) and last == date_value(last)
            and first <= last):
        return {"first": first, "last": last}
    return None


def complete_periods(upstream, evidence, authority, plan):
    from .claim_handoff import approved_choice

    choices = upstream.get("confirmed", {}).get("checks", {})
    if not isinstance(choices, dict):
        return []
    by_id = {row["evidence_id"]: row for row in evidence}
    materials = {row["document_id"]: row for row in authority["materials"]}
    candidates = {row["candidate_id"]: row for row in plan["candidates"]}
    periods, ambiguous = {}, set()
    for check_id, choice in choices.items():
        if (check_id not in candidates or not approved_choice(candidates[check_id], choice) or choice.get("completePeriod") is not True):
            continue
        key = choice.get("evidenceId")
        row = by_id.get(key) if isinstance(key, str) else None
        period = confirmed_period(choice)
        material = materials.get(row["document_id"]) if row else None
        if not period or not material or not all(material.get(field) and material[field] == choice.get(field) for field in ("account", "channel")):
            continue
        if key in periods and periods[key] != period:
            ambiguous.add(key)
        periods[key] = period
    return [{"evidence_id": key, "period": period} for key, period in periods.items() if key not in ambiguous]


def own_case_documents(upstream):
    selected = upstream.get("confirmed", {}).get("materials", {})
    scopes = confirmed_materials(upstream)
    if not isinstance(selected, dict):
        return {}
    by_number = {}
    for row in upstream.get("materials", []):
        choice = selected.get(row["id"])
        if not isinstance(choice, dict) or choice.get("ownCase") is not True or scopes.get(row["id"], {}).get("kind") not in JUDGMENTS or len(row["numbers"]) != 1:
            continue
        number = row["numbers"][0]
        by_number.setdefault(case_identity(number), []).append((row["id"], number))
    return {items[0][0]: items[0][1] for items in by_number.values() if len(items) == 1}


def element_counts(rows):
    counts = dict.fromkeys(("E-SUBJ", "E-CLAIM", "E-FACT", "E-CALC", "E-EVID", "E-PURP", "E-LAW", "E-CASE", "E-FOCUS", "E-PROC", "E-CROSS", "E-ERR"), 0)
    for row in rows:
        if row["limitations"] or row["kind"] == "heading":
            continue
        text, kind = row["text"], row["kind"]
        signals = {"E-SUBJ": re.search(r"^(?:原告|被告|上诉人|被上诉人|申请人|被申请人|答辩人)\s*[:：]", text),
                   "E-CLAIM": kind == "request", "E-FACT": kind == "fact" or any(pattern.search(text) for _, pattern in EVENT_PATTERNS),
                   "E-CALC": AMOUNT.search(text) and re.search(r"合计|利息|利率|计算|余额|截止|尚欠", text),
                   "E-EVID": kind == "exhibit" or re.search(r"证据|回单|流水|附件", text), "E-PURP": re.search(r"证明目的|用于证明", text),
                   "E-LAW": LAW.search(text), "E-CASE": CASE_NUMBER.search(text) or "指导案例" in text,
                   "E-FOCUS": re.search(r"争议焦点|争点|争议在于", text), "E-PROC": re.search(r"期间|期限|送达|管辖|立案|受理", text),
                   "E-CROSS": re.search(r"质证|不予认可|真实性|关联性|对方主张|不认可", text),
                   "E-ERR": re.search(r"原审.{0,35}(?:错误|遗漏|不当|未查明)|一审.{0,35}(?:错误|遗漏|不当|未查明)", text)}
        for key, present in signals.items():
            counts[key] += bool(present)
    return counts


def document_candidates(report, upstream, *, decomposition=None):
    rows = report["blocks"]
    head = "\n".join(row["text"] for row in rows[:8])[:1800]
    from .decomposition_types import classify_document
    regions = (decomposition or classify_document(report, stage=upstream.get("stage"),
                                                confirmed_type=(upstream.get("confirmed") or {}).get("documentType")))["regions"]
    primary = regions[0] if regions else {}
    dates = document_dates(report)
    for material in upstream.get("materials", []):
        dates.extend({**entry, "materialId": material["id"]} for entry in material["dates"])
    dates = list({(entry["value"], entry.get("materialId"), entry.get("blockId"), entry.get("regionId"),
                   entry["quote"]): entry for entry in dates}.values())
    dates.sort(key=lambda row: row["purpose"] != "service")
    dates = dates[:100]
    numbers = list(dict.fromkeys(hit[0] for row in rows for hit in CASE_NUMBER.finditer(row["text"])))[:500]
    suggested = {}
    for key, label in (("plaintiff", "原审原告|原告|申请人"), ("defendant", "原审被告|被告|被申请人")):
        values = {match[1].strip() for match in re.finditer(rf"(?m)^(?:{label})\s*[:：]\s*([^\n，；。]{{1,100}})", head)}
        if len(values) == 1:
            suggested[key] = next(iter(values))
    courts = {match[1].strip() for match in re.finditer(r"(?m)^\s*(?:此致\s*)?([^\n，；。]{2,70}(?:人民法院|仲裁委员会))\s*$", "\n".join(row["text"] for row in rows))}
    if len(courts) == 1:
        suggested["court"] = next(iter(courts))
    causes = {name for name in ("买卖合同纠纷", "服务合同纠纷", "民间借贷纠纷", "合伙合同纠纷") if name in head}
    if len(causes) == 1:
        suggested["type"] = next(iter(causes))
    defense_roles = {match[1] for match in re.finditer(r"(?m)^\s*答辩人\s*[（(](原告|被告)[）)]\s*[:：]", head)}
    if len(defense_roles) == 1:
        suggested["side"] = next(iter(defense_roles))
    roles = list(dict.fromkeys(f"{match[1]}：{match[2].strip()}" for match in re.finditer(r"(?m)^(原告|被告|原审原告|原审被告|上诉人|被上诉人|申请人|被申请人|答辩人)\s*[:：]\s*([^\n，；。]{1,100})", head)))
    if roles:
        suggested["document_roles"] = "；".join(roles)[:500]
    title = primary.get("name") if primary.get("name") in DOCUMENT_TYPES[:-1] else None
    stage = primary.get("suggested_stage") if title and primary.get("subtype") != "defense" and primary.get("suggested_stage") in {
        "first_instance", "second_instance", "final_award"} else None
    return {"sourceKey": upstream.get("sourceKey"), "sourceInputsKey": upstream.get("sourceInputsKey"), "case": upstream.get("case", {}), "stage": upstream.get("stage"),
            "documentType": title, "suggestedStage": stage, "dates": dates,
            "materials": upstream.get("materials", []), "caseNumbers": numbers, "suggestedCase": suggested,
            "caseDetailsCandidates": case_details(report, upstream.get("materials", [])),
            "suggestedTemplate": suggested_template(upstream.get("case", {}).get("type") if upstream.get("case", {}).get("type") not in (None, "", "待识别") else suggested.get("type", "")),
            "specialtyOptions": specialty_options(), "materialTypes": list(MATERIAL_TYPES),
            "procedureSources": [{"id": row["evidence_id"], "materialId": row["document_id"], "kind": row["kind"],
                                  "locator": row["locator"], "text": row["text"]}
                                 for row in upstream.get("procedureSources", [])],
            "elementCounts": element_counts(rows),
            "sections": {kind: sum(row["kind"] == kind and not row["limitations"] for row in rows)
                         for kind in ("metadata", "request", "fact", "legal", "exhibit", "general")}}


def profile_for(upstream, snapshot, candidates, plan, catalog, *, online, specialty_status=None):
    from .claim_handoff import approved_choice

    selected = upstream.get("confirmed", {})
    legal = selected.get("legal", {})
    legal = legal if isinstance(legal, dict) else {}
    categories = review_categories(upstream)
    legal_enabled = online and "legal" in categories and scope_mode(upstream) not in ("facts_evidence", "facts_amounts")
    choices = selected.get("materials") or {}
    choices = choices if isinstance(choices, dict) else {}
    known_numbers = {case_identity(number) for material in candidates["materials"] for number in material["numbers"]
                     if not isinstance(choices.get(material["id"]), dict) or choices[material["id"]].get("ownCase") is not False}
    known_numbers.update(known_case_numbers(selected))
    for key in ("caseNumber", "originalNumber", "arbitrationNumber"):
        known_numbers.update(case_identity(row["value"]) for row in candidates.get("caseDetailsCandidates", {}).get(key, [])
                             if row.get("blockId") and row.get("value"))
    permitted = {case_identity(number) for number in legal.get("externalCases", []) if isinstance(number, str)} if isinstance(legal.get("externalCases"), list) else set()
    profile = {"case_context": {"case": upstream["case"], "scope": scope_mode(upstream)},
               "legal_egress": {"statutes": legal_enabled and legal.get("statutes") is True,
                                "guiding_cases": legal_enabled and legal.get("guidingCases") is True,
                                "external_case_numbers": [number for number in candidates["caseNumbers"]
                                                          if legal_enabled and case_identity(number) in permitted - known_numbers]}}
    if "checkCategories" in selected:
        profile["review_categories"] = categories
    from .claim_completion import completion_bindings, online_plan

    if online and online_plan(upstream) and "facts" in categories:
        bindings = completion_bindings(selected, plan.get("candidates", []))
        if bindings:
            profile["claim_completion"] = bindings
    # Only a newly confirmed online plan may start topic searches. Historical
    # citation permissions and manual specialty approvals are independent.
    if (legal_enabled and scope_mode(upstream) == "full" and online_plan(upstream)
            and legal.get("automaticResearch") == "public-topics-v1"
            and (legal.get("statutes") is True or legal.get("relatedCases") is True)):
        approvals = selected.get("claimApproval")
        if isinstance(approvals, dict):
            profile["automatic_research"] = {
                "version": "public-topics-v1", "cases": legal.get("relatedCases") is True,
                "excluded_numbers": sorted(known_numbers),
                "bindings": {key: value["binding"] for key, value in approvals.items()
                             if isinstance(value, dict) and value.get("decision") in ("approved", "confirmed")
                             and isinstance(value.get("binding"), str) and value["binding"]}}
    own = {}
    for material_id, number in own_case_documents(upstream).items():
        keys = [row for row in catalog["initial_evidence"] if row["document_id"] == material_id]
        if keys:
            best = next((row for row in keys if case_identity(number) in case_identity(row["text"])), keys[0])
            own[number] = best["evidence_id"]
    if own:
        profile["case_file_citations"] = own

    reviews = selected.get("checks") or {}
    checks, issues, facts, events, filings = {}, {}, {}, {}, {}
    procedure_sources = {row["evidence_id"]: row for row in upstream.get("procedureSources", [])}
    requested_searches = set()
    for candidate in plan["candidates"]:
        key = candidate["candidate_id"]
        choice = reviews.get(key) if isinstance(reviews, dict) else None
        if not approved_choice(candidate, choice):
            continue
        group = choice.get("requiredSources", [])
        if not isinstance(group, list) or len(group) > 10:
            continue
        evidence_id = choice.get("evidenceId")
        if group or ("claim" in candidate and evidence_id):
            visible = next((row for row in candidates.get("checks", []) if row["candidate_id"] == key), None)
            if not visible or not isinstance(evidence_id, str) or not evidence_id or len(evidence_id) > 160:
                continue
            available = {row["id"]: row["materialId"] for row in visible["sources"]}
            if len(available) != len(visible["sources"]) or evidence_id not in available:
                continue
        kinds = choice.get("kinds")
        title = clean_text(choice.get("issue"), 500)
        statement = candidate["statement"]
        procedure_ids = choice.get("procedureSourceIds")
        if procedure_ids:
            if group:
                continue
            case = upstream["case"]
            role = {"原告": "PLAINTIFF", "被告": "DEFENDANT"}.get(case.get("side"))
            actor = clean_text(case.get("plaintiff" if role == "PLAINTIFF" else "defendant"), 160)
            opponent = clean_text(case.get("defendant" if role == "PLAINTIFF" else "plaintiff"), 160)
            matter = clean_text(choice.get("matter"), 160)
            if (upstream["stage"] != "first_instance" or not role or not actor or not opponent or not matter or not title
                    or case_identity(actor) == case_identity(opponent)
                    or len(statement) > 4000 or not isinstance(procedure_ids, list) or not 0 < len(procedure_ids) <= 10
                    or any(not isinstance(item, str) or item not in procedure_sources for item in procedure_ids)
                    or len(set(procedure_ids)) != len(procedure_ids)
                    or len(procedure_sources) != len(upstream.get("procedureSources", []))):
                continue
            related = [procedure_sources[item] for item in procedure_ids]
            if any(row["kind"] not in FIRST_INSTANCE_PURPOSES for row in related):
                continue
            issue_id = "issue-" + sha256(title.encode("utf-8")).hexdigest()[:32]
            checks[key] = {"issue_id": issue_id, "statement": statement, "anchors": candidate["anchors"],
                           "requirements": [{"requirement_id": key + ".procedure." + str(number),
                                             "purpose": "核对专项文书原文", "kinds": [row["kind"]],
                                             "evidence_id": row["evidence_id"]}
                                            for number, row in enumerate(related, 1)]}
            issues.setdefault(issue_id, {"title": title})
            filings[key] = {"actor": actor, "role": role, "opponent": opponent, "matter": matter,
                            "sources": [{"purpose": FIRST_INSTANCE_PURPOSES[row["kind"]],
                                         "source": {"evidence_id": row["evidence_id"], "quote": row["text"]},
                                         "necessary": True} for row in related]}
            continue
        if not isinstance(kinds, list) or not kinds or any(kind not in MATERIAL_TYPES or kind == "未分类" for kind in kinds) or not title or len(statement) > 4000:
            continue
        fields = {field: clean_text(choice.get(field)) for field in ("subject", "matter", "account", "channel") if clean_text(choice.get(field))}
        requirement = {"requirement_id": key + ".source", "purpose": clean_text(choice.get("purpose")) or title, "kinds": list(dict.fromkeys(kinds)), **fields}
        if isinstance(evidence_id, str) and len(evidence_id) <= 160 and evidence_id:
            requirement["evidence_id"] = evidence_id
        period = confirmed_period(choice)
        if (choice.get("first") or choice.get("last")) and period is None:
            continue
        if period:
            requirement["period"] = period
        if choice.get("completePeriod") is True:
            if not period or not requirement.get("account") or not requirement.get("channel") or not evidence_id:
                continue
            requirement["complete_period"] = True
        requirements = [requirement]
        if group:
            primary = choices.get(available[evidence_id])
            if not isinstance(primary, dict) or primary.get("kind") not in kinds:
                continue
            used = {evidence_id}
            for number, extra in enumerate(group, 1):
                source_id = extra.get("evidenceId") if isinstance(extra, dict) else None
                if not isinstance(source_id, str) or not source_id or len(source_id) > 160 or source_id in used or source_id not in available:
                    break
                purpose = extra.get("purpose", "")
                if not isinstance(purpose, str) or len(purpose) > 500:
                    break
                material = choices.get(available[source_id])
                if not isinstance(material, dict) or material.get("kind") not in MATERIAL_TYPES or material["kind"] == "未分类":
                    break
                used.add(source_id)
                requirements.append({"requirement_id": key + ".source." + str(number), "purpose": clean_text(purpose) or title,
                                     "kinds": [material["kind"]], "evidence_id": source_id, "necessary": True})
            if len(requirements) != len(group) + 1:
                continue
        issue_id = "issue-" + sha256(title.encode("utf-8")).hexdigest()[:32]
        checks[key] = {"issue_id": issue_id, "statement": statement, "anchors": candidate["anchors"], "requirements": requirements}
        issue = issues.setdefault(issue_id, {"title": title})
        approved_fields = choice.get("facts")
        fact_ids = {}
        if isinstance(approved_fields, dict):
            for name in FACT_FIELDS:
                raw = clean_text(approved_fields.get(name))
                if raw and raw in statement:
                    fact_id = key + "." + name
                    facts[fact_id] = {"check_id": key, "anchor_quote": statement, "value": raw}
                    fact_ids[name] = [fact_id]
        linked = issue.setdefault("fact_ids", [])
        linked.extend(fact_id for ids in fact_ids.values() for fact_id in ids if len(linked) < 30)
        event = choice.get("eventKind")
        event_fields = {name: ids for name, ids in fact_ids.items() if name in EVENT_FACT_FIELDS}
        if event in EVENT_KINDS and requirement.get("matter") and event_fields:
            events[key] = {"kind": event, "matter": requirement["matter"], "check_ids": [key], "fields": event_fields}
        if choice.get("caseSearch") is True:
            issue["case_search"] = True
            if legal_enabled and choice.get("caseSearchAuthorized") is True:
                requested_searches.add(issue_id)
    if checks:
        profile["direction_review"] = {"approved": True, "snapshot": snapshot, "checks": checks, "issues": issues}
    if filings:
        profile["first_instance"] = {"approved": True, "snapshot": snapshot, "checks": filings}
    if facts:
        profile["facts"] = facts
    if events:
        profile["case_events"] = {"approved": True, "snapshot": snapshot, "events": events}
    if requested_searches:
        # 查询仍需同一争点已批准的规则、事实及公开检索词；缺配置的结果由现有 S8 标为待核。
        profile["legal_egress"]["issue_case_search"] = sorted(requested_searches)
    SpecialtyCompiler(upstream, snapshot, candidates, catalog, profile, online).compile(specialty_status if specialty_status is not None else [])
    return profile


def check_candidates(plan, blocks, *, decomposition=None, initial=(), include_ids=()):
    sources = {block["id"]: [{"id": item["evidence_id"], "materialId": item["document_id"],
                             "version": item["document_version"], "locator": item.get("locator"), "text": item["text"][:4000]}
                            for item in block["citations"]["evidence"] if item["evidence_id"] in block["initial_evidence_ids"]]
               for block in blocks}
    result = []
    by_claim = {row["check_id"]: row for row in (decomposition or {}).get("dispatch_mapping", [])}
    by_evidence = {row["evidence_id"]: row for row in initial}
    requested = set(include_ids)
    for row in [*plan["candidates"][:200], *(row for row in plan["candidates"][200:] if row["candidate_id"] in requested)]:
        text = row["statement"]
        amounts = [hit[0] for hit in AMOUNT.finditer(text)]
        dates = [hit[0] for hit in DATES.finditer(text) if date_value(hit[0])]
        identifiers = [hit[2] for hit in IDENTIFIER.finditer(text)]
        currencies = list(dict.fromkeys(re.findall(r"人民币|CNY|美元|USD|欧元|EUR", text)))
        issue = next((name for name, pattern in (("上诉期限及送达", r"上诉期限|送达回证|签收日期"), ("利息复算", r"利息|利率|计息"),
                                                  ("货款或本金余额", r"货款余额|本金余额|尚欠|欠款"), ("原审判项及请求", r"原审判项|原审判决|上诉请求"),
                                                  ("仲裁程序及协议", r"仲裁协议|仲裁请求|仲裁期限"), ("合同履行及付款", r"支付|付款|交付|签收"))
                      if re.search(pattern, text)), row["kind"])
        explicit = re.search(r"(?:争议焦点|争点)\s*[:：]\s*([^。\n]{1,100})", text)
        claim_sources = sources.get(row["fragment_id"], [])
        if "claim" in row:
            mapping = by_claim.get(row["claim"]["check_id"], {})
            permitted = set(mapping.get("initial_evidence_ids", [])) | set(mapping.get("procedure_candidate_ids", []))
            admitted = {item["id"]: item for item in claim_sources if item["id"] in permitted}
            for eid in mapping.get("procedure_candidate_ids", []):
                item = by_evidence.get(eid)
                if item:
                    admitted[eid] = {"id": eid, "materialId": item["document_id"], "version": item["document_version"],
                                     "locator": item["locator"], "text": item["text"]}
            claim_sources = list(admitted.values())
        result.append({**row, "issue": explicit[1] if explicit else issue, "amounts": amounts, "dates": dates,
                       "identifiers": identifiers, "currencies": currencies, "rates": RATE.findall(text),
                       "factCandidates": fact_candidates(text, {"amount": amounts, "date": dates, "identifier": identifiers,
                                                               "currency": currencies, "rate": RATE.findall(text)}),
                       "calculationFields": CALCULATION_FIELD.findall(text),
                       "eventKind": {"付款": "PAYMENT", "交付": "DELIVERY", "合同": "CONTRACT", "签收": "SERVICE"}.get(row["kind"], ""),
                       "sources": claim_sources})
    return result
