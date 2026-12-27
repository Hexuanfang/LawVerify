import unittest
from dataclasses import replace
from datetime import date

from evidence_harness.core.review_contracts import (
    _Anchor, _AuthorizedSnapshot, _Check, _MaterialScope, _Period, _Requirement, _ReviewedRequest,
    _SnapshotRef,
)
from evidence_harness.runtime.config import Endpoint, Settings
from evidence_harness.core.contracts import Catalog, Document, Evidence, HarnessError
from evidence_harness.verify import Verification


TEXT = "𠮷甲约定借款。\r\n𠮷甲称已收到转账。"
FIRST = "𠮷甲约定借款"
SECOND = "𠮷甲称已收到转账"


def anchor(quote):
    start = TEXT.index(quote)
    return _Anchor(
        len(TEXT[:start].encode("utf-16-le")) // 2,
        len(TEXT[:start + len(quote)].encode("utf-16-le")) // 2,
        quote,
    )


def excerpt(item, relation):
    return {"evidence_id": item.evidence_id, "start": 0, "end": len(item.text),
            "quote": item.text, "reason": "核对对应记录。", "relation": relation}


def answer(payload, choose):
    rows = []
    for claim in payload["claims"]:
        coverage, references = choose(claim)
        rows.append({"claim_id": claim["claim_id"], "coverage": coverage,
                     "reviewed_evidence_ids": claim["allowed_evidence_ids"], "references": references,
                     "reason": "依据相应凭证。", "missing": ["对应凭证"] if coverage != "FULL" else []})
    return {"assessments": rows}


class Model:
    def __init__(self, choose):
        self.choose = choose
        self.calls = []

    def call(self, stage, payload, timeout):
        self.calls.append((stage, payload))
        if stage != "assess_requirements":
            raise AssertionError("已复核输入只能走逐来源核验")
        return answer(payload, self.choose)


class Retrieval:
    def __init__(self, *hits):
        self.hits = iter(hits)
        self.queries = []

    def search(self, query, timeout):
        self.queries.append(query)
        batch = next(self.hits)
        if isinstance(batch, Exception):
            raise batch
        return batch


class ReviewedTests(unittest.TestCase):
    def setUp(self):
        self.ref = _SnapshotRef("case-1", "snap-1", "draft-1", "parse-1", "rules-1")
        self.loan = self.make_evidence("loan", "借条记载𠮷甲借款。")
        self.bank = self.make_evidence("bank", "流水记载款项转入𠮷甲。")
        self.reverse = self.make_evidence("reverse", "银行已冲正该笔转账。")
        self.other = self.make_evidence("other", "金额相同的其他合同回单。")
        material = lambda item, kind, matter="lending": _MaterialScope(
            item.document, kind, "𠮷甲", matter, "A1", "银行",
        )
        self.authority = _AuthorizedSnapshot(self.ref, TEXT, {
            "loan": material(self.loan, "借条"),
            "bank": material(self.bank, "银行流水"),
            "reverse": material(self.reverse, "银行流水"),
            "other": material(self.other, "银行流水", "other-contract"),
        })
        catalog = Catalog(
            self.ref.case_id, {scope.document.path: scope.document for scope in self.authority.materials.values()},
            {item.evidence_id: item for item in (self.loan, self.bank)},
        )
        self.settings = Settings(
            Endpoint("https://example.invalid/chat/completions", "TEST_KEY", 30), "qwen3.8-flash",
            Endpoint("http://127.0.0.1:8765/search", "TEST_TOKEN", 5), catalog, True, 90,
        )
        self.agreement = _Requirement("agreement", "核对借款约定", ("借条",), subject="𠮷甲", matter="lending")
        self.payment = _Requirement("payment", "核对实际交付", ("银行流水",), subject="𠮷甲", matter="lending")

    @staticmethod
    def make_evidence(evidence_id, text):
        return Evidence(evidence_id, Document(evidence_id, "v1", evidence_id + ".txt"),
                        {"line_start": 1, "line_end": 1}, text)

    def check(self, *requirements, quote=SECOND, check_id="c"):
        return _Check(check_id, quote, (anchor(quote),), requirements)

    def run_internal(self, checks, model, retrieval, *, initial=(), authority=None, ref=None, settings=None):
        request = _ReviewedRequest(ref or self.ref, checks, initial)
        return Verification(settings or self.settings, model, retrieval)._verify_reviewed(
            request, authority or self.authority,
        )

    def test_loan_target_contract_inputs_require_the_approved_unique_contract(self):
        from importlib import import_module

        module = import_module("evidence_harness.skills.harness-verify-evidence.scripts.reviewed")
        req = _Requirement("amount", "借款复算 · L1", ("借款合同",), evidence_id="contract", matter="L1")
        text = "借款编号：L1\n借款人：甲\n币种：CNY\n合同本金：100000.00\n年利率：12%"
        for kind, quote, expected in (("loan_balance", "借款本金余额：80000元", ["合同本金：100000.00"]),
                                      ("loan_interest", "利息合计：1755.62元", ["合同本金：100000.00", "年利率：12%"])):
            row = {"quote": quote, "statement": quote}
            source = self.make_evidence("contract", text)
            result = module.loan_contract_inputs(kind, row, req, {"contract": source})
            self.assertEqual([ref["quote"] for ref in result["references"]], expected)
            self.assertIsNone(module.loan_contract_inputs(kind, row, replace(req, matter="L2"), {"contract": source}))
            self.assertIsNone(module.loan_contract_inputs(kind, row, req, {"contract": source, "other": self.other}))
            self.assertIsNone(module.loan_contract_inputs(kind, row, req, {"contract": replace(source, text=text + "\n合同本金：100.00")}))
            self.assertIsNone(module.loan_contract_inputs(kind, {**row, "statement": quote + "待核"}, req, {"contract": source}))

    def test_sale_due_context_requires_unique_exact_authorized_amount(self):
        text = "已到期货款：100.00"
        header = "买卖合同编号：S2\n买方：甲\n币种：CNY\n"
        requirement = _Requirement("due", "货款余额复算 · S2", ("买卖合同",), evidence_id="contract", matter="S2")
        check = _Check("due", text, (_Anchor(0, len(text), text),), (requirement,))
        for content, relation, coverage, expected in [
                (header + text, "CONTEXT", "FULL", "SUPPORTED"),
                (header + text + "\n" + text, "CONTEXT", "FULL", "INDETERMINATE"),
                (header.replace("S2", "S3") + text, "CONTEXT", "FULL", "INDETERMINATE"),
                (header + text + "0", "CONTEXT", "FULL", "INDETERMINATE"),
                (header + text, "OPPOSE", "FULL", "CONTRADICTED"),
                (header + text, "CONTEXT", "PARTIAL", "INDETERMINATE")]:
            with self.subTest(content=content, relation=relation, coverage=coverage):
                source = self.make_evidence("contract", content)
                material = _MaterialScope(source.document, "买卖合同", "甲", "S2", "", "")
                authority = replace(self.authority, text=text, materials={"contract": material})
                catalog = Catalog(self.ref.case_id, {source.document.path: source.document}, {"contract": source})
                context = {**excerpt(source, relation), "end": len(header), "quote": content[:len(header)]}
                model = Model(lambda _: (coverage, [context]))
                result = self.run_internal((check,), model, Retrieval(), authority=authority,
                                           settings=replace(self.settings, catalog=catalog))
                evidence = result["checks"][0]["sources"][0]
                self.assertEqual(evidence["verdict"], expected)
                if expected == "SUPPORTED":
                    ref = evidence["references"][-1]
                    self.assertEqual((ref["relation"], ref["quote"], ref["start"]), ("SUPPORT", text, len(header)))

    def test_debt_acknowledgment_does_not_prove_fraud(self):
        text = "微信截图证明对方构成欺诈。"
        source = self.make_evidence("chat", "钱我认，再宽限两个月。")
        material = replace(self.authority.materials["loan"], document=source.document, kind="聊天记录")
        authority = replace(self.authority, text=text, materials={**self.authority.materials, "chat": material})
        catalog = self.settings.catalog
        settings = replace(self.settings, catalog=replace(catalog,
            by_path={**catalog.by_path, source.document.path: source.document}, initial={**catalog.initial, "chat": source}))
        requirement = _Requirement("chat", "核对证明目的", ("聊天记录",), evidence_id="chat")
        check = _Check("purpose", text, (_Anchor(0, len(text), text),), (requirement,))
        model = Model(lambda _: ("FULL", [excerpt(source, "SUPPORT")]))
        result = self.run_internal((check,), model, Retrieval(), initial=("chat",), authority=authority, settings=settings)
        row, = result["checks"]
        self.assertFalse(row["all_necessary_supported"])
        assessed, = row["sources"]
        self.assertEqual(assessed["verdict"], "INDETERMINATE")
        ref, = assessed["references"]
        self.assertEqual((ref["relation"], ref["quote"]), ("CONTEXT", source.text))
        self.assertEqual(ref["purpose_check"]["code"], "A4")
        self.assertEqual(ref["purpose_check"]["verdict"], "fail")
        self.assertIn("证明目的", ref["purpose_check"]["advice"])
        self.assertIn(ref["purpose_check"]["advice"], assessed["reason"])

        # 事实核对不应继承另一项证明目的的越界判定。
        factual = replace(check, statement="对方承认欠款。")
        ordinary = self.run_internal((factual,), model, Retrieval(), initial=("chat",),
                                     authority=authority, settings=settings)
        ordinary_ref, = ordinary["checks"][0]["sources"][0]["references"]
        self.assertNotIn("purpose_check", ordinary_ref)

    def test_agreement_evidence_does_not_support_delivery(self):
        def choose(claim):
            allowed = claim["allowed_evidence_ids"]
            self.assertEqual(allowed, ["loan"] if claim["source_requirement"]["purpose"] == "核对借款约定" else ["bank"])
            return "FULL", [excerpt(self.loan if allowed == ["loan"] else self.bank, "SUPPORT")]

        retrieval = Retrieval([self.bank])
        first, second = self.run_internal(
            (self.check(self.agreement, quote=FIRST, check_id="agreement-check"), self.check(self.payment)),
            Model(choose), retrieval, initial=("loan",),
        )["checks"]
        self.assertEqual(len(retrieval.queries), 1)
        self.assertIn("核对实际交付", retrieval.queries[0])
        self.assertNotIn("核对借款约定", retrieval.queries[0])
        self.assertTrue(first["all_necessary_supported"])
        self.assertTrue(second["all_necessary_supported"])
        self.assertEqual([(r["evidence_id"], r["relation"]) for r in second["sources"][0]["references"]],
                         [("bank", "SUPPORT"), ("loan", "CONTEXT")])

    def test_independent_semantic_scopes_isolate_payload_and_invalid_response(self):
        model = Model(lambda _: ("FULL", [excerpt(self.loan, "SUPPORT")]))
        checks = (self.check(self.agreement, quote=FIRST, check_id="agreement-check"),
                  self.check(replace(self.payment, evidence_id="bank", document_id="bank", document_version="v1")))
        first, second = self.run_internal(checks, model, Retrieval(), initial=("loan", "bank"))["checks"]
        self.assertEqual([[item["evidence_id"] for item in payload["evidence"]] for _, payload in model.calls],
                         [["loan"], ["bank"]])
        self.assertTrue(first["all_necessary_supported"])
        self.assertFalse(second["all_necessary_supported"])

    def test_known_material_is_used_without_fuzzy_search(self):
        req = replace(self.payment, evidence_id="bank", document_id="bank", document_version="v1")
        retrieval = Retrieval()
        result = self.run_internal((self.check(req),), Model(lambda _: ("FULL", [excerpt(self.bank, "SUPPORT")])),
                                   retrieval)
        self.assertEqual(retrieval.queries, [])
        self.assertTrue(result["checks"][0]["all_necessary_supported"])
        absent = self.run_internal((self.check(replace(req, evidence_id="absent")),),
                                   Model(None), Retrieval())
        self.assertEqual(absent["checks"][0]["sources"][0]["source_state"], "missing_input")

    def test_new_optional_opposition_prevents_necessary_support_summary(self):
        fallback = replace(self.payment, requirement_id="reversal", purpose="核对冲正", necessary=False,
                           document_id="reverse")

        def choose(claim):
            allowed = claim["allowed_evidence_ids"]
            self.assertNotIn("other", allowed)
            if claim["source_requirement"]["purpose"] == "核对冲正":
                return "NONE", [excerpt(self.reverse, "OPPOSE")]
            return "FULL", [excerpt(self.bank, "SUPPORT")] + (
                [excerpt(self.reverse, "OPPOSE")] if "reverse" in allowed else []
            )

        retrieval = Retrieval([self.other, self.reverse])
        result = self.run_internal((self.check(self.payment, fallback),), Model(choose), retrieval,
                                   initial=("bank",))
        check = result["checks"][0]
        self.assertEqual(len(retrieval.queries), 1)
        self.assertEqual([source["verdict"] for source in check["sources"]], ["CONFLICT", "CONTRADICTED"])
        self.assertFalse(check["all_necessary_supported"])

    def test_scope_with_wrong_contract_cannot_be_cited_by_model(self):
        model = Model(lambda _: ("FULL", [excerpt(self.other, "SUPPORT")]))
        result = self.run_internal((self.check(self.payment),), model, Retrieval([]), initial=("bank",))
        source = result["checks"][0]["sources"][0]
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertEqual(source["references"], [])
        self.assertEqual(result["issues"][0]["code"], "INVALID_EVIDENCE_REFERENCE")

    def test_missing_empty_denied_and_timeout_have_distinct_states(self):
        item = self.check(self.payment)
        conditions = [
            (self.check(replace(self.payment, kinds=("不存在的材料类型",))), Retrieval(), "missing_input", None),
            (item, Retrieval([]), "no_match", None),
            (item, Retrieval([self.other]), "no_match", None),
            (item, Retrieval(HarnessError("HTTP_403")), "access_denied", "HTTP_403"),
            (item, Retrieval(HarnessError("TIMEOUT", retryable=True), HarnessError("TIMEOUT")), "unavailable", "TIMEOUT"),
        ]
        for check, retrieval, expected, error in conditions:
            with self.subTest(expected=expected, error=error):
                result = self.run_internal((check,), Model(None), retrieval)
                source = result["checks"][0]["sources"][0]
                self.assertEqual(source["source_state"], expected)
                self.assertEqual(source["error"], error)
                self.assertFalse(result["checks"][0]["all_necessary_supported"])

    def test_negative_claim_requires_verified_full_interval(self):
        target = _Period(date(2026, 1, 1), date(2026, 1, 31))
        req = replace(self.payment, account="A1", channel="银行", period=target, complete_period=True)
        model = Model(lambda _: ("FULL", [excerpt(self.bank, "SUPPORT")]))
        three_cases = [(None, "PARTIAL"), (_Period(target.first, date(2026, 1, 20)), "PARTIAL"), (target, "SUPPORTED")]
        for period, expected in three_cases:
            with self.subTest(expected=expected, period=period):
                authority = replace(self.authority, complete_periods={self.bank.source_key(): period} if period else {})
                retrieval = Retrieval([]) if expected == "PARTIAL" else Retrieval()
                result = self.run_internal((self.check(req),), model, retrieval, authority=authority, initial=("bank",))
                source = result["checks"][0]["sources"][0]
                self.assertEqual(source["verdict"], expected)
                self.assertEqual(result["checks"][0]["all_necessary_supported"], expected == "SUPPORTED")

    def test_positive_support_does_not_clear_a_second_necessary_requirement(self):
        other_req = replace(self.payment, requirement_id="receipt", kinds=("收款凭证",))
        model = Model(lambda _: ("FULL", [excerpt(self.bank, "SUPPORT")]))
        result = self.run_internal((self.check(self.payment, other_req),), model, Retrieval(), initial=("bank",))
        check = result["checks"][0]
        self.assertEqual([s["source_state"] for s in check["sources"]], ["resolved", "missing_input"])
        self.assertFalse(check["all_necessary_supported"])

    def test_candidate_from_unapproved_version_never_reaches_model(self):
        foreign = replace(self.bank, document=replace(self.bank.document, document_version="foreign"))
        model, retrieval = Model(None), Retrieval([foreign])
        result = self.run_internal((self.check(self.payment),), model, retrieval)
        self.assertEqual(result["checks"][0]["sources"][0]["source_state"], "access_denied")
        self.assertEqual(model.calls, [])

    def test_bad_catalog_scope_prevents_search_itself(self):
        authority = replace(self.authority, materials={"loan": self.authority.materials["loan"]})
        model, retrieval = Model(None), Retrieval()
        result = self.run_internal((self.check(self.agreement),), model, retrieval, authority=authority)
        self.assertEqual(result["issues"][0]["code"], "CATALOG_SCOPE_MISMATCH")
        self.assertEqual(model.calls, [])
        self.assertEqual(retrieval.queries, [])

    def test_utf16_round_trip_and_old_version_or_surrogate_middle_rejected(self):
        check = self.check(self.payment)
        result = self.run_internal((check,), Model(None), Retrieval([]))
        actual = result["checks"][0]["anchors"][0]
        start, end = actual["codepoints"]["start"], actual["codepoints"]["end"]
        self.assertEqual(TEXT[start:end], SECOND)
        self.assertEqual(actual["utf16"]["start"], len(TEXT[:start].encode("utf-16-le")) // 2)
        first = anchor(FIRST)
        bad = replace(check, anchors=(replace(first, start=1),))
        for bad_check, ref, error in (
            (bad, self.ref, "INVALID_UTF16_ANCHOR"),
            (check, replace(self.ref, parse_version="old"), "SNAPSHOT_MISMATCH"),
        ):
            model, retrieval = Model(None), Retrieval()
            result = self.run_internal((bad_check,), model, retrieval, ref=ref)
            self.assertEqual(result["issues"][0]["code"], error)
            self.assertEqual(model.calls, [])
            self.assertEqual(retrieval.queries, [])

    def test_query_budget_limits_checks_and_keeps_truncation_explicit(self):
        checks = tuple(self.check(self.payment, check_id=str(i)) for i in range(11))
        retrieval = Retrieval(*[[] for _ in range(10)])
        result = self.run_internal(checks, Model(None), retrieval)
        self.assertEqual(len(retrieval.queries), 10)
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertEqual(result["checks"][-1]["sources"][0]["error"], "QUERY_LIMIT")

    def test_transfer_configuration_prevents_model_and_search(self):
        model, retrieval = Model(None), Retrieval()
        result = self.run_internal((self.check(self.payment),), model, retrieval, initial=("bank",),
                                   settings=replace(self.settings, allow_model_transfer=False))
        self.assertEqual(result["issues"][0]["code"], "MODEL_TRANSFER_NOT_ALLOWED")
        self.assertEqual(model.calls, [])
        self.assertEqual(retrieval.queries, [])
