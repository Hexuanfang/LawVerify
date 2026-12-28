"""把律师确认的专项输入映射为既有核验配置，逐项报告无法绑定的原因。"""

from datetime import date
from hashlib import sha256
from urllib.parse import urlparse
import json
import re
from unicodedata import normalize

from .context_candidates import SPECIALTY_OPTIONS, suggested_template


CALCULATIONS = {"sale_balance": ("number", "buyer", "cutoff"), "loan_balance": ("number", "borrower", "cutoff"),
                "loan_interest": ("number", "borrower", "cutoff"), "appeal_deadline": ("case_number", "appellant")}
VALUE_FIELDS = ("outcome", "amount", "party", "beneficiary", "responsibility")
PARTIES = ("plaintiff", "defendant")


class MissingInput(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise MissingInput(message)


def obj(value):
    return value if isinstance(value, dict) else {}


def rows(value, limit=30):
    require(isinstance(value, list) and len(value) <= limit, "配置列表无效或超过上限")
    return value


def text(value, label, limit=160):
    require(isinstance(value, str) and 0 < len(value.strip()) <= limit, f"请确认{label}")
    return value.strip()


def optional(value, limit=500):
    return value.strip()[:limit] if isinstance(value, str) else ""


def day(value, label):
    value = text(value, label, 10)
    try:
        require(date.fromisoformat(value).isoformat() == value, f"{label}格式无效")
    except ValueError:
        raise MissingInput(f"{label}格式无效") from None
    return value


def integer(value, label, minimum=1, maximum=365):
    require(type(value) is int and minimum <= value <= maximum, f"请确认{label}（{minimum}–{maximum}）")
    return value


def identity(value):
    return "".join(normalize("NFKC", value).split())


def public_url(value):
    value = text(value, "规则出处网址", 400)
    parsed = urlparse(value)
    require(parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password, "规则出处须为公开 HTTPS 网址")
    return value


def known_case_numbers(selected):
    details = obj(selected.get("caseDetails"))
    return {identity(value) for key in ("caseNumber", "originalNumber", "arbitrationNumber")
            if (value := optional(details.get(key), 160))}


class SpecialtyCompiler:
    def __init__(self, upstream, snapshot, candidates, catalog, profile, online):
        self.upstream, self.snapshot, self.profile = upstream, snapshot, profile
        self.selected = obj(upstream.get("confirmed"))
        self.stage = upstream["stage"]
        self.template = self.selected.get("template", suggested_template(upstream["case"].get("type", "")))
        self.online = online
        self.checks = profile.get("direction_review", {}).get("checks", {})
        self.issues = profile.get("direction_review", {}).get("issues", {})
        self.facts = profile.get("facts", {})
        self.candidates = {row["candidate_id"]: row for row in candidates.get("checks", [])}
        self.case_candidates = obj(candidates.get("caseDetailsCandidates"))
        self.materials = obj(self.selected.get("materials"))
        self.sources = {row["evidence_id"]: (row, self.materials.get(row["document_id"], {}).get("kind"))
                        for row in catalog["initial_evidence"] if isinstance(self.materials.get(row["document_id"], {}), dict)}
        self.sources.update({row["evidence_id"]: (row, row["kind"]) for row in upstream.get("procedureSources", [])})
        self.rule_ids = {}

    def check(self, value, issue=None):
        key = text(value, "已批准原文检查项")
        require(key in self.checks and key in self.candidates, "原文检查项未批准或已变化")
        check = self.checks[key]
        require(issue is None or check["issue_id"] == issue, "检查项须关联同一争点")
        return key, check

    def fact(self, value, issue):
        reference = obj(value)
        key, _ = self.check(reference.get("checkId"), issue)
        field = text(reference.get("field"), "事实字段", 40)
        fact_id = f"{key}.{field}"
        require(fact_id in self.facts and fact_id in self.issues[issue].get("fact_ids", []), "所选事实未确认或无法回查当前原文")
        return fact_id

    def fact_list(self, value, issue):
        facts = sorted(set(self.fact(ref, issue) for ref in rows(value)))
        require(bool(facts), "请选择同一争点下已确认的事实")
        return facts

    def source(self, value, kinds=None):
        ref = obj(value)
        key = text(ref.get("evidenceId"), "原件来源")
        require(key in self.sources, "原件来源不在本轮材料或专项来源目录中")
        source, kind = self.sources[key]
        require(kind and (kinds is None or kind in kinds), "请确认来源材料类型与当前专项一致")
        quote = text(ref.get("quote"), "原件摘录", 4000)
        require(source["text"].count(quote) == 1, "原件摘录无法在当前来源唯一回查")
        return {"evidence_id": key, "quote": quote}

    def section(self, name, header, key, row):
        existing = self.profile.get(name)
        if existing is not None:
            require(all(existing.get(field) == value for field, value in header.items()), "同一专项的已确认规则或来源配置冲突")
            require(key not in existing["checks"], "同一原文已配置该程序专项")
        else:
            existing = self.profile[name] = {**header, "approved": True, "snapshot": self.snapshot, "checks": {}}
        existing["checks"][key] = row

    def deadline_sources(self, key, needed, inputs, first, last):
        from harness.evidence_harness.runtime.skill_runtime import invoke_skill

        def field(source, label):
            anchor = invoke_skill("F1", "field", source["text"], label)
            return anchor["value"] if anchor else ""

        def source_for(check_id):
            requirements = self.checks[check_id]["requirements"]
            require(len(requirements) == 1 and requirements[0].get("evidence_id") in self.sources,
                    "请为上诉期限的每项事实绑定唯一原件")
            return requirements[0]["evidence_id"]

        number = self.facts[inputs["case_number"]]
        party = self.facts[inputs["appellant"]]
        original_number = optional(obj(self.selected.get("caseDetails")).get("originalNumber"))
        require(not original_number or identity(original_number) == identity(number["value"]), "原审案号与核验方案不一致")
        judgment_id = source_for(number["check_id"])
        receipt_id = source_for(party["check_id"])
        judgment, kind = self.sources[judgment_id]
        receipt, receipt_kind = self.sources[receipt_id]
        require(source_for(key) == judgment_id and kind in {"民事判决书", "民事裁定书"}
                and receipt_kind in {"送达回证", "民事送达回证"}, "请绑定同一原审裁判和签收回证")
        require(all(identity(field(source, "案号")) == identity(number["value"]) for source in (judgment, receipt)),
                "裁判、送达回证与原审案号不一致")
        require(field(judgment, "裁判类型") == kind and field(judgment, "可上诉") == "是", "请核对裁判类型和可上诉性")
        require(field(receipt, "受送达人") == party["value"] and field(receipt, "送达文书") == kind
                and field(receipt, "送达方式") == "直接送达" and field(receipt, "签收状态") == "已签收",
                "请核对受送达人、送达文书、送达方式及签收状态")
        served = day(field(receipt, "送达日期"), "送达日期")
        require(first <= served <= last, "签收日超出所选规则的有效期")
        bound = [(source_for(cid), self.checks[cid]["statement"]) for cid in needed]
        require(any(eid == judgment_id and re.fullmatch(r"裁判类型\s*[:：]\s*" + kind, statement) for eid, statement in bound)
                and any(eid == receipt_id and re.fullmatch(r"送达日期\s*[:：]\s*" + served, statement) for eid, statement in bound),
                "请选择与原件一致的裁判类型和送达日期检查项")

    def calculation(self, specialty_id, key, check, item):
        kind = item["kind"]
        issue = check["issue_id"]
        refs = obj(item.get("factRefs"))
        inputs = {slot: self.fact(refs.get(slot), issue) for slot in CALCULATIONS[kind]}
        needed = sorted(set(self.check(value, issue)[0] for value in rows(item.get("requiredCheckIds"), 50)))
        require(needed and all(self.facts[fact]["check_id"] in needed for fact in inputs.values()), "请选择覆盖全部输入事实及必要来源的检查项")
        target = next(row["pattern"] for row in SPECIALTY_OPTIONS if row["kind"] == kind)
        require(re.search(target, check["statement"]), "复算目标与现有引擎支持的原文格式不匹配")
        rule = obj(item.get("rule"))
        require(rule.get("approved") is True, "请确认本案采用的计算方法及参数")
        rule_version = self.snapshot["rule_version"]
        if kind == "sale_balance":
            require(rule.get("template") == "due_less_allocated_payments" and rule.get("currency") == "CNY", "仅支持已到期人民币货款减已分配付款的现有模板")
            name = "sale_balance"
            configured = {"approved": True, "rule_id": "sale-balance-confirmed", "version": rule_version,
                          "snapshot_rule_version": rule_version, "method": "due_less_allocated_payments", "currency": "CNY"}
        elif kind in {"loan_balance", "loan_interest"}:
            require(rule.get("template") == "simple_interest_actual_days" and rule.get("currency") == "CNY"
                    and rule.get("dayBasis") in (360, 365, 366) and rule.get("rounding") in ("HALF_UP", "HALF_EVEN"), "请确认人民币单利模板、日基数和舍入方式")
            name = "loan_interest"
            configured = {"approved": True, "rule_id": "loan-interest-confirmed", "version": rule_version, "snapshot_rule_version": rule_version,
                          "method": "simple_interest_actual_days", "day_basis": rule["dayBasis"], "currency": "CNY", "minor_units": 2,
                          "rounding": rule["rounding"], "repayment_basis": "principal_on_transaction_date"}
        else:
            require(self.upstream["case"].get("document_type") == "上诉状", "现有期限模板仅接收境内普通民事上诉状")
            require(rule.get("ordinaryDomestic") is True and rule.get("sourceReviewed") is True and rule.get("calendarReviewed") is True,
                    "请确认已审期限规则、适用范围及休假日历")
            first, last = day(rule.get("effectiveFrom"), "规则生效日"), day(rule.get("effectiveUntil"), "规则截止日")
            self.deadline_sources(key, needed, inputs, first, last)
            calendar_first, calendar_last = day(rule.get("calendarFrom"), "日历起日"), day(rule.get("calendarUntil"), "日历截止日")
            closed = sorted(set(day(value, "休假日") for value in rows(rule.get("closedDates"), 366)))
            require(first <= last and calendar_first <= calendar_last and all(calendar_first <= value <= calendar_last for value in closed), "规则或日历期间无效")
            name = "appeal_deadline"
            configured = {"document_type": "appeal", "scope": "ordinary_domestic_civil",
                          "rule": {"rule_id": text(rule.get("ruleId"), "已审规则标识及版本"), "version": rule_version,
                                   "authority_url": public_url(rule.get("sourceUrl")), "effective_from": first, "effective_until": last,
                                   "days": {"民事判决书": integer(rule.get("judgmentDays"), "判决期限天数"),
                                            "民事裁定书": integer(rule.get("rulingDays"), "裁定期限天数")}},
                          "calendar": {"version": text(rule.get("calendarVersion"), "日历版本"), "from": calendar_first,
                                       "until": calendar_last, "closed_dates": closed}}
        require(name not in self.profile or self.profile[name] == configured, "同一文书不能使用相互冲突的复算规则")
        self.section("case_calculations", {}, specialty_id, {"kind": kind, "issue_id": issue, "target_check_id": key,
                                                           "required_check_ids": needed, "input_facts": inputs})
        self.profile[name] = configured

    def values(self, value, quote):
        result = {field: optional(obj(value).get(field), 120) for field in VALUE_FIELDS}
        result = {field: raw for field, raw in result.items() if raw}
        require(all(identity(raw) in identity(quote) for raw in result.values()), "判项值须出现在相应原文摘录中")
        return result

    def appeal(self, key, check, item):
        params = obj(item.get("parameters"))
        number = text(obj(self.selected.get("caseDetails")).get("originalNumber"), "原审案号")
        original = self.source(params.get("original"), {"民事判决书", "民事裁定书"})
        dispositions = []
        used = set()
        for row in rows(params.get("items")):
            row = obj(row)
            identity_key = text(row.get("id"), "判项编号", 80)
            require(identity_key not in used, "判项编号重复")
            quote = text(row.get("quote"), "判项原文", 4000)
            require(self.sources[original["evidence_id"]][0]["text"].count(quote) == 1, "判项原文无法从原审裁判唯一定位")
            dispositions.append({"id": identity_key, "matter": text(row.get("matter"), "判项事项", 120),
                                 "quote": quote, "values": self.values(row.get("values"), quote)})
            used.add(identity_key)
        require(bool(dispositions), "请选择原审判项并确认其摘录")
        kind = params.get("checkKind", "statement")
        require(kind in ("statement", "change_request", "opponent_request", "new_request", "new_evidence"), "请确认上诉对照类型")
        targets = [text(value, "目标判项", 80) for value in rows(params.get("targets", []), 12)]
        require((kind == "new_request" or bool(targets)) and set(targets) <= used, "请选择有效的原审目标判项")
        values = self.values(params.get("values"), check["statement"])
        require(kind != "statement" or bool(values), "请确认当前文书要对照的具体判项值")
        sources = [self.source(source) for source in rows(params.get("sources", []), 10)]
        decision = {"original": {"evidence_id": original["evidence_id"], "items": dispositions, "complete": params.get("complete") is True}}
        correction = obj(params.get("correction"))
        if correction.get("enabled") is True:
            source = self.source(correction.get("source"), {"补正裁定书"})
            corrected = []
            for row in rows(correction.get("items")):
                row = obj(row)
                target = text(row.get("id"), "补正所对应的原审判项", 80)
                require(target in used and all(value["id"] != target for value in corrected), "请选择不重复的原审判项")
                quote = text(row.get("quote"), "补正判项原文", 4000)
                require(self.sources[source["evidence_id"]][0]["text"].count(quote) == 1, "补正原文无法在当前裁定唯一回查")
                corrected.append({"id": target, "matter": next(value["matter"] for value in dispositions if value["id"] == target),
                                  "quote": quote, "values": self.values(row.get("values"), quote)})
            require(corrected, "请登记补正的判项")
            decision["correction"] = {"evidence_id": source["evidence_id"], "items": corrected, "complete": correction.get("complete") is True}
        self.section("appeal_comparison", {"original_number": number, "decision": decision}, key,
                     {"kind": kind, "targets": targets, "values": values, "sources": sources})

    def arbitration(self, key, check, item):
        params = obj(item.get("parameters"))
        kind = item["kind"]
        existing = self.profile.get("arbitration", {"agreements": [], "rules": []})
        agreements, rules = list(existing["agreements"]), list(existing["rules"])
        if kind == "arbitration_claim":
            for row in rows(params.get("agreements"), 20):
                row = obj(row)
                source = self.source(row.get("source"), {"仲裁协议", "仲裁条款", "仲裁补充协议", "合同"})
                agreement = {"id": text(row.get("id"), "协议编号", 80), "source": source, "institution": text(row.get("institution"), "协议仲裁机构"),
                             "parties": [text(value, "协议当事人") for value in rows(row.get("parties"), 20)],
                             "matters": [text(value, "协议事项") for value in rows(row.get("matters"), 20)]}
                if row.get("supersedes"):
                    agreement["supersedes"] = text(row["supersedes"], "被替代协议编号", 80)
                require(agreement["parties"] and agreement["matters"] and all(identity(value) in identity(source["quote"])
                        for value in [agreement["institution"], *agreement["parties"], *agreement["matters"]]), "协议主体、机构及事项须在原件摘录中")
                require(not any(old["id"] == agreement["id"] and old != agreement for old in agreements), "同一仲裁协议确认信息冲突")
                if agreement not in agreements:
                    agreements.append(agreement)
            require(bool(agreements), "请确认仲裁协议及原件范围")
            entry = {"kind": "counterclaim" if params.get("counterclaim") is True else "claim", "parties": [text(value, "请求当事人") for value in rows(params.get("parties"), 20)],
                     "matter": text(params.get("matter"), "仲裁请求事项")}
            if params.get("institution"):
                entry["institution"] = text(params["institution"], "请求中的仲裁机构")
            require(entry["parties"] and all(identity(value) in identity(check["statement"]) for value in [*entry["parties"], entry["matter"], *([entry["institution"]] if "institution" in entry else [])]), "当前仲裁请求字段须来自待核原文")
        elif kind == "arbitration_period":
            rule = obj(item.get("rule"))
            require(rule.get("approved") is True, "请确认机构规则版本及适用期限")
            # 机构规则必须来自隔离的程序原件，不把规则当作普通事实证据入卷。
            source = self.source(rule.get("source"), {"机构仲裁规则"})
            require(any(row["evidence_id"] == source["evidence_id"] for row in self.upstream.get("procedureSources", [])), "机构规则须作为隔离后的专项来源提供")
            entry = {"kind": "period", "notice": self.source(params.get("notice"), {"仲裁受理通知书", "仲裁答辩通知书", "仲裁反请求通知书"}),
                     "institution": text(params.get("institution"), "仲裁机构"), "recipient": text(params.get("recipient"), "送达对象"),
                     "case_number": text(obj(self.selected.get("caseDetails")).get("arbitrationNumber"), "仲裁案号"), "period": text(params.get("period"), "期限类型")}
            start, end = day(rule.get("from"), "规则生效日"), day(rule.get("until"), "规则截止日")
            require(start < end, "规则有效区间无效")
            definition = {"source": source, "institution": entry["institution"], "period": entry["period"],
                          "version": text(rule.get("version"), "机构规则版本"), "from": start, "until": end, "days": integer(rule.get("days"), "期限天数")}
            if definition not in rules:
                rules.append(definition)
            if params.get("assertedDeadline"):
                entry["asserted_deadline"] = day(params["assertedDeadline"], "文书期限")
        else:
            entry = {"kind": "objection", "case_number": text(obj(self.selected.get("caseDetails")).get("arbitrationNumber"), "仲裁案号"),
                     "submission": self.source(params.get("submission"), {"仲裁异议提交记录"}),
                     "hearing": self.source(params.get("hearing"), {"仲裁庭审记录"})}
        require(len(agreements) <= 20 and len(rules) <= 20, "仲裁配置超过引擎范围")
        # 同一文书的协议和规则目录可累积，原文检查项仍独立绑定。
        require(key not in existing.get("checks", {}), "同一原文已配置仲裁专项")
        self.profile["arbitration"] = {"approved": True, "snapshot": self.snapshot, "agreements": agreements, "rules": rules,
                                       "checks": {**existing.get("checks", {}), key: entry}}

    def applicability(self, specialty_id, check, item):
        issue = check["issue_id"]
        rule = obj(item.get("rule"))
        require(rule.get("approved") is True and rule.get("sourceReviewed") is True, "请确认已评审的规则、来源和版本")
        source_url = public_url(rule.get("sourceUrl"))
        refs = obj(item.get("factRefs"))
        start = self.fact(refs.get("start"), issue)
        end = self.fact(refs["end"], issue) if refs.get("end") else start
        first, last = day(rule.get("from"), "规则适用起日"), day(rule.get("until"), "规则适用截止日")
        require(first < last, "规则适用区间无效")
        def citation(raw):
            value = obj(raw)
            return {"law_id": text(value.get("lawId"), "法源标识"), "name": text(value.get("name"), "法规名称", 500),
                    "provision": text(value.get("provision"), "条款"), "version": text(value.get("version"), "法条版本"),
                    "mode": "quote", "text": text(value.get("text"), "法条原文", 4000)}
        window = {"from": first, "until": last, "citation": citation(rule.get("citation"))}
        if rule.get("versionByDate") is True:
            effective = day(window["citation"]["version"], "法条施行日期")
            require(effective <= first, "法条施行日期晚于规则起日")
            window["version_by_date"] = True
            window["source_url"] = source_url
        transition = obj(rule.get("transition"))
        if transition.get("enabled") is True:
            window["transition_authority"] = {**citation(transition), "event_date": day(transition.get("eventDate"), "过渡规则适用日期")}
        conditions = {}
        for field in ("conditions", "exceptions"):
            values = rows(rule.get(field, []), 50)
            conditions[field] = [{"fact_id": self.fact(obj(value).get("factRef"), issue), "equals": text(obj(value).get("equals"), "适用条件值", 500)} for value in values]
        rule_id = "rule-" + sha256(specialty_id.encode()).hexdigest()[:32]
        require(len(self.issues[issue].get("rule_ids", [])) < 5, "同一争点的规则配置超过引擎上限")
        self.profile.setdefault("applicability", {})[rule_id] = {"approved": True, "version": text(rule.get("version"), "已评审规则版本"),
            "snapshot_rule_version": self.snapshot["rule_version"], "start_fact": start, "end_fact": end, **conditions,
            "windows": [window]}
        self.issues[issue].setdefault("rule_ids", []).append(rule_id)
        self.rule_ids[specialty_id] = (issue, rule_id)

    def rule_for(self, value, issue):
        selected = self.rule_ids.get(text(value, "同争点内已批准的法律规则"))
        require(selected is not None and selected[0] == issue, "请先绑定同一争点的已评审法条适用规则")
        return selected[1]

    def argument(self, specialty_id, check, item):
        issue = check["issue_id"]
        params = obj(item.get("parameters"))
        rule_id = self.rule_for(params.get("ruleSpecialtyId"), issue)
        require("argument_id" not in self.issues[issue], "同一争点已绑定涵摄配置")
        elements, premises, used = [], [], set()
        for value in rows(params.get("elements"), 25):
            row = obj(value)
            element_id = text(row.get("id"), "要件标识")
            require(element_id not in used, "要件标识重复")
            used.add(element_id)
            fact_ids = self.fact_list(row.get("factRefs"), issue)
            _, analysis = self.check(row.get("analysisCheckId"), issue)
            element = {"id": element_id, "name": text(row.get("name"), "要件名称", 500), "burden": text(row.get("burden"), "举证责任"),
                       "standard": text(row.get("standard"), "证明标准", 500), "facts": fact_ids, "analysis_anchor": analysis["statement"]}
            review = obj(row.get("review"))
            if review.get("confirmed") is True:
                evidence_ids = [self.source(source)["evidence_id"] for source in rows(review.get("sources"))]
                dimensions = {field: review.get(field) for field in ("authenticity", "legality", "relevance", "probative_value")}
                require(bool(evidence_ids) and all(value in {"CONFIRMED", "DISPUTED", "UNVERIFIED"} for value in dimensions.values()), "请确认要件证据评审各维度")
                element["review"] = {"evidence_ids": list(dict.fromkeys(evidence_ids)), "standard_met": review.get("standardMet") is True, **dimensions}
            elements.append(element)
            for fact in fact_ids:
                if not any(node["id"] == fact for node in premises):
                    premises.append({"id": fact, "kind": "fact", "fact_id": fact, "requires": []})
        require(bool(elements), "请登记至少一个争点要件及其事实")
        effects = [text(value, "允许的法律效果") for value in rows(params.get("allowedEffects"), 15)]
        require(bool(effects), "请确认已评审规则允许的法律效果")
        argument_id = "argument-" + sha256(specialty_id.encode()).hexdigest()[:32]
        definition = {"approved": True, "snapshot_rule_version": self.snapshot["rule_version"], "rule_id": rule_id,
                      "elements": elements, "premises": premises, "allowed_effects": effects}
        for name in ("request", "conclusion"):
            boundary = obj(params.get(name))
            if boundary:
                _, anchor = self.check(boundary.get("checkId"), issue)
                subjects = [text(value, "请求或结论主体") for value in rows(boundary.get("subjects"))]
                effect = text(boundary.get("effect"), "请求或结论效果")
                require(subjects and all(value in anchor["statement"] for value in [*subjects, effect]), "请求及结论须在当前文书原文中定位")
                value = {"anchor": anchor["statement"], "subjects": subjects, "effect": effect}
                if boundary.get("amount"):
                    amount = text(boundary["amount"], "请求或结论金额", 32)
                    currency = text(boundary.get("currency"), "币种", 3)
                    require(re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", amount) and amount in anchor["statement"]
                            and re.fullmatch(r"[A-Z]{3}", currency), "请确认原文金额及三位币种代码")
                    value.update(amount=amount, currency=currency)
                if boundary.get("first") or boundary.get("last"):
                    first, last = day(boundary.get("first"), "期间起日"), day(boundary.get("last"), "期间截止日")
                    require(first <= last and first in anchor["statement"] and last in anchor["statement"], "请求期间须来自原文")
                    value.update(first=first, last=last)
                if name == "request":
                    value["kind"] = {"first_instance": "CLAIM", "second_instance": "APPEAL", "final_award": "ARBITRATION"}[self.stage]
                definition[name] = value
        if self.template in {"sale", "loan"}:
            definition["contract_kind"] = "sale_price" if self.template == "sale" else "loan_repayment"
            definition["contract_matter"] = text(params.get("matter"), "合同或借款事项")
        responses = []
        for value in rows(params.get("responses", [])):
            response = obj(value)
            _, anchor = self.check(response.get("checkId"), issue)
            kind = response.get("kind")
            require(kind in {"DEFENSE", "REJOINDER", "EXCEPTION"}, "请确认抗辩或反驳类型")
            row = {"id": response["checkId"], "kind": kind, "anchor": anchor["statement"]}
            if response.get("responseCheckId"):
                _, reply = self.check(response["responseCheckId"], issue)
                row["response_anchor"] = reply["statement"]
            if response.get("factRefs"):
                row["facts"] = self.fact_list(response["factRefs"], issue)
            responses.append(row)
        require(len({row["id"] for row in responses}) == len(responses), "抗辩检查项重复")
        if responses:
            definition["responses"] = responses
        self.profile.setdefault("structured_arguments", {})[argument_id] = definition
        self.issues[issue]["argument_id"] = argument_id

    def comparison(self, check, item):
        issue = check["issue_id"]
        params = obj(item.get("comparison"))
        rule_id = self.rule_for(params.get("ruleSpecialtyId"), issue)
        facts = self.fact_list(params.get("factRefs"), issue)
        require(issue not in self.profile.get("comparisons", {}), "同一争点已绑定类案研究配置")
        case = self.upstream["case"]
        private = {identity(optional(case.get(key))) for key in PARTIES if optional(case.get(key))}
        private.update(known_case_numbers(self.selected))
        for key in ("caseNumber", "originalNumber", "arbitrationNumber"):
            private.update(identity(row["value"]) for row in self.case_candidates.get(key, []) if row.get("blockId") and row.get("value"))
        for row in self.case_candidates.get("parties", []):
            private.update(identity(value) for value in [row.get("name"), *row.get("aliases", [])] if isinstance(value, str) and value)
        for row in obj(self.selected.get("caseDetails")).get("parties", []):
            row = obj(row)
            private.update(identity(value) for value in [optional(row.get("name")), *[optional(alias) for alias in row.get("aliases", []) if isinstance(alias, str)]] if value)
        for row in self.upstream["materials"]:
            private.update(identity(number) for number in row.get("numbers", []))
            account = optional(obj(self.materials.get(row["id"])).get("account"))
            if account:
                private.add(identity(account))
        queries = {direction: text(params.get(direction), "公开正反检索词", 300) for direction in ("supporting", "adverse")}
        for query in queries.values():
            require(not any(value and value in identity(query) for value in private) and not re.search(r"\d{11,}", query), "公开查询词含有本案身份或账户信息，请修正")
        plan = {"rule_id": rule_id, "facts": facts, "scope_label": text(params.get("scope"), "公开检索范围", 256), "public_queries": queries}
        if params.get("question"):
            plan["legal_question"] = text(params["question"], "比较法律问题", 500)
        annotations = {}
        for raw in rows(params.get("annotations", []), 30):
            row = obj(raw)
            number = identity(text(row.get("number"), "外部案例案号"))
            require(number not in private and re.fullmatch(r"\([0-9]{4}\)[\u3400-\u9fff0-9]{2,22}[0-9]+号", number), "请确认外部案例案号，不能使用本案或原审案号")
            kind, direction = row.get("kind"), row.get("direction")
            require(kind in {"GUIDING_CASE", "GAZETTE_CASE", "TYPICAL_CASE", "SUPREME_EFFECTIVE", "SUPERIOR_OR_OWN", "PEER", "LOWER", "OTHER"}
                    and direction in {"supporting", "adverse"}, "请确认案例类型及比较方向")
            require(bool(plan.get("legal_question")) and number not in annotations, "请确认比较法律问题，外部案例案号不得重复")
            excerpt = text(row.get("decisionQuote"), "裁判理由摘录", 4000)
            comparison_facts = {}
            for reference, value in obj(row.get("facts")).items():
                fact = self.fact(json.loads(reference), issue)
                raw_value = optional(value)
                if raw_value:
                    require(fact in facts and identity(raw_value) in identity(excerpt), "类案事实须来自对应裁判理由摘录")
                    comparison_facts[fact] = raw_value
            annotation = {"court": text(row.get("court"), "裁判法院", 256), "version": text(row.get("version"), "公开裁判版本"),
                          "kind": kind, "direction": direction, "legal_question": plan["legal_question"], "decision_quote": excerpt,
                          "facts": comparison_facts, "limitations": [text(value, "比较限制") for value in rows(row.get("limitations", []), 50)]}
            if kind == "GUIDING_CASE" and row.get("guidingCurrent") is True:
                annotation["guiding_status"] = "CURRENT"
            annotations[number] = annotation
        self.profile.setdefault("comparisons", {})[issue] = plan
        self.issues[issue]["case_search"] = True
        for number, annotation in annotations.items():
            self.profile.setdefault("case_annotations", {}).setdefault(number, {"issues": {}})["issues"][issue] = annotation
        if self.online and params.get("authorized") is True:
            if params.get("reviewDetails") is True:
                plan["review_details"] = True
            current = self.profile["legal_egress"].setdefault("issue_case_search", [])
            if issue not in current:
                current.append(issue)
        else:
            self.profile["legal_egress"]["issue_case_search"] = [value for value in self.profile["legal_egress"].get("issue_case_search", []) if value != issue]
            raise MissingInput("待授权本争点的公开类案查询")

    def compile(self, statuses):
        choices = obj(self.selected.get("specialties"))
        available = {row["kind"]: row for row in SPECIALTY_OPTIONS}
        ordered = sorted(choices.items(), key=lambda pair: {"rule_applicability": 0, "structured_argument": 2, "case_comparison": 3}.get(optional(obj(pair[1]).get("kind")), 1))
        for specialty_id, item in ordered[:200]:
            item = obj(item)
            kind = optional(item.get("kind"))
            status = {"id": specialty_id, "kind": kind, "label": available.get(kind, {}).get("label", "未识别专项"),
                      "checkId": optional(item.get("checkId"), 160), "state": "NOT_REQUESTED"}
            statuses.append(status)
            if item.get("requested") is not True:
                continue
            categories = self.profile.get("review_categories", ("facts", "amounts", "legal"))
            category = ("amounts" if kind in CALCULATIONS or kind in {"arbitration_period", "arbitration_objection"}
                        else "legal" if kind in {"rule_applicability", "structured_argument", "case_comparison"} else "facts")
            if category not in categories:
                continue
            if obj(self.selected.get("caseDetails")).get("documentPurpose") in {"historical", "opponent"}:
                status.update(state="NEEDS_APPROVAL", reason="当前文书仅作专项对照")
                continue
            if item.get("approved") is not True:
                status.update(state="NEEDS_APPROVAL", reason="请确认该专项及其数据来源")
                continue
            try:
                text(specialty_id, "专项目标标识")
                option = available.get(kind)
                require(option and option.get("stage", self.stage) == self.stage and option.get("template", self.template) == self.template,
                        "该专项不属于当前案由模板或程序阶段")
                key, check = self.check(item.get("checkId"))
                if kind in CALCULATIONS:
                    self.calculation(specialty_id, key, check, item)
                elif kind == "appeal_comparison":
                    self.appeal(key, check, item)
                elif kind.startswith("arbitration_"):
                    self.arbitration(key, check, item)
                elif kind == "rule_applicability":
                    self.applicability(specialty_id, check, item)
                elif kind == "structured_argument":
                    self.argument(specialty_id, check, item)
                elif kind == "case_comparison":
                    self.comparison(check, item)
            except (MissingInput, TypeError, KeyError, ValueError) as error:
                status.update(state="NEEDS_INPUT", reason=str(error) if isinstance(error, MissingInput) else "专项数据格式无效，请重新确认")
            else:
                status["state"] = "BOUND"
                if kind == "rule_applicability":
                    status["ruleId"] = self.rule_ids[specialty_id][1]
                if kind == "structured_argument":
                    status["argumentId"] = self.issues[check["issue_id"]]["argument_id"]
