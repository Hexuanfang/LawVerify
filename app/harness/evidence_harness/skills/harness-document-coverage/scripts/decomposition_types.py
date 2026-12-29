"""当前十二元素体系的文书定型与区域规则，供文书准备阶段使用。"""

import re
from pathlib import PurePath
from unicodedata import normalize


PROFILE_VERSION = "1.3.1"
RULE_VERSION = "decomposition-types-v1.1"

# 发布包直接携带 document_review 的 Python 模块。开发期回归核对正式 JSON 配置。
ELEMENTS = ("SUBJ", "CLAIM", "FACT", "CALC", "EVID", "PURP", "LAW", "CASE", "FOCUS", "PROC", "CROSS", "ERR")
PROFILE_LEVELS = {
    "qs": ("SUBJ CLAIM FACT CALC LAW PROC", "EVID CASE FOCUS"),
    "db": ("SUBJ CLAIM FACT LAW CROSS", "CALC EVID CASE FOCUS PROC"),
    "zj": ("EVID PURP", "SUBJ FACT CALC"),
    "zz": ("EVID CROSS", "SUBJ FACT CALC PURP LAW PROC"),
    "dlc": ("CLAIM FACT LAW FOCUS", "SUBJ CALC EVID CASE PROC CROSS ERR"),
    "ss": ("SUBJ CLAIM LAW PROC ERR", "FACT CALC EVID CASE FOCUS CROSS"),
    "zs": ("SUBJ CLAIM LAW FOCUS PROC ERR", "FACT CALC EVID CASE CROSS"),
    "lsh": ("SUBJ CLAIM FACT LAW", "CALC CASE PROC"),
    "flyj": ("SUBJ FACT LAW FOCUS", "CLAIM CALC CASE PROC"),
    "proc": ("SUBJ CLAIM LAW PROC", "FACT CALC CASE ERR"),
}
CONSERVATIVE = ("E-CLAIM", "E-FACT", "E-LAW", "E-CALC")

# 子类型、显示名称、基础 profile、适用审级、专属文书角色、可用于定型的标题。
TYPES = {
    "complaint": ("民事起诉状", "qs", "first_instance", "原告", ("民事起诉状", "起诉状", "起诉书")),
    "defense": ("答辩状", "db", "first_instance", "答辩人", ("民事答辩状", "答辩状", "答辩书", "答辩意见")),
    "evidence_list": ("证据清单", "zj", None, None, ("证据清单", "证据目录", "举证清单")),
    "cross_examination": ("质证意见", "zz", None, None, ("质证意见", "质证词", "对证据的质证")),
    "representation": ("代理词", "dlc", None, "代理人", ("代理词", "代理意见", "代理词庭审")),
    "appeal": ("上诉状", "ss", "second_instance", "上诉人", ("民事上诉状", "上诉状")),
    "retrial": ("再审申请书", "zs", "retrial", "再审申请人", ("民事再审申请书", "再审申请书", "再审申请", "申诉状")),
    "letter": ("律师函", "lsh", None, "发函方", ("律师函", "律师声明", "催告函", "敦促函", "催款函", "还款通知函")),
    "legal_opinion": ("法律意见书", "flyj", None, "出具意见方", ("法律意见书", "法律分析报告")),
    "procedure": ("程序申请书", "proc", None, "申请人", ("程序申请书",)),
    "counterclaim": ("反诉状", "qs", "first_instance", "反诉原告", ("民事反诉状", "反诉状")),
    "appeal_response": ("二审答辩状", "db", "second_instance", "被上诉人", ("二审答辩状", "上诉答辩状", "民事二审答辩状")),
    "arbitration_claim": ("仲裁申请书", "qs", "final_award", "仲裁申请人", ("仲裁申请书", "商事仲裁申请书")),
    "arbitration_defense": ("仲裁答辩书", "db", "final_award", "仲裁答辩人", ("仲裁答辩书", "仲裁答辩状")),
    "arbitration_counterclaim": ("仲裁反请求申请书", "qs", "final_award", "反请求申请人",
                                ("仲裁反请求申请书", "仲裁反请求书")),
    "jurisdiction": ("管辖权异议申请书", "proc", None, "申请人", ("管辖权异议申请书", "管辖异议申请书")),
    "preservation": ("财产保全申请书", "proc", None, "申请人", ("财产保全申请书", "保全申请书", "行为保全申请书", "证据保全申请书")),
    "recusal": ("回避申请书", "proc", None, "申请人", ("回避申请书",)),
    "enforcement": ("执行申请书", "proc", "enforcement", "申请执行人", ("强制执行申请书", "执行申请书")),
}
ALIASES = {alias: subtype for subtype, profile in TYPES.items() for alias in profile[4]}
SUPPORTED_STAGES = {"first_instance", "second_instance", "final_award"}

# 标题和结构信号须独立印证。关键词落在引述或普通叙述中时，仅作辅助线索。
PREFIX = r"^\s*(?:[一二三四五六七八九十\d]+[、．.]\s*)?"
REGION_HEADINGS = {
    "反诉请求": "counterclaim", "反诉事实与理由": "counterclaim",
    "仲裁反请求": "arbitration_counterclaim", "反请求": "arbitration_counterclaim",
    "质证意见": "cross_examination", "证据清单": "evidence_list", "证据目录": "evidence_list",
}
BASE_SUBTYPE = {"qs": "complaint", "db": "defense", "zj": "evidence_list", "zz": "cross_examination",
                "dlc": "representation", "ss": "appeal", "zs": "retrial", "lsh": "letter",
                "flyj": "legal_opinion", "proc": "procedure"}


def title_subtype(text):
    return ALIASES.get(re.sub(r"\s+", "", normalize("NFKC", text)))


def profile_levels(profile_key):
    required, optional = PROFILE_LEVELS[profile_key]
    return {f"E-{name}": "required" if name in required.split() else
            "optional" if name in optional.split() else "off" for name in ELEMENTS}


def filename_subtype(name):
    stem = PurePath(name or "").stem
    stem = re.sub(r"\s+", "", normalize("NFKC", stem))
    hits = [(alias, subtype) for alias, subtype in ALIASES.items() if alias in stem]
    # “二审答辩状”包含“答辩状”等短别名，只保留独立名称的匹配。
    maximal = {subtype for alias, subtype in hits if not any(alias != other and alias in other for other, _ in hits)}
    return next(iter(maximal)) if len(maximal) == 1 else None


def structural_signals(blocks):
    texts = [block["text"] for block in blocks if not block["limitations"] and not title_subtype(block["text"])]
    text = "\n".join(texts)
    result = {}

    def add(kind, *signals):
        values = [label for label, pattern in signals if re.search(pattern, text, re.M)]
        if values:
            result[kind] = values

    add("complaint", ("诉讼请求", r"(?m)" + PREFIX + r"诉讼请求(?:[:：]|\s*$)"),
        ("原被告角色", r"(?m)^\s*原告\s*[:：]"), ("判令救济", r"(?m)" + PREFIX + r"(?:请求)?判令"))
    add("defense", ("答辩人", r"(?m)^\s*(?:答辩人|被答辩人)\s*[:：]"),
        ("答辩区", r"(?m)" + PREFIX + r"答辩(?:意见|请求|理由)(?:[:：]|\s*$)"),
        ("对诉请回应", r"针对原告|答辩人(?:认为|请求|辩称)|驳回原告(?:全部|部分)?(?:诉讼)?请求"))
    add("evidence_list", ("证据行", r"(?m)^\s*证据\s*[一二三四五六七八九十\d]+\s*[:：]"),
        ("证明目的", r"证明目的|拟证明事实"))
    if any("row" in block["segments"][0] and re.search(r"证据(?:编号|名称)|材料(?:编号|名称)", block["text"])
           and re.search(r"证明目的|拟证明事实", block["text"]) for block in blocks if not block["limitations"]):
        result.setdefault("evidence_list", []).extend(("证据表头", "证明对象表列"))
    add("cross_examination", ("逐证回应", r"对(?:对方|原告|被告)?(?:提交的)?证据\s*[一二三四五六七八九十\dXx]+|对证据(?:的)?"),
        ("证据异议", r"真实性|合法性|关联性|证明力|不予采信|不予认可"))
    add("representation", ("法庭称谓", r"审判长|审判员|合议庭"), ("代理论证", r"代理意见|代理人认为|发表如下代理"))
    add("appeal", ("上诉请求", r"(?m)" + PREFIX + r"上诉请求(?:[:：]|\s*$)"),
        ("上诉角色", r"(?m)^\s*上诉人\s*[:：]"), ("上诉救济", r"撤销(?:一审|原审|原判)|改判|发回重审"))
    add("retrial", ("再审事由", r"再审事由|再审理由|再审请求"), ("再审申请人", r"(?m)^\s*再审申请人\s*[:：]"))
    add("letter", ("收函对象", r"(?m)^\s*致\s*[^法院\n]{1,80}(?:[:：]|\s*$)|贵方|贵司"),
        ("要求及期限", r"请于.{0,30}内|催告|敦促|限期履行"))
    add("legal_opinion", ("意见出具语境", r"致委托人|受贵司委托|本所律师|法律问题"),
        ("法律分析结论", r"法律分析|法律意见|结论与建议|法律建议"))
    add("counterclaim", ("反诉请求", r"(?m)" + PREFIX + r"反诉请求(?:[:：]|\s*$)"),
        ("反诉身份", r"(?m)^\s*反诉原告\s*[:：]"), ("反诉救济", r"反诉请求判令|反诉原告请求"))
    add("appeal_response", ("上诉回应", r"针对上诉|上诉人的上诉理由|驳回上诉"),
        ("被上诉角色", r"(?m)^\s*被上诉人\s*[:：]|二审答辩"))
    add("arbitration_claim", ("仲裁请求", r"(?m)" + PREFIX + r"仲裁请求(?:[:：]|\s*$)"),
        ("仲裁语境", r"仲裁委员会|仲裁申请人|仲裁庭"))
    add("arbitration_defense", ("仲裁答辩", r"仲裁答辩|答辩人针对仲裁"), ("仲裁语境", r"仲裁请求|仲裁委员会|仲裁庭"))
    add("arbitration_counterclaim", ("反请求", r"(?m)" + PREFIX + r"(?:仲裁)?反请求(?:[:：]|\s*$)"),
        ("仲裁语境", r"仲裁委员会|仲裁庭|反请求申请人"))
    for subtype, word in (("jurisdiction", "管辖(?:权)?异议"), ("preservation", "(?:财产|行为|证据)?保全"),
                          ("recusal", "回避"), ("enforcement", "(?:强制)?执行")):
        add(subtype, ("程序请求", r"申请.{0,20}" + word + r"|" + word + r"请求"),
            ("程序对象", word + r"(?:对象|标的|事由|依据|申请人|期限|法院)"))
    return result


def compatible(left, right):
    return TYPES[left][1] == TYPES[right][1]


def section_subtype(block):
    text = block["text"].strip()
    if block["limitations"]:
        return None
    for heading, subtype in REGION_HEADINGS.items():
        if re.match(PREFIX + re.escape(heading) + r"(?:\s*[:：]|\s*$)", text):
            return subtype
    return None


def region_slices(blocks):
    if not blocks:
        return []
    cuts = [(0, None)]
    current = None
    substantive = False
    for index, block in enumerate(blocks):
        if block["limitations"]:
            continue
        title = title_subtype(block["text"])
        section = section_subtype(block)
        if current == "appeal_response" and title == "defense" and block["text"].strip() == "答辩意见":
            title = None
        if section == "counterclaim" and re.search(r"驳回.{0,15}反诉", block["text"]):
            section = None
        # 诉请或附件标题可属于普通文书内部。明确不同文书功能的段落才开始新的区域。
        if section == "evidence_list" and not title and not any(
                "row" in row["segments"][0] or "证明目的" in row["text"] for row in blocks[index + 1:index + 5]):
            section = None
        subtype = title or section
        if subtype and subtype != current:
            previous_established = current is not None or any(
                len(signals) >= 2 for signals in structural_signals(blocks[cuts[-1][0]:index]).values())
            if substantive and index and previous_established:
                cuts.append((index, subtype))
                current = subtype
                substantive = False
            elif not cuts[-1][1]:
                cuts[-1] = (cuts[-1][0], subtype)
                current = subtype
        if not title and (not section or ":" in block["text"] or "：" in block["text"]) and block["kind"] not in {
                "heading", "metadata", "table_header"}:
            substantive = True
    return [(blocks[start:cuts[i + 1][0] if i + 1 < len(cuts) else len(blocks)], hint)
            for i, (start, hint) in enumerate(cuts)]


def classify_region(blocks, hint, file_hint, import_hint, confirmed, stage):
    titles = list(dict.fromkeys(subtype for block in blocks[:8] if not block["limitations"]
                               and (subtype := title_subtype(block["text"]))))
    title = titles[0] if titles else None
    body = structural_signals(blocks)
    strong = {subtype for subtype, reasons in body.items() if len(reasons) >= 2}
    primary = title or hint
    if primary is None and confirmed and not any(not compatible(confirmed, candidate) for candidate in strong):
        primary = confirmed
    if primary is None:
        if len({TYPES[subtype][1] for subtype in strong}) == 1:
            base = BASE_SUBTYPE[TYPES[next(iter(strong))][1]]
            specific = strong - {base}
            primary = next(iter(specific)) if len(specific) == 1 else base
        elif not strong and len(body) == 1:
            primary = next(iter(body))

    candidates = []
    for subtype in dict.fromkeys(filter(None, (primary, *titles, hint, confirmed, *body, file_hint, import_hint))):
        reasons = [*body.get(subtype, [])]
        if subtype in titles:
            reasons.append("独立标题")
        if subtype == hint:
            reasons.append("明确内容区")
        if subtype == confirmed:
            reasons.append("当前版本已确认类型")
        if subtype == file_hint:
            reasons.append("文件名线索")
        if subtype == import_hint:
            reasons.append("导入类型线索")
        candidates.append({"subtype": subtype, "profile_key": TYPES[subtype][1], "name": TYPES[subtype][0], "reasons": reasons})

    reasons = []
    confidence = "LOW"
    if primary:
        specific = {subtype for subtype in strong if subtype != BASE_SUBTYPE[TYPES[subtype][1]]}
        conflict = (any(not compatible(primary, subtype) for subtype in strong)
                    or any(subtype != primary and subtype != BASE_SUBTYPE[TYPES[primary][1]] for subtype in titles)
                    or primary != BASE_SUBTYPE[TYPES[primary][1]] and any(subtype != primary for subtype in specific))
        if confirmed and (not compatible(primary, confirmed) or
                          TYPES[primary][2] and TYPES[confirmed][2] and TYPES[primary][2] != TYPES[confirmed][2]):
            conflict = True
        if conflict:
            reasons.append("正文结构、标题或已确认类型冲突")
            primary = None
        elif file_hint and not compatible(primary, file_hint) and not (title or hint or confirmed):
            # 正文只有类型线索且与文件名冲突时，保留两个候选，等待用户确认。
            reasons.append("文件名与正文线索冲突，缺少独立标题或确认类型")
            primary = None
        else:
            corroboration = any(compatible(primary, subtype) and values for subtype, values in body.items())
            confirmed_match = confirmed == primary
            confidence = "HIGH" if confirmed_match or primary in strong or (title or hint) and corroboration else "MEDIUM"
            if file_hint and not compatible(primary, file_hint):
                reasons.append("文件名与原文类型不一致")
                if not confirmed_match:
                    confidence = "MEDIUM"
            if import_hint and not compatible(primary, import_hint):
                reasons.append("导入类型与原文类型不一致")
                if not confirmed_match:
                    confidence = "MEDIUM"
            if confidence == "MEDIUM":
                reasons.append("类型仍需复核或确认")
    if primary is None and not reasons:
        reasons.append("缺少一致的文书类型依据")

    name, profile, expected_stage, role, _ = TYPES[primary] if primary else (None, None, None, None, ())
    counterpart = {"complaint": "被告", "defense": "原告", "counterclaim": "反诉被告",
                   "appeal": "被上诉人", "appeal_response": "上诉人", "arbitration_claim": "被申请人",
                   "arbitration_defense": "仲裁申请人", "arbitration_counterclaim": "反请求被申请人"}.get(primary)
    stage_match = expected_stage is None or expected_stage == stage
    if not stage_match:
        reasons.append("文书程序与当前核验阶段不一致")
    levels = profile_levels(profile) if profile else {}
    allowed = ([key for key, level in levels.items() if level != "off"] if confidence == "HIGH" else
               [key for key in CONSERVATIVE if not profile or levels[key] != "off"])
    return {
        "profile_key": profile, "subtype": primary, "name": name, "confidence": confidence,
        "stage": stage, "suggested_stage": expected_stage, "stage_matches": stage_match,
        "author_role": role if confidence == "HIGH" else None,
        "author_role_basis": "DOCUMENT_TYPE" if role and confidence == "HIGH" else None,
        "counterparty_role": counterpart if confidence == "HIGH" else None,
        "candidates": candidates, "reasons": reasons, "element_levels": levels,
        "extraction_mode": "PROFILE" if confidence == "HIGH" else "CONSERVATIVE",
        "allowed_elements": allowed,
        "procedure_checks_allowed": confidence == "HIGH" and stage_match and stage in SUPPORTED_STAGES
        and expected_stage in SUPPORTED_STAGES,
    }


def classify_document(report, *, filename=None, import_type=None, confirmed_type=None, stage=None):
    blocks = report["blocks"]
    slices = region_slices(blocks)
    confirmed = title_subtype(confirmed_type or "")
    file_hint = filename_subtype(filename or report.get("file"))
    import_hint = title_subtype(import_type or "")
    regions = []
    for index, (part, hint) in enumerate(slices, 1):
        # 全文确认及文件名属于主文书，后续独立区域使用各自原文特征。
        result = classify_region(part, hint, file_hint if index == 1 else None, import_hint if index == 1 else None,
                                 confirmed if index == 1 else None, stage)
        regions.append({"region_id": f"region-{index}", "block_ids": [block["id"] for block in part], **result})
    primary = regions[0] if regions else None
    return {
        "confidence": "MIXED" if len(regions) > 1 else primary["confidence"] if primary else "LOW",
        "primary_region_id": primary["region_id"] if primary else None,
        "regions": regions,
    }
