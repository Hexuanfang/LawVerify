import unittest
from dataclasses import replace

import test_service as fixtures
from evidence_harness.core.contracts import HarnessError
from evidence_harness.service import VERIFY_PATH
from evidence_harness.verify import Verification
from test_batch import assessment as batch_assessment
from test_harness import FIRST, Scripted, assessment, cite, span
from test_e04_statutes import detail
from test_unified import FakeMCP, PUBLIC_LEGAL, RAW


class RefinementTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()
        self.settings = self.fixture.settings
        self.authority = self.fixture.authority
        self.receipt = self.settings.catalog.initial["receipt-1"]

    def register(self, text, key="additional"):
        entry = replace(self.receipt, evidence_id=key, text=text)
        catalog = replace(self.settings.catalog, initial={**self.settings.catalog.initial, key: entry})
        self.settings = replace(self.settings, catalog=catalog)
        return entry

    def invoke(self, fragment, evidence, model, search, *, batch=False, **options):
        payload = self.fixture.payload | {"fragment": fragment, "initial_evidence": [
            {"evidence_id": entry.evidence_id} for entry in evidence]}
        if batch:
            item = {key: payload.pop(key) for key in ("fragment", "initial_evidence")}
            payload["items"] = [{"fragment_id": "one", **item}]
        verifier = Verification(self.settings, model, search)
        authority = replace(self.authority, text=fragment)
        options["review_profile"] = PUBLIC_LEGAL | options.get("review_profile", {})
        with fixtures.listen(verifier, authority, self.fixture.token, **options) as port:
            code, response = fixtures.call(port, "POST", VERIFY_PATH, payload=payload, token=self.fixture.token)
        self.assertEqual(code, 200)
        return response["items"][0] if batch else response

    def single_model(self, fragment, initial, *rounds):
        texts = {"claims": [span(fragment, fragment, statement=fragment)], "excluded_spans": [], "overflow": False}
        return Scripted(texts, {"assessments": [initial]}, *({"assessments": [row]} for row in rounds))

    def test_document_only_suggests_material_types_when_model_omits_them(self):
        text = "设备 QA-999 于2025年5月12日在仓库完成入库签收。"
        for missing in ([], ["未提供证据。"], ["当日仓库电子签收凭证"]):
            with self.subTest(missing=missing):
                model = Scripted({"items": [{"fragment_id": "b1", "overflow": False, "excluded_spans": [], "claims": [
                    span(text, text, statement=text, assessment={**batch_assessment([]), "missing": missing}),
                ]}]})
                result = self.invoke(text, [], model, fixtures.Retrieval(), batch=True)
                (claim,) = result["evidence"]["claims"]
                self.assertEqual((claim["verdict"], claim["search_status"]), ("NOT_FOUND", "OK_NO_NEW"))
                self.assertEqual(claim["missing"], missing if missing == ["当日仓库电子签收凭证"] else [
                    "入库单或仓库入库台账", "签收单或签收确认记录",
                ])

    def test_r01_exact_duplicate_leaves_distinct_facts_and_their_batch_assessments(self):
        fragment = "设备 CX-7 月初完成交付，数量为两台。"
        receipt = self.register("设备 CX-7 月初完成交付，实际数量为三台。")
        source = {"evidence_id": "b1e1", "spans": [{"span_id": "b1e1s1"}]}
        supported = batch_assessment([source], source)
        opposed = {**batch_assessment([source]), "references": [
            {"span_id": "b1e1s1", "relation": "OPPOSE", "reason": "记录载明另一数量。"},
        ]}
        model = Scripted({"items": [{"fragment_id": "b1", "overflow": False, "excluded_spans": [], "claims": [
            span(fragment, fragment, statement="CX-7 月初交付。", assessment=supported),
            span(fragment, fragment, statement="CX-7  月初交付", assessment=supported),
            span(fragment, fragment, statement="CX-7 交付两台。", assessment=opposed),
        ]}]})
        result = self.invoke(fragment, [receipt], model, fixtures.Retrieval(), batch=True)
        claims = result["evidence"]["claims"]
        self.assertEqual([(claim["claim_id"], claim["verdict"]) for claim in claims],
                         [("c1", "SUPPORTED"), ("c2", "CONTRADICTED")])
        self.assertEqual([claim["quote"] for claim in claims], [fragment, fragment])
        self.assertEqual(result["conclusion"]["status"], "REVIEW_REQUIRED")
        self.assertEqual([call[0] for call in model.calls], ["batch_initial"])

    def test_r01_inconsistent_duplicate_assessments_go_through_batch_repair(self):
        fragment = "设备 CX-7 月初完成交付。"
        source = {"evidence_id": "b1e1", "spans": [{"span_id": "b1e1s1"}]}
        good = span(fragment, fragment, statement=fragment, assessment=batch_assessment([source], source))
        conflicting = {**good, "assessment": batch_assessment([source])}

        def reply(claims):
            return {"items": [{"fragment_id": "b1", "overflow": False, "excluded_spans": [], "claims": claims}]}

        model = Scripted(reply([good, conflicting]), reply([conflicting, good]))
        result = self.invoke(fragment, [self.receipt], model, fixtures.Retrieval(), batch=True)
        self.assertEqual(result["conclusion"]["status"], "INCOMPLETE")
        self.assertEqual(result["evidence"]["claims"], [])
        self.assertIn({"code": "INVALID_SPLIT", "stage": "split"}, result["evidence"]["issues"])
        self.assertEqual([call[0] for call in model.calls], ["batch_initial", "batch_initial"])

    def test_r01_single_deduplicates_before_sending_claims_for_assessment(self):
        fragment = "设备 CX-7 月初完成交付。"
        receipt = self.register(fragment)
        claim = span(fragment, fragment, statement=fragment)
        model = Scripted({"claims": [claim, claim], "excluded_spans": [], "overflow": False},
                         {"assessments": [assessment("c1", [receipt.evidence_id], "FULL", [cite(receipt)])]})
        result = self.invoke(fragment, [receipt], model, fixtures.Retrieval())
        self.assertEqual(result["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")
        self.assertEqual(len(model.calls[1][1]["claims"]), 1)

    def test_r01_obligation_and_party_statement_cannot_support_actual_payment(self):
        for text in ("借款人应于5月10日向乙支付50万元。", "原告称甲于5月10日向乙支付50万元。"):
            with self.subTest(text=text):
                evidence = self.register(text)
                model = self.single_model(FIRST, assessment("c1", [evidence.evidence_id], "FULL", [cite(evidence)]))
                lookup = fixtures.Retrieval()
                result = self.invoke(FIRST, [evidence], model, lookup)
                claim = result["evidence"]["claims"][0]
                self.assertEqual(result["conclusion"]["status"], "REVIEW_REQUIRED")
                self.assertEqual(claim["references"][0]["relation"], "CONTEXT")
                self.assertEqual(lookup.queries, [f"{FIRST} 实际支付"])
                self.assertNotIn("search_hint", claim)
                self.assertTrue(all(timeout <= 30 for _, _, timeout in model.calls))

    def test_r01_new_receipt_and_explicit_acknowledgement_can_support_payment(self):
        agreement = self.register("借款人应于5月10日向乙支付50万元。")
        model = self.single_model(FIRST, assessment("c1", [agreement.evidence_id], "FULL", [cite(agreement)]),
                                  assessment("c1", [agreement.evidence_id, self.receipt.evidence_id],
                                             "FULL", [cite(self.receipt)]))
        result = self.invoke(FIRST, [agreement], model, fixtures.Retrieval([self.receipt]))
        self.assertEqual(result["evidence"]["claims"][0]["verdict"], "SUPPORTED")

        acknowledged = self.register("协议约定甲支付50万元，乙确认已于5月10日实际收到该笔付款。")
        model = self.single_model(FIRST, assessment("c1", [acknowledged.evidence_id], "FULL", [cite(acknowledged)]))
        self.assertEqual(self.invoke(FIRST, [acknowledged], model, fixtures.Retrieval())["conclusion"]["status"],
                         "ALL_CHECKED_SUPPORTED")

    def test_r01_absolute_negative_needs_scope_and_keeps_a_direct_counterexample(self):
        claim = "甲此后未再支付本案借款。"
        bank = self.register("账户A的5月流水未出现本案借款付款。")
        first = assessment("c1", [bank.evidence_id], "FULL", [cite(bank)])
        check = self.single_model(claim, first)
        search = fixtures.Retrieval()
        result = self.invoke(claim, [bank], check, search)["evidence"]["claims"][0]
        self.assertEqual(result["verdict"], "INDETERMINATE")
        self.assertIn("期间、账户和渠道", result["missing"][0])
        self.assertEqual(search.queries, [f"{claim} 付款记录"])
        check = self.single_model(claim, first, assessment("c1", [bank.evidence_id, self.receipt.evidence_id],
                                  "NONE", [cite(self.receipt, "OPPOSE")]))
        result = self.invoke(claim, [bank], check, fixtures.Retrieval([self.receipt]))
        self.assertEqual(result["evidence"]["claims"][0]["verdict"], "CONTRADICTED")

    def test_r01_batch_uses_the_same_scope_guard_and_preserves_attribution(self):
        bank = self.register("对方称甲从未付款。")
        fragment = "对方称甲从未付款。"

        def model_for(text):
            row = {"evidence_id": "b1e1", "spans": [{"span_id": "b1e1s1"}]}
            return Scripted({"items": [{"fragment_id": "b1", "overflow": False, "excluded_spans": [],
                                       "claims": [span(text, text, statement=text, assessment=batch_assessment([row], row))]}]})

        self.assertEqual(self.invoke(fragment, [bank], model_for(fragment), fixtures.Retrieval(), batch=True)
                         ["evidence"]["claims"][0]["verdict"], "SUPPORTED")
        negative = "甲从未付款。"
        result = self.invoke(negative, [bank], model_for(negative), fixtures.Retrieval(), batch=True)
        self.assertEqual(result["evidence"]["claims"][0]["verdict"], "INDETERMINATE")

    def test_r02_single_covers_only_precise_legal_anchors(self):
        law = f'《测试条例》第十二条规定：“{RAW}”'
        case = "（2024）京01民终123号"
        omission = "甲另行支付了运费。"
        fragment = f"{FIRST}。{law}；{case}。{omission}"
        model = Scripted({"claims": [span(FIRST, fragment, statement=FIRST)], "excluded_spans": [], "overflow": False},
                         {"assessments": [assessment("c1", [self.receipt.evidence_id], "FULL", [cite(self.receipt)])]})
        result = self.invoke(fragment, [self.receipt], model, fixtures.Retrieval(), legal_sources=FakeMCP())
        self.assertEqual(result["conclusion"]["status"], "INCOMPLETE")
        evidence = result["evidence"]
        self.assertEqual([row["quote"] for row in evidence["excluded_spans"]], [law, case])
        self.assertEqual([row["quote"] for row in evidence["unprocessed_spans"]], [f"。{omission}"])
        self.assertEqual(evidence["issues"], [{"code": "UNPROCESSED_FRAGMENT", "stage": "split"}])

    def test_r02_batch_omitted_legal_accounting_needs_no_model_repair(self):
        fragment = f'{FIRST}。《测试条例》第十二条规定：“{RAW}”；（2024）京01民终123号。'
        source = {"evidence_id": "b1e1", "spans": [{"span_id": "b1e1s1"}]}
        reply = {"fragment_id": "b1", "claims": [span(FIRST, fragment, statement=FIRST,
                 assessment=batch_assessment([source], source))], "excluded_spans": [], "overflow": False}
        model = Scripted({"items": [reply]})
        result = self.invoke(fragment, [self.receipt], model, fixtures.Retrieval(), batch=True, legal_sources=FakeMCP())
        self.assertEqual([call[0] for call in model.calls], ["batch_initial"])
        self.assertEqual(len(result["evidence"]["excluded_spans"]), 2)
        self.assertEqual(result["evidence"]["unprocessed_spans"], [])
        self.assertEqual(result["evidence"]["issues"], [])
        self.assertEqual(len(result["legal_references"]["items"]), 2)

    def test_r03_separates_provider_outcomes_and_keeps_independent_fact(self):
        class StatusMCP(FakeMCP):
            def statute(self, name, provision, version, event, *, timeout):
                states = {"第一条": "NOT_FOUND", "第二条": "TIMEOUT", "第三条": "ACCESS_DENIED",
                          "第四条": "AUTHORITY_NO_RECORD"}
                return [{"provider": "yuandian", "status": states[provision]}], []

        fragment = f"{FIRST}。《测试条例》第一条、第二条、第三条、第四条。"
        model = Scripted({"claims": [span(FIRST, fragment, statement=FIRST)], "excluded_spans": [], "overflow": False},
                         {"assessments": [assessment("c1", [self.receipt.evidence_id], "FULL", [cite(self.receipt)])]})
        result = self.invoke(fragment, [self.receipt], model, fixtures.Retrieval(), legal_sources=StatusMCP())
        self.assertEqual(result["conclusion"]["status"], "INCOMPLETE")
        self.assertEqual(result["evidence"]["claims"][0]["verdict"], "SUPPORTED")
        legal = result["legal_references"]["items"]
        self.assertEqual([row["verification"]["source_status"] for row in legal],
                         ["NOT_FOUND", "TIMEOUT", "ACCESS_DENIED", "AUTHORITY_NO_RECORD"])
        self.assertEqual([row["status"] for row in legal],
                         ["REVIEW_REQUIRED", "INCOMPLETE", "INCOMPLETE", "REVIEW_REQUIRED"])

    def test_r03_local_timeout_keeps_the_completed_legal_result(self):
        law = f'《测试条例》第十二条规定：“{RAW}”'
        fragment = f"{FIRST}。{law}。"
        model = Scripted({"claims": [span(FIRST, fragment, statement=FIRST)], "excluded_spans": [], "overflow": False})
        result = self.invoke(fragment, [], model, Scripted(HarnessError("TIMEOUT")), legal_sources=FakeMCP())
        claim = result["evidence"]["claims"][0]
        self.assertEqual((claim["search_status"], claim["verdict"]), ("ERROR", "INDETERMINATE"))
        self.assertEqual(result["evidence"]["issues"][0]["code"], "TIMEOUT")
        self.assertEqual(result["legal_references"]["items"][0]["verification"]["citation"]["status"], "VERIFIED_QUOTE")

    def test_r04_case_file_checks_the_actual_disposition_without_sending_its_number(self):
        number = "（2024）京01民终123号"
        text = f"法院民事判决书\n{number}\n本院认为：原告请求应予支持。\n判决如下：甲向乙支付50万元。\n审判长某某"
        entry = self.register(text, "prior-judgment")
        key = entry.document.document_id
        self.authority = replace(self.authority, materials={**self.authority.materials,
                                 key: replace(self.authority.materials[key], kind="民事判决书")})
        profile = {"case_file_citations": {number: entry.evidence_id}}
        for quote, expected in (("甲向乙支付50万元。", "VERIFIED_QUOTE"), ("驳回原告诉讼请求。", "DISPOSITION_MISMATCH")):
            with self.subTest(quote=quote):
                fragment = f'{number}裁判主文：“{quote}”；（2024）京01民终124号。'
                model = Scripted({"claims": [], "excluded_spans": [], "overflow": False})
                mcp = FakeMCP()
                result = self.invoke(fragment, [], model, fixtures.Retrieval(),
                                     legal_sources=mcp, review_profile=profile)
                local, external = result["legal_references"]["items"]
                local = local["verification"]
                self.assertEqual(local["source_type"], "CASE_FILE")
                self.assertEqual(local["citation"]["status"], expected)
                for match in local["citation"]["spans"]:
                    self.assertEqual(text[match["start"]:match["end"]], quote)
                self.assertEqual(external["verification"]["source_status"], "LOCATED")
                self.assertEqual(mcp.calls, [("case", "(2024)京01民终124号", None, None, None)])

    def test_r04_summary_or_missing_case_file_evidence_is_not_a_verified_disposition(self):
        number = "（2024）京01民终123号"
        entry = self.register(f"{number}\n摘要：驳回原告请求。")
        for evidence_id, expected in ((entry.evidence_id, "CASE_FILE_CHECK_REQUIRED"),
                                      ("unavailable", "CASE_FILE_NOT_AVAILABLE")):
            with self.subTest(evidence_id=evidence_id):
                mcp = FakeMCP()
                model = Scripted({"claims": [], "excluded_spans": [], "overflow": False})
                result = self.invoke(f'{number}主文：“驳回原告请求。”', [], model, fixtures.Retrieval(),
                                     legal_sources=mcp, review_profile={"case_file_citations": {number: evidence_id}})
                self.assertEqual(result["conclusion"]["status"], "REVIEW_REQUIRED")
                self.assertEqual(result["legal_references"]["items"][0]["verification"]["source_status"], expected)
                self.assertEqual(mcp.calls, [])

    def test_r05_preserves_exact_paragraph_and_item_and_rejects_a_broader_record(self):
        class AddressMCP(FakeMCP):
            def statute(self, name, provision, version, event, *, timeout):
                self.calls.append(provision)
                locators = {"第十二条第三款第一项": "第12条第3款第1项", "第十四条第二款": "第十四条", "第十五条": "第十五条"}
                locator = locators[provision]
                return [{"provider": "yuandian", "status": "LOCATED"}], [detail("v1", locator=locator, current=True)]

        fragment = f'《测试条例》第十二条 第三款 第一项规定：“{RAW}”；《测试条例》第十四条第二款；《测试条例》第十五条。'
        mcp = AddressMCP()
        model = Scripted({"claims": [], "excluded_spans": [], "overflow": False})
        result = self.invoke(fragment, [], model, fixtures.Retrieval(), legal_sources=mcp)
        self.assertEqual(mcp.calls, ["第十二条第三款第一项", "第十四条第二款", "第十五条"])
        references = result["legal_references"]["items"]
        self.assertEqual([row["verification"]["source_status"] for row in references],
                         ["LOCATED", "AUTHORITATIVE_DETAIL_REQUIRED", "LOCATED"])
        self.assertEqual(references[0]["verification"]["citation"]["status"], "VERIFIED_QUOTE")
        self.assertEqual(references[2]["verification"]["citation"]["status"], "SOURCE_LOCATED")
