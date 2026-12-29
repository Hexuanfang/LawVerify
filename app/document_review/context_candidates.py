"""从已解析的原文提取待确认字段。候选本身不具有审批效力。"""

import re


PARTY_LABELS = "原审原告|原审被告|被上诉人|上诉人|被申请人|申请人|原告|被告|第三人|答辩人|买方|卖方|借款人|出借人|付款人|收款人"
NUMBER_LABELS = {"caseNumber": "本案案号|案号", "originalNumber": "原审案号|一审案号", "arbitrationNumber": "仲裁案号"}
MATERIAL_LABELS = {"evidenceNo": "证据编号|证据序号|证据号", "proofPurpose": "证明目的|待证事实",
                   "subject": "主体|付款人|借款人|买方", "matter": "买卖合同编号|合同编号|合同号|借款编号|交易事项",
                   "account": "账号|账户号", "channel": "渠道|支付渠道", "first": "覆盖起日|账期起日", "last": "覆盖截止日"}
FACT_LABELS = {"subject": "主体|买方|借款人|上诉人|原告|申请人|付款人|受送达人",
               "counterparty": "卖方|出借人|被上诉人|被告|被申请人|收款人",
               "matter": "交易事项|合同标的|仲裁事项|争议事项",
               "identifier": "买卖合同编号|合同编号|借款编号|合同号|交易编号",
               "case_number": "本案案号|原审案号|一审案号|仲裁案号|案号",
               "rate": "年利率|月利率|利率", "date": "核算截止日|余额截止日|计息截止日|送达日期|实际放款日"}


def labelled(text, labels):
    pattern = rf"(?:^|[\n；，。])\s*(?:{labels})\s*[:：]\s*([^\n，；。]{{1,160}})"
    return [(hit[1].strip(), hit[0].strip(' \n；，。')) for hit in re.finditer(pattern, text) if hit[1].strip()]


def add_candidate(target, key, value, quote, source):
    if key in NUMBER_LABELS:
        # 并排表头的下一栏常与案号落在同一段。保留整段出处，值只取案号。
        value = re.split(r"(?<=号)\s*(?=(?:案由|承办法官|审判长|法院|原告|被告)\s*[:：])", value, maxsplit=1)[0]
    rows = target.setdefault(key, [])
    candidate = {"value": value, "quote": quote, **source}
    if candidate not in rows and len(rows) < 30:
        rows.append(candidate)


def party_candidates(text, source):
    for match in re.finditer(rf"(?:^|\n)\s*({PARTY_LABELS})\s*[:：]\s*([^\n，；。]{{1,100}})", text):
        role, name = match[1], match[2].strip()
        alias = re.fullmatch(r"(.+?)[（(](?:以下)?简称[：:]?[“\"]?([^）)“”\"]+)[”\"]?[）)]", name)
        yield {"role": role, "name": alias[1].strip() if alias else name, "aliases": [alias[2].strip()] if alias else [],
               "quote": match[0].strip(), **source}


def material_metadata(material):
    result = {}
    rows = material.get("regions") or [{"text": material.get("parsedText", "")}]
    for row in rows[:150]:
        text = row.get("text") or ""
        source = {"materialId": material["id"], "materialName": material.get("name") or (material.get("file") or {}).get("name"), "parseRevision": material.get("parseRevision"),
                  "regionId": row.get("id"), "locator": row.get("locator")}
        for key, labels in (MATERIAL_LABELS | NUMBER_LABELS).items():
            for value, quote in labelled(text, labels):
                add_candidate(result, key, value, quote, source)
        for party in party_candidates(text, source):
            parties = result.setdefault("parties", [])
            if party not in parties and len(parties) < 30:
                parties.append(party)
    return result


def case_details(report, materials):
    result = {}
    parties = []
    for block in report["blocks"][:80]:
        text = block["text"]
        source = {"blockId": block["id"], "position": block.get("position") or block.get("locator")}
        for key, labels in NUMBER_LABELS.items():
            for value, quote in labelled(text, labels):
                # 只接受独立标签的值；多个案号并列时须人工选择。
                add_candidate(result, key, value, quote, source)
        for party in party_candidates(text, source):
            if party not in parties:
                parties.append(party)
    for material in materials:
        metadata = material.get("metadataCandidates", {})
        parties.extend(row for row in metadata.get("parties", []) if row not in parties)
        for key in NUMBER_LABELS:
            for row in metadata.get(key, []):
                # 材料中的案号未必是本案案号，保留出处供选择。
                add_candidate(result, key, row["value"], row["quote"], {k: v for k, v in row.items() if k not in {"value", "quote"}})
    result["parties"] = parties[:80]
    return result


def suggested_template(cause):
    if "买卖合同" in cause:
        return "sale"
    if "民间借贷" in cause or "借款合同" in cause:
        return "loan"
    return "generic"


def fact_candidates(text, base):
    values = {key: list(dict.fromkeys(rows)) for key, rows in base.items() if rows}
    for key, labels in FACT_LABELS.items():
        matches = [value for value, _ in labelled(text, labels)]
        if matches:
            values[key] = list(dict.fromkeys([*values.get(key, []), *matches]))[:30]
    return values


SPECIALTY_OPTIONS = [
    {"kind": "sale_balance", "label": "货款余额复算", "template": "sale", "pattern": r"^\s*货款余额\s*[:：]", "fields": ["number", "buyer", "cutoff"]},
    {"kind": "loan_balance", "label": "借款本金余额复算", "template": "loan", "pattern": r"^\s*借款本金余额\s*[:：]", "fields": ["number", "borrower", "cutoff"]},
    {"kind": "loan_interest", "label": "借款利息复算", "template": "loan", "pattern": r"^\s*利息合计\s*[:：]", "fields": ["number", "borrower", "cutoff"]},
    {"kind": "appeal_deadline", "label": "上诉期限复算", "stage": "second_instance", "pattern": r"^\s*上诉期限\s*[:：]", "fields": ["case_number", "appellant"]},
    {"kind": "appeal_comparison", "label": "原审判项对照", "stage": "second_instance", "pattern": r"原审判项|原审判决|一审判决|上诉请求|改判|撤销原判|发回重审"},
    {"kind": "arbitration_claim", "label": "仲裁协议与请求对照", "stage": "final_award", "pattern": r"仲裁协议|仲裁请求|反请求|^请求[^。；]*仲裁委员会"},
    {"kind": "arbitration_period", "label": "仲裁程序期限", "stage": "final_award", "pattern": r"仲裁.*期限|答辩期限|反请求期限"},
    {"kind": "arbitration_objection", "label": "仲裁异议时间对照", "stage": "final_award", "pattern": r"仲裁.*异议|首次开庭"},
    {"kind": "rule_applicability", "label": "法条适用", "pattern": r"第[一二三四五六七八九十百千万零0-9]+条|根据.*法"},
    {"kind": "structured_argument", "label": "要件涵摄与争点攻防", "pattern": r"争议焦点|诉讼请求|答辩请求|抗辩"},
    {"kind": "case_comparison", "label": "正反类案研究", "pattern": r"类案|指导案例|裁判观点"},
]


def specialty_options():
    return [{k: v for k, v in row.items() if k != "pattern"} for row in SPECIALTY_OPTIONS]


def specialty_candidates(checks, stage, template):
    return [{"id": f"{option['kind']}:{row['candidate_id']}", "kind": option["kind"],
             "checkId": row["candidate_id"], "label": option["label"], "quote": row["statement"]}
            for option in SPECIALTY_OPTIONS
            if option.get("stage", stage) == stage and option.get("template", template) == template
            for row in checks if re.search(option["pattern"], row["statement"]) or
            (stage == "first_instance" and option["kind"] in {"rule_applicability", "structured_argument", "case_comparison"}
             and (row.get("claim") or {}).get("element_type") == "E-CLAIM") or
            (option["kind"] == "appeal_comparison" and (row.get("claim") or {}).get("element_type") == "E-ERR")]
