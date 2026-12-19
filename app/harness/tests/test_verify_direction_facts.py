from dataclasses import replace
from datetime import date
import unittest

import test_service as fixtures
import test_reassessment_scope as reassessment
from evidence_harness.core.review_contracts import _Period
from evidence_harness.core.contracts import Evidence, HarnessError
from evidence_harness.service import VERIFY_PATH
from evidence_harness.verify import Verification
from test_harness import span
from test_verify_direction_context import base, http, profile_for, unit


def cite(item, relation):
    return {"evidence_id": item["evidence_id"], "start": 0, "end": len(item["text"]),
            "quote": item["text"], "relation": relation, "reason": "合成材料"}


def grade(claim, evidence, refs, coverage):
    return {"claim_id": claim, "coverage": coverage, "references": refs, "reason": "合成核对",
            "reviewed_evidence_ids": [item["evidence_id"] for item in evidence],
            "missing": ["缺合成材料"] if coverage == "PARTIAL" else []}


class FactsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()

    def structured(self, fragment, entries, *, fields=None, complete=None, search=None, model=None):
        fixture = self.fixture
        bank = fixture.settings.catalog.by_path["银行回单.txt"]
        data = {key: Evidence(key, bank, {"page": pos + 1}, value) for pos, (key, value) in enumerate(entries.items())}
        catalog = replace(fixture.settings.catalog, initial=data)
        scope = replace(fixture.authority.materials[bank.document_id], account="A1", channel="银行")
        authority = replace(fixture.authority, text=fragment,
                            materials=fixture.authority.materials | {bank.document_id: scope},
                            complete_periods={data["shown"].source_key(): complete} if complete else {})
        check = unit(authority, fragment, account="A1", channel="银行", **(fields or {}))
        profile = profile_for(authority, {"pay": check})
        payload = base(fixture, fragment=fragment, review_check_ids=["pay"],
                       initial_evidence=[{"evidence_id": key} for key in data])
        code, result = http(fixture, authority, payload, profile, model=model,
                            settings=replace(fixture.settings, catalog=catalog), search=search)
        self.assertEqual(code, 200)
        row, = result["review"]["checks"][0]["sources"]
        return row, bank

    def test_d02_1_requires_matching_transaction_and_balances_conflicting_records(self):
        text = "A01款项已全部结清。"
        row, _ = self.structured(text, {"shown": "交易编号：A01\n实付5000元", "other": "交易编号：B02\n实付5000元"},
                                 fields={"evidence_fields": {"交易编号": "A01"}})
        self.assertEqual(row["verdict"], "PARTIAL")
        self.assertEqual(row["evaluated_evidence_ids"], ["shown"])
        self.assertIn("余额", row["reason"])
        for entries, verdict in [
            ({"reverse": "交易编号：A01\n该笔已冲正"}, "CONTRADICTED"),
            ({"shown": "交易编号：A01\n实付5000元", "reverse": "交易编号：A01\n该笔已冲正"}, "CONFLICT"),
        ]:
            row, _ = self.structured(text, entries, fields={"evidence_fields": {"交易编号": "A01"}})
            self.assertEqual(row["verdict"], verdict)

    def test_d02_2_negative_evidence_requires_the_entire_approved_scope(self):
        text = "2026年1月，账户A1从未支付A01款项。"
        scope = {"complete_period": True, "period": {"first": "2026-01-01", "last": "2026-01-31"}}
        for entries, period, expected in [
            ({}, None, "INDETERMINATE"),
            ({"shown": "账户A1部分流水无付款"}, None, "PARTIAL"),
            ({"shown": "银行已核账户A1，1月完整流水无付款"}, _Period(date(2026, 1, 1), date(2026, 1, 31)), "SUPPORTED"),
            ({"shown": "冲正记录反向证明A01实际付款"}, None, "CONTRADICTED"),
        ]:
            with self.subTest(expected=expected):
                row, _ = self.structured(text, entries, fields=scope, complete=period)
                self.assertEqual(row["verdict"], expected)

    def test_d02_3_single_and_combined_paths_keep_exact_evidence_relations(self):
        scenario = reassessment.ReassessmentScopeTests()
        scenario.setUp()
        for combined, change, mixed in [(False, False, False), (False, True, True), (True, True, True)]:
            with self.subTest(combined=combined, change=change):
                new = scenario.catalog.retrieved({"path": "supplement-bank.docx", "line_start": 1, "line_end": 1,
                                                  "text": "银行回单：" + reassessment.SECOND + ("另含此前交易记录" if mixed else "")})
                if combined:
                    class Model(reassessment.PaymentModel):
                        def call(self, stage, data, timeout):
                            response = super().call(stage, data, timeout)
                            if stage == "batch_reassess":
                                response["items"][0]["assessments"][0]["references"][1]["relation"] = "CONTEXT"
                            return response
                    model = Model()
                else:
                    class Model:
                        def __init__(self):
                            self.calls = []
                            self.assessments = 0

                        def call(self, stage, data, timeout):
                            if stage == "split":
                                return {"claims": [span(part, data["fragment"], statement=part)
                                                   for part in (reassessment.FIRST, reassessment.SECOND)],
                                        "excluded_spans": [], "overflow": False}
                            self.assessments += 1
                            self.calls.append([claim["claim_id"] for claim in data["claims"]])
                            evidence = data["evidence"]
                            rows = []
                            for claim in data["claims"]:
                                if claim["claim_id"] == "c1":
                                    refs = [cite(evidence[0], "SUPPORT"), cite(evidence[1], "CONTEXT" if
                                            change and self.assessments == 2 else "OPPOSE")]
                                    rows.append(grade("c1", evidence, refs, "FULL"))
                                else:
                                    rows.append(grade("c2", evidence, [cite(evidence[-1], "SUPPORT")] if
                                                      self.assessments == 2 else [], "FULL" if self.assessments == 2 else "NONE"))
                            return {"assessments": rows}
                    model = Model()
                verifier = Verification(replace(self.fixture.settings, catalog=scenario.catalog), model, fixtures.Retrieval([new]))
                with fixtures.listen(verifier, scenario.authority, self.fixture.token) as port:
                    code, result = fixtures.call(port, "POST", VERIFY_PATH, payload=scenario.request, token=self.fixture.token)
                self.assertEqual(code, 200)
                first, second = result["evidence"]["claims"]
                self.assertEqual([ref["relation"] for ref in first["references"]],
                                 ["SUPPORT", "OPPOSE", "CONTEXT"] if change else ["SUPPORT", "OPPOSE"])
                self.assertEqual(second["verdict"], "SUPPORTED")
                if change:
                    self.assertEqual(first["verdict"], "INDETERMINATE")
                    self.assertIn("证明关系发生变化", first["reason"])
                    self.assertTrue(first["assessment_complete"])
                else:
                    self.assertEqual(model.calls[-1], ["c2"])

    def test_d02_4_full_coverage_with_opposition_gets_one_authorized_search(self):
        text = "A01款项已支付。"
        entries = {"shown": "交易编号：A01\n实付5000元", "reverse": "交易编号：A01\n该笔已冲正"}
        for fail in (False, True):
            with self.subTest(fail=fail):
                class Search(fixtures.Retrieval):
                    def search(self, query, timeout):
                        result = super().search(query, timeout)
                        if fail:
                            raise HarnessError("TIMEOUT")
                        return result
                search = Search()
                row, _ = self.structured(text, entries, search=search)
                self.assertEqual(row["verdict"], "CONFLICT")
                self.assertEqual([ref["relation"] for ref in row["references"]], ["SUPPORT", "OPPOSE"])
                self.assertEqual(len(search.queries), 1)
                self.assertEqual(search.queries, [text])
                self.assertEqual(row["search_status"], "ERROR" if fail else "OK_NO_NEW")
