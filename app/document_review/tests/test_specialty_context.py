import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from document_review.association import get_json, indexed_evidence, source_catalog
from document_review.context_candidates import case_details, material_metadata, fact_candidates, specialty_candidates
from document_review.upstream import profile_for
from test_case_rules import RuleFixture


class DynamicSpecialtyTests(unittest.TestCase):
    def test_evidence_documents_and_inline_case_number(self):
        from document_review.upstream import document_candidates

        for title in ("证据清单", "质证意见"):
            text = "案号：（2026）京0101民初42号    案由：买卖合同纠纷"
            report = {"blocks": [{"id": "b", "text": text, "kind": "metadata", "limitations": []}]}
            result = document_candidates(report, {}, decomposition={"regions": [{"name": title}]})
            self.assertEqual(result["documentType"], title)
            row = result["caseDetailsCandidates"]["caseNumber"][0]
            self.assertEqual(row["value"], "（2026）京0101民初42号")
            self.assertIn(row["value"], row["quote"])

    def compile_calculations(self, fixture, lines, sources, assignments, *, case, stage, template, inputs, configurations):
        folder = fixture.work / "associated"
        plan, catalog = get_json(folder / "review-plan.json"), get_json(folder / "case.catalog.json")
        # 模拟桌面已选来源。小样本检索未必将全部原件放入首轮候选。
        index = fixture.work / "index.sqlite"
        scope, documents = source_catalog(index)
        missing = set(fixture.evidence_ids.values()) - {row["evidence_id"] for row in catalog["initial_evidence"]}
        recovered = indexed_evidence(index, scope, documents, missing, len(missing))
        catalog["initial_evidence"].extend(recovered.values())
        indexed = {row["statement"]: row for row in plan["candidates"]}
        ids = [indexed[line]["candidate_id"] for line in lines]
        materials = {key: {"kind": value[0], "matter": "S1"} for key, value in sources.items()}
        checks = {ids[i]: {"approved": True, "anchors": indexed[line]["anchors"], "issue": "专项争点", "matter": "S1",
                            "kinds": [materials[assignments[i]]["kind"]], "evidenceId": fixture.evidence_ids[assignments[i]]}
                  for i, line in enumerate(lines)}
        for _, (i, field, value) in inputs.items():
            checks[ids[i]].setdefault("facts", {})[field] = value
        refs = {slot: {"checkId": ids[i], "field": field} for slot, (i, field, _) in inputs.items()}
        specialties = {kind: {"kind": kind, "requested": True, "approved": True, "checkId": ids[target], "factRefs": refs,
                              "requiredCheckIds": [ids[i] for i in required], "rule": rule}
                       for kind, target, required, rule in configurations}
        upstream = {"case": case, "stage": stage, "materials": [], "confirmed": {"template": template, "materials": materials, "checks": checks, "specialties": specialties}}
        statuses = []
        fixture.profile = profile_for(upstream, fixture.snapshot, {"checks": plan["candidates"], "materials": [], "caseNumbers": []}, plan, catalog, online=False, specialty_status=statuses)
        self.assertTrue(all(row["state"] == "BOUND" for row in statuses), statuses)

    def test_page_loan_configuration_executes_principal_and_interest(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        header = "借款编号：S1\n借款人：甲\n币种：CNY\n"
        sources = {"contract": ("借款合同", header + "合同本金：100000.00\n年利率：12%"),
                   "ledger": ("放款及还款流水", header + "覆盖起日：2025-01-01\n覆盖截止日：2025-03-01\n流水明细：\nD1|放款|2025-01-01|100000.00\nP1|归还本金|2025-02-01|20000.00")}
        lines = ["借款编号：S1", "借款人：甲", "计息截止日：2025-03-01", "利息合计：1755.62元", "合同本金：100000.00", "本金流水P1。", "借款本金余额：80000元"]
        assignments = ["contract", "contract", "ledger", "contract", "contract", "ledger", "contract"]
        fixture = RuleFixture(root, lines, sources, assignments)
        rule = {"approved": True, "template": "simple_interest_actual_days", "dayBasis": 365, "rounding": "HALF_UP", "currency": "CNY"}
        self.compile_calculations(fixture, lines, sources, assignments, case={"type": "民间借贷纠纷"}, stage="first_instance", template="loan",
            inputs={"number": (0, "identifier", "S1"), "borrower": (1, "subject", "甲"), "cutoff": (2, "date", "2025-03-01")},
            configurations=[("loan_interest", 3, [0, 1, 2, 4, 5], rule), ("loan_balance", 6, [0, 1, 2, 4, 5], rule)])
        calculations = {row["calculation_id"]: row for row in fixture.run()["case_review"]["calculations"]}
        self.assertEqual(calculations["loan_balance"]["calculated"], "80000.00")
        self.assertEqual(calculations["loan_interest"]["calculated"], "1755.62")

    def test_page_appeal_rule_and_calendar_execute_deadline(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        number = "（2025）沪0101民初100号"
        sources = {"decision": ("民事判决书", f"案号：{number}\n裁判类型：民事判决书\n可上诉：是\n判决如下：甲偿还借款。"),
                   "receipt": ("送达回证", f"案号：{number}\n受送达人：甲\n送达文书：民事判决书\n送达方式：直接送达\n签收状态：已签收\n送达日期：2025-05-16")}
        lines = [f"原审案号：{number}", "上诉人：甲", "上诉期限：2025-06-03", "裁判类型：民事判决书", "送达日期：2025-05-16"]
        assignments = ["decision", "receipt", "decision", "decision", "receipt"]
        fixture = RuleFixture(root, lines, sources, assignments, procedure={"track": "litigation", "stage": "second_instance"})
        rule = {"approved": True, "ordinaryDomestic": True, "sourceReviewed": True, "calendarReviewed": True, "ruleId": "fixture-appeal", "sourceUrl": "https://example.invalid/law",
                "effectiveFrom": "2024-01-01", "effectiveUntil": "2025-12-31", "judgmentDays": 15, "rulingDays": 10,
                "calendarVersion": "fixture", "calendarFrom": "2025-05-31", "calendarUntil": "2025-06-06", "closedDates": ["2025-05-31", "2025-06-01", "2025-06-02"]}
        self.compile_calculations(fixture, lines, sources, assignments, case={"type": "其他纠纷", "document_type": "上诉状"}, stage="second_instance", template="generic",
            inputs={"case_number": (0, "case_number", number), "appellant": (1, "subject", "甲")}, configurations=[("appeal_deadline", 2, [0, 1, 3, 4], rule)])
        answer, = fixture.run()["case_review"]["calculations"]
        self.assertEqual(answer["status"], "SUPPORTED")
        self.assertEqual(answer["calculated"], "2025-06-03")

    def test_candidates_keep_original_values_and_do_not_approve(self):
        result = material_metadata({"id": "m", "parseRevision": 2, "regions": [{"id": "r1", "locator": {"page": 3},
                    "text": "证据编号：3\n买方：合成甲\n证明目的：交付\n覆盖起日：2025-01-01"}]})
        self.assertEqual(result["evidenceNo"][0], {"value": "3", "quote": "证据编号：3", "materialId": "m", "materialName": None, "parseRevision": 2,
                                                  "regionId": "r1", "locator": {"page": 3}})
        report = {"blocks": [{"id": "b", "text": "原审案号：（2025）京0101民初1号\n上诉人：合成甲"}]}
        details = case_details(report, [{"metadataCandidates": result}])
        self.assertEqual(details["originalNumber"][0]["value"], "（2025）京0101民初1号")
        self.assertEqual(details["parties"][0]["role"], "上诉人")
        self.assertEqual(details["parties"][1]["materialId"], "m")
        self.assertEqual(fact_candidates("买方：合成甲", {})["subject"], ["合成甲"])
        checks = [{"candidate_id": "x", "statement": "货款余额：10元"}]
        self.assertEqual(specialty_candidates(checks, "first_instance", "sale")[0]["kind"], "sale_balance")
        self.assertFalse(specialty_candidates(checks, "first_instance", "generic"))
        request = [{"candidate_id": "q", "statement": "请求被告返还货款", "claim": {"element_type": "E-CLAIM"}}]
        self.assertEqual({row["kind"] for row in specialty_candidates(request, "first_instance", "generic")},
                         {"rule_applicability", "structured_argument", "case_comparison"})

    def test_page_confirmation_generates_and_executes_cross_fragment_sale_calculation(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        header = "买卖合同编号：S1\n买方：甲\n币种：CNY\n"
        contract = header + "账期起日：2025-01-01\n到期货款核定截止日：2025-03-01\n已到期货款：100.00"
        ledger = header + "覆盖起日：2025-01-01\n覆盖截止日：2025-03-01\n分配明细：\nP1|支付货款|2025-02-01|40.00"
        lines = ["买卖合同编号：S1", "买方：甲", "核算截止日：2025-03-01", "货款余额：70元", "已到期货款：100.00", "已分配付款40元。"]
        fixture = RuleFixture(root, lines, {"contract": ("买卖合同", contract), "ledger": ("货款分配流水", ledger)},
                              ["contract", "contract", "contract", "contract", "contract", "ledger"])
        associated = fixture.work / "associated"
        plan = get_json(associated / "review-plan.json")
        catalog = get_json(associated / "case.catalog.json")
        candidates = {"checks": plan["candidates"], "materials": [], "caseNumbers": []}
        by_text = {row["statement"]: row for row in plan["candidates"]}
        ids = [by_text[line]["candidate_id"] for line in lines]
        materials = {"contract": {"kind": "买卖合同", "matter": "S1"}, "ledger": {"kind": "货款分配流水", "matter": "S1"}}
        values = [("identifier", "S1"), ("subject", "甲"), ("date", "2025-03-01")]
        checks = {}
        for i, line in enumerate(lines):
            material = "ledger" if i == 5 else "contract"
            checks[ids[i]] = {"approved": True, "anchors": by_text[line]["anchors"], "issue": "货款余额", "matter": "S1",
                              "kinds": [materials[material]["kind"]], "evidenceId": fixture.evidence_ids[material]}
            if i < 3:
                checks[ids[i]]["facts"] = dict([values[i]])
        specialty = {"kind": "sale_balance", "requested": True, "approved": True, "checkId": ids[3],
                     "requiredCheckIds": [ids[i] for i in (0, 1, 2, 4, 5)],
                     "factRefs": {slot: {"checkId": ids[i], "field": values[i][0]} for i, slot in enumerate(("number", "buyer", "cutoff"))},
                     "rule": {"approved": True, "template": "due_less_allocated_payments", "currency": "CNY"}}
        upstream = {"case": {"type": "买卖合同纠纷"}, "stage": "first_instance", "materials": [],
                    "confirmed": {"template": "sale", "materials": materials, "checks": checks, "specialties": {"sale": specialty}}}
        statuses = []
        fixture.profile = profile_for(upstream, fixture.snapshot, candidates, plan, catalog, online=False, specialty_status=statuses)
        self.assertEqual(statuses[0]["state"], "BOUND")
        self.assertEqual(fixture.profile["case_calculations"]["checks"]["sale"]["input_facts"]["buyer"], ids[1] + ".subject")
        receipt = fixture.run("dynamic-sale.json")
        calculation, = receipt["case_review"]["calculations"]
        self.assertEqual(calculation["status"], "CONTRADICTED", calculation)
        self.assertEqual(calculation["calculated"], "60.00")
        # Removing the rule approval leaves the ordinary checks available, but no calculation.
        specialty["rule"]["approved"] = False
        statuses = []
        pending = profile_for(upstream, fixture.snapshot, candidates, plan, catalog, online=False, specialty_status=statuses)
        self.assertEqual(statuses[0]["state"], "NEEDS_INPUT")
        self.assertNotIn("case_calculations", pending)
        self.assertEqual(len(pending["direction_review"]["checks"]), 6)

    def test_procedure_and_legal_configuration_are_grounded_and_independently_authorized(self):
        number = "（2025）京0101民初1号"
        statement = "原审判决支付货款100元。"
        date_text = "送达日期：2025-03-01"
        plans = [{"candidate_id": key, "fragment_id": key, "statement": value, "anchors": [{"start": i*50, "end": i*50+len(value), "quote": value}]}
                 for i, (key, value) in enumerate([("target", statement), ("date", date_text)])]
        materials = {"judgment": {"kind": "民事判决书", "ownCase": True}}
        check_inputs = {row["candidate_id"]: {"approved": True, "anchors": row["anchors"], "issue": "原审争点", "kinds": ["民事判决书"], "evidenceId": "e1"} for row in plans}
        check_inputs["date"]["facts"] = {"date": "2025-03-01"}
        source = {"evidenceId": "e1", "quote": "判决如下：支付货款100元。"}
        date_ref = {"checkId": "date", "field": "date"}
        common = {"requested": True, "approved": True, "checkId": "target"}
        specialties = {
            "appeal": {**common, "kind": "appeal_comparison", "parameters": {"original": source, "items": [{"id": "p1", "matter": "货款", "quote": "支付货款100元。", "values": {"amount": "100"}}], "complete": True, "targets": ["p1"], "values": {"amount": "100"}}},
            "rule": {**common, "kind": "rule_applicability", "factRefs": {"start": date_ref}, "rule": {"approved": True, "sourceReviewed": True, "sourceUrl": "https://example.invalid/rule", "version": "test-v1", "from": "2025-01-01", "until": "2026-01-01", "citation": {"lawId": "mock-law", "name": "合成测试规则", "provision": "第一条", "version": "test-v1", "text": "合成规则原文"}}},
            "argument": {**common, "kind": "structured_argument", "parameters": {"ruleSpecialtyId": "rule", "allowedEffects": ["支付"], "elements": [{"id": "test-element", "name": "合成要件", "burden": "甲", "standard": "待确认", "analysisCheckId": "target", "factRefs": [date_ref]}]}},
            "comparison": {**common, "kind": "case_comparison", "comparison": {"ruleSpecialtyId": "rule", "factRefs": [date_ref], "scope": "公开裁判", "question": "货款争议", "supporting": "货款支付", "adverse": "货款抗辩", "authorized": True}},
        }
        upstream = {"stage": "second_instance", "case": {"type": "其他纠纷", "plaintiff": "合成甲", "defendant": "合成乙"}, "materials": [],
                    "confirmed": {"template": "generic", "caseDetails": {"originalNumber": number}, "materials": materials, "checks": check_inputs,
                                  "legal": {"externalCases": [number], "statutes": True}, "specialties": specialties}}
        candidates = {"checks": plans, "materials": [], "caseNumbers": [number]}
        catalog = {"initial_evidence": [{"evidence_id": "e1", "document_id": "judgment", "text": f"案号：{number}\n判决如下：支付货款100元。"},
                                       {"evidence_id": "e2", "document_id": "correction", "text": f"原审案号：{number}\n补正如下：支付货款90元。"}]}
        materials["correction"] = {"kind": "补正裁定书"}
        specialties["appeal"]["parameters"]["correction"] = {"enabled": True, "source": {"evidenceId": "e2", "quote": "补正如下：支付货款90元。"},
            "items": [{"id": "p1", "quote": "支付货款90元。", "values": {"amount": "90"}}], "complete": True}
        specialties["rule"]["rule"]["transition"] = {"enabled": True, "lawId": "transition", "name": "合成过渡规则", "provision": "第一条", "version": "v1", "text": "过渡规则", "eventDate": "2025-03-01"}
        snapshot = {"rule_version": "test"}
        statuses = []
        profile = profile_for(upstream, snapshot, candidates, {"candidates": plans}, catalog, online=True, specialty_status=statuses)
        self.assertTrue(all(row["state"] == "BOUND" for row in statuses), statuses)
        self.assertIn("appeal_comparison", profile)
        self.assertEqual(profile["appeal_comparison"]["decision"]["correction"]["items"][0]["id"], "p1")
        self.assertIn("applicability", profile)
        self.assertEqual(next(iter(profile["applicability"].values()))["windows"][0]["transition_authority"]["event_date"], "2025-03-01")
        self.assertIn("structured_arguments", profile)
        self.assertIn("comparisons", profile)
        self.assertEqual(profile["legal_egress"]["external_case_numbers"], [])
        self.assertTrue(profile["legal_egress"]["issue_case_search"])
        specialties["comparison"]["comparison"]["supporting"] = number
        statuses = []
        blocked = profile_for(upstream, snapshot, candidates, {"candidates": plans}, catalog, online=True, specialty_status=statuses)
        self.assertNotIn("comparisons", blocked)
        self.assertFalse(blocked["legal_egress"].get("issue_case_search"))
        self.assertEqual(next(row for row in statuses if row["id"] == "comparison")["state"], "NEEDS_INPUT")
        specialties["comparison"]["comparison"]["supporting"] = "货款支付"
        offline = profile_for(upstream, snapshot, candidates, {"candidates": plans}, catalog, online=False)
        self.assertFalse(offline["legal_egress"]["issue_case_search"])
        upstream["confirmed"]["caseDetails"]["documentPurpose"] = "historical"
        statuses = []
        reference = profile_for(upstream, snapshot, candidates, {"candidates": plans}, catalog, online=True, specialty_status=statuses)
        self.assertNotIn("appeal_comparison", reference)
        self.assertTrue(all(row["state"] == "NEEDS_APPROVAL" for row in statuses))

    def test_arbitration_compiler_preserves_agreement_and_isolated_rule_sources(self):
        institution, docket = "合成仲裁委员会", "合成仲裁2026-01"
        statements = {"claim": f"合成甲与合成乙就设备买卖向{institution}提出仲裁请求。", "period": "答辩期限：2026-04-16", "objection": "仲裁异议在首次开庭前提交。"}
        plan = [{"candidate_id": key, "fragment_id": key, "statement": value, "anchors": [{"quote": value}]} for key, value in statements.items()]
        materials = {key: {"kind": kind} for key, kind in {"agreement": "仲裁协议", "notice": "仲裁答辩通知书", "submission": "仲裁异议提交记录", "hearing": "仲裁庭审记录"}.items()}
        texts = {"agreement": f"合成甲、合成乙、设备买卖、{institution}", "notice": f"仲裁案号：{docket}\n送达日期：2026-04-01", "submission": "提交日期：2026-04-01", "hearing": "首次开庭日期：2026-04-02", "rule": "答辩期限：自通知送达次日起15日（自然日，节假日不顺延）。"}
        refs = {key: {"evidenceId": key, "quote": value} for key, value in texts.items()}
        checks = {row["candidate_id"]: {"approved": True, "anchors": row["anchors"], "issue": "仲裁争点", "kinds": ["仲裁协议"]} for row in plan}
        common = {"requested": True, "approved": True}
        specialties = {
            "claim": {**common, "kind": "arbitration_claim", "checkId": "claim", "parameters": {"institution": institution, "parties": ["合成甲", "合成乙"], "matter": "设备买卖", "agreements": [{"id": "agreement", "source": refs["agreement"], "institution": institution, "parties": ["合成甲", "合成乙"], "matters": ["设备买卖"]}]}},
            "period": {**common, "kind": "arbitration_period", "checkId": "period", "parameters": {"notice": refs["notice"], "institution": institution, "recipient": "合成乙", "period": "答辩期限", "assertedDeadline": "2026-04-16"}, "rule": {"approved": True, "source": refs["rule"], "version": "fixture", "from": "2026-04-01", "until": "2027-01-01", "days": 15}},
            "objection": {**common, "kind": "arbitration_objection", "checkId": "objection", "parameters": {"submission": refs["submission"], "hearing": refs["hearing"]}},
        }
        catalog = {"initial_evidence": [{"evidence_id": key, "document_id": key, "text": texts[key]} for key in materials]}
        upstream = {"case": {"type": "其他纠纷"}, "stage": "final_award", "materials": [],
                    "procedureSources": [{"evidence_id": "rule", "kind": "机构仲裁规则", "text": texts["rule"]}],
                    "confirmed": {"template": "generic", "caseDetails": {"arbitrationNumber": docket}, "materials": materials, "checks": checks, "specialties": specialties}}
        candidates = {"checks": plan, "materials": [], "caseNumbers": []}
        statuses = []
        profile = profile_for(upstream, {"rule_version": "test"}, candidates, {"candidates": plan}, catalog, online=False, specialty_status=statuses)
        self.assertTrue(all(row["state"] == "BOUND" for row in statuses), statuses)
        arbitration = profile["arbitration"]
        self.assertEqual(arbitration["rules"][0]["source"]["evidence_id"], "rule")
        self.assertEqual(arbitration["checks"]["period"]["case_number"], docket)
        self.assertEqual(arbitration["checks"]["objection"]["submission"]["evidence_id"], "submission")
        upstream["procedureSources"] = []
        statuses = []
        pending = profile_for(upstream, {"rule_version": "test"}, candidates, {"candidates": plan}, catalog, online=False, specialty_status=statuses)
        self.assertEqual(next(row for row in statuses if row["id"] == "period")["state"], "NEEDS_INPUT")
        self.assertEqual(set(pending["arbitration"]["checks"]), {"claim", "objection"})


if __name__ == "__main__":
    unittest.main()
