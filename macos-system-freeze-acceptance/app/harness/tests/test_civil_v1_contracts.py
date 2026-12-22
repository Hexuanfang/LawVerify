from dataclasses import replace
import unittest

import test_service as fixtures
from test_civil_v1_first_instance import GOLD
import test_loan_interest as loan_fixture
from test_verify_direction_applicability import HistoricalSource, law_rule
from test_verify_direction_context import base, http, profile_for, unit


class ContractRulesTests(unittest.TestCase):
    def test_sale_balance_requires_allocated_coverage_and_reports_differences(self):
        fixture = loan_fixture.LoanInterestTests()
        fixture.setUp()
        gold = GOLD["contracts"]["sale"]
        identifier, buyer = gold["contract"], gold["buyer"]
        document = f"买卖合同编号：{identifier}\n买方：{buyer}\n核算截止日：2025-03-01\n"
        header = f"买卖合同编号：{identifier}\n买方：{buyer}\n币种：{gold['currency']}\n"
        fixture.register("contract", "买卖合同", header + "账期起日：2025-01-01\n"
                         f"到期货款核定截止日：2025-03-01\n已到期货款：{gold['due_amount']}")
        ledger = (header + "覆盖起日：2025-01-01\n覆盖截止日：2025-03-03\n"
                  f"分配明细：\nA|支付货款|2025-03-01|{gold['allocated']}\nB|支付货款|2025-03-02|1000.00")
        fixture.register("payments", "货款分配流水", ledger)
        fixture.register("short", "货款分配流水", ledger.replace("覆盖起日：2025-01-01", "覆盖起日：2025-02-01"))
        fixture.register("wrong", "货款分配流水", ledger.replace(identifier, "另一合同"))
        fixture.register("unallocated", "货款分配流水", ledger.replace("支付货款", "收款", 1))
        fixture.profile["sale_balance"] = {"approved": True, "rule_id": "sale-fixture", "version": "v1",
            "snapshot_rule_version": fixture.authority.snapshot.rule_version, "method": "due_less_allocated_payments",
            "currency": "CNY"}
        scenarios = [
            (gold["balance"], ("contract", "payments"), "SUPPORTED"),
            ("86000.00", ("contract", "payments"), "CONTRADICTED"),
            (gold["balance"], ("contract", "wrong"), "INDETERMINATE"),
            (gold["balance"], ("contract", "short"), "INDETERMINATE"),
            (gold["balance"], ("contract", "unallocated"), "INDETERMINATE"),
        ]
        for amount, evidence, expected in scenarios:
            with self.subTest(amount=amount, evidence=evidence):
                text = f"货款余额：{amount}元"
                fixture.authority = replace(fixture.authority, text=document + text)
                claim, = fixture.invoke(text, evidence)["evidence"]["claims"]
                self.assertEqual(claim["verdict"], expected)
                if expected == "INDETERMINATE":
                    self.assertTrue(claim["missing"])
                    self.assertNotIn("差额", claim["reason"])
                else:
                    self.assertIn(f"余额 {gold['balance']} 元", claim["reason"])
                    self.assertEqual([row["evidence_id"] for row in claim["references"]], ["contract", "payments"])
                    self.assertIn("差额（复算减文书）" + ("0.00" if expected == "SUPPORTED" else "-1000.00"), claim["reason"])
        text = f"货款余额：{gold['balance']}元"
        fixture.authority = replace(fixture.authority, text=document + text)
        items = fixture.invoke(text, ("contract", "payments"), batch_item={"fragment_id": "same-sale",
            "fragment": text, "initial_evidence": [{"evidence_id": "contract"}, {"evidence_id": "payments"}]})["items"]
        self.assertEqual([item["evidence"]["claims"][0]["verdict"] for item in items], ["SUPPORTED", "SUPPORTED"])

    def test_loan_principal_balance_includes_cutoff_day_and_reuses_approved_principal_ledger(self):
        fixture = loan_fixture.LoanInterestTests()
        fixture.setUp()
        gold = GOLD["contracts"]["loan"]
        header = f"借款编号：{gold['contract']}\n借款人：{gold['borrower']}\n币种：{gold['currency']}\n"
        fixture.register("contract", "借款合同", header + f"合同本金：{gold['principal']}")
        ledger = (header + "覆盖起日：2025-01-01\n覆盖截止日：2025-02-02\n流水明细：\n"
                  f"D1|放款|2025-01-01|{gold['principal']}\nP1|归还本金|2025-02-01|{gold['repayment']}\n"
                  "P2|归还本金|2025-02-02|1000.00")
        fixture.register("ledger", "放款及还款流水", ledger)
        fragment = f"借款本金余额：{gold['balance']}元"
        fixture.authority = replace(fixture.authority, text=header + f"余额截止日：2025-02-01\n{fragment}")
        claim, = fixture.invoke(fragment, ("contract", "ledger"))["evidence"]["claims"]
        self.assertEqual(claim["verdict"], "SUPPORTED")
        self.assertIn(f"累计冲减本金 {gold['repayment']} 元，本金余额 {gold['balance']} 元", claim["reason"])
        self.assertEqual([ref["evidence_id"] for ref in claim["references"]], ["contract", "ledger"])
        missing, = fixture.invoke(fragment, ("contract",))["evidence"]["claims"]
        self.assertEqual(missing["verdict"], "INDETERMINATE")
        self.assertNotIn("累计冲减本金", missing["reason"])

    def reasoning(self, kind, slots, *, absent=None, interest=False, outside=False, other_matter=None):
        fixture = loan_fixture.LoanInterestTests()
        fixture.setUp()
        claim = "请求合成甲返还100元利息。" if interest else "请求合成甲返还100元。"
        conclusion = "结论合成甲和合成乙返还120元。" if outside else "结论合成甲返还100元。"
        defense = "合成甲抗辩已部分付款。"
        response = "原告承认其中一笔付款，其他待核。"
        rows = [(key, category, f"字段{index}：{'2020-12-30' if index == 0 else '值' + str(index)}")
                for index, (key, category) in enumerate(slots)]
        fragment = "\n".join(quote for _, _, quote in rows)
        analyses = {key: f"要件说明：{key}已逐项核查。" for key, _, _ in rows}
        fixture.authority = replace(fixture.authority, text="\n".join(
            [claim, conclusion, defense, response, *analyses.values(), fragment]))
        for key, category, quote in rows:
            fixture.register(key, category, quote)
        authority = fixture.authority
        fixture.authority = replace(authority, materials={**authority.materials,
            **{key: replace(authority.materials[key], matter="另一合同" if key == other_matter else "本合同")
               for key, _, _ in rows}})
        checks = {key: unit(fixture.authority, quote, issue="contract", kind=category, evidence_id=key)
                  for key, category, quote in rows}
        first = rows[0][0]
        profile = profile_for(fixture.authority, checks, {"contract": {
            "title": "合同争点", "rule_ids": ["rule"], "fact_ids": list(checks), "argument_id": "arg",
        }}) | {"facts": {key: {"check_id": key, "anchor_quote": quote, "value": quote.split("：")[1]}
                         for key, _, quote in rows}, "applicability": {"rule": law_rule(fixture.authority, first)},
               "legal_egress": {"statutes": True}}
        profile["structured_arguments"] = {"arg": {
            "approved": True, "contract_kind": kind, "contract_matter": "本合同",
            "snapshot_rule_version": fixture.authority.snapshot.rule_version,
            "rule_id": "rule", "allowed_effects": ["返还"],
            "premises": [{"id": "basis", "kind": "rule", "requires": []}],
            "elements": [{"id": key, "name": key, "burden": "主张方", "standard": "案卷证明",
                          "facts": [key], "analysis_anchor": analyses[key],
                          "review": {"evidence_ids": [key], "standard_met": True, "authenticity": "CONFIRMED",
                                     "legality": "CONFIRMED", "relevance": "CONFIRMED", "probative_value": "CONFIRMED"}}
                         for key in checks if key != absent],
            "request": {"kind": "CLAIM", "subjects": ["合成甲"], "effect": "返还", "amount": "100", "currency": "CNY",
                        "anchor": claim},
            "conclusion": {"subjects": ["合成甲", "合成乙"] if outside else ["合成甲"], "effect": "返还",
                           "amount": "120" if outside else "100", "currency": "CNY", "anchor": conclusion},
            "responses": [{"id": "partial", "kind": "DEFENSE", "anchor": defense, "response_anchor": response}],
        }}
        request = base(fixture.fixture, fragment=fragment, review_check_ids=list(checks),
                       initial_evidence=[{"evidence_id": key} for key in checks])
        status, body = http(fixture.fixture, fixture.authority, request, profile, settings=fixture.settings,
                            legal_sources=HistoricalSource(), model=fixtures.Model())
        self.assertEqual(status, 200, body)
        return body["review"]["issues"][0]["reasoning"]

    def test_s6_01_sale_elements_and_mismatched_source_leave_separate_gaps(self):
        full = [("agreement", "买卖合同"), ("delivery", "签收单"),
                ("payment_due", "对账单"), ("settlement", "付款流水")]
        ready = self.reasoning("sale_price", full)
        self.assertEqual(ready["status"], "COMPLETE")
        wrong = self.reasoning("sale_price", full, other_matter="delivery")
        self.assertIn("CONTRACT_ELEMENT_SOURCE_REQUIRED", wrong["elements"][1]["reasons"])
        rows = [("agreement", "买卖合同"), ("delivery", "银行回单"), ("settlement", "付款流水")]
        findings = self.reasoning("sale_price", rows)
        elements = {row["element_id"]: row for row in findings["elements"]}
        self.assertEqual(elements["agreement"]["status"], "ELEMENT_ESTABLISHED")
        self.assertIn("CONTRACT_ELEMENT_SOURCE_REQUIRED", elements["delivery"]["reasons"])
        self.assertIn("CONTRACT_ELEMENT_REQUIRED", elements["payment_due"]["reasons"])
        self.assertEqual(findings["status"], "REVIEW_REQUIRED")

    def test_s6_02_loan_roles_disbursement_interest_and_scope_remain_independent(self):
        rows = [("agreement", "借款合同"), ("disbursement", "放款及还款流水"),
                ("repayment_due", "借款合同"), ("principal_balance", "放款及还款流水")]
        baseline = self.reasoning("loan_repayment", rows)
        self.assertEqual(baseline["status"], "COMPLETE")
        partial = self.reasoning("loan_repayment", rows, absent="disbursement", interest=True, outside=True)
        elements = {row["element_id"]: row for row in partial["elements"]}
        self.assertIn("CONTRACT_ELEMENT_REQUIRED", elements["disbursement"]["reasons"])
        self.assertIn("CONTRACT_ELEMENT_REQUIRED", elements["interest_basis"]["reasons"])
        self.assertTrue({"SUBJECT_OUTSIDE_REQUEST", "AMOUNT_OUTSIDE_REQUEST"} <= set(partial["boundaries"]["reasons"]))
        self.assertIn("承认其中一笔付款", partial["responses"][0]["response"]["quote"])
