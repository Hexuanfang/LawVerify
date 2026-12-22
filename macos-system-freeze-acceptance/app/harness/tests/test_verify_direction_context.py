from dataclasses import asdict, replace
import unittest

import test_service as fixtures
from evidence_harness.service import VERIFY_PATH
from evidence_harness.verify import Verification
import test_appeal_deadline as appeal_fixtures
from test_harness import FIRST, SECOND


def unit(authority, quote, *, issue="payment-issue", kind="银行回单", **scope):
    start = authority.text.index(quote)
    units = len(authority.text[:start].encode("utf-16-le")) // 2
    length = len(quote.encode("utf-16-le")) // 2
    return {"issue_id": issue, "statement": quote, "anchors": [{"start": units, "end": units + length, "quote": quote}],
            "requirements": [{"requirement_id": "documented", "purpose": "核对合成案卷记载",
                              "kinds": [kind], **scope}]}


def profile_for(authority, checks, issues=None):
    if issues is None:
        issues = {item["issue_id"]: {"title": "合成争点"} for item in checks.values()}
    return {"direction_review": {"approved": True, "snapshot": asdict(authority.snapshot),
                                 "checks": checks, "issues": issues}}


def http(fixture, authority, payload, profile, *, model=None, search=None, settings=None, legal_sources=None):
    verifier = Verification(settings or fixture.settings, model or fixtures.Model(), search or fixtures.Retrieval())
    with fixtures.listen(verifier, authority, fixture.token, review_profile=profile, legal_sources=legal_sources) as port:
        return fixtures.call(port, "POST", VERIFY_PATH, token=fixture.token, payload=payload)


def base(fixture, **changes):
    return {key: fixture.payload[key] for key in ("schema_version", "snapshot", "track", "stage")} | changes


class DirectionContextTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()

    def test_authorized_case_context_reaches_model_as_background(self):
        fixture = self.fixture
        authority = replace(fixture.authority, text=FIRST)
        profile = profile_for(authority, {"pay": unit(authority, FIRST, subject="甲")})
        context = {"case": {"type": "买卖合同纠纷", "side": "被告", "document_type": "答辩状"}, "scope": "full"}
        profile["case_context"] = context
        payload = base(fixture, fragment=FIRST, initial_evidence=[{"evidence_id": "receipt-1"}], review_check_ids=["pay"])

        class ContextModel(fixtures.Model):
            def call(self, stage, data, timeout):
                if data.get("case_context") != context:
                    raise AssertionError("案件上下文未进入模型输入")
                return super().call(stage, data, timeout)

        for request in (payload, base(fixture, items=[{"fragment_id": "one", **{key: payload[key] for key in ("fragment", "initial_evidence", "review_check_ids")}}])):
            code, value = http(fixture, authority, request, profile, model=ContextModel())
            self.assertEqual(code, 200)
            result = value["items"][0] if "items" in value else value
            self.assertEqual(result["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")

    def test_current_snapshot_binds_two_checks_and_fragment_anchors(self):
        fixture = self.fixture
        fragment = f"{FIRST}。{SECOND}。"
        authority = replace(fixture.authority, text="📎\n" + fragment)
        checks = {"pay": unit(authority, FIRST, subject="甲"),
                  "settle": unit(authority, SECOND, kind="合同对账单", matter="合同A")}
        profile = profile_for(authority, checks, {"payment-issue": {"title": "履行争点", "fact_ids": ["paid"]}})
        profile["facts"] = {"paid": {"value": "50万元", "anchor_quote": FIRST, "check_id": "pay"}}
        payload = base(fixture, fragment=fragment, initial_evidence=[{"evidence_id": "receipt-1"}],
                       review_check_ids=["pay", "settle"])
        model, search = fixtures.Model(), fixtures.Retrieval([fixture.ledger])
        code, value = http(fixture, authority, payload, profile, model=model, search=search)
        self.assertEqual(code, 200)
        self.assertEqual(value["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")
        rows = value["review"]["checks"]
        self.assertEqual([row["check_id"] for row in rows], ["pay", "settle"])
        self.assertTrue(all(row["all_necessary_supported"] for row in rows))
        self.assertEqual(rows[0]["anchors"][0]["utf16"]["start"], 3)
        self.assertEqual(rows[0]["anchors"][0]["codepoints"]["start"], 2)
        self.assertEqual(rows[0]["anchors"][0]["fragment"]["start"], 0)
        self.assertEqual(rows[1]["sources"][0]["references"][0]["evidence_id"], "ledger-new")
        self.assertEqual(value["review"]["issues"][0]["facts"]["paid"]["status"], "VERIFIED")

    def test_invalid_items_stop_before_tools_without_blocking_a_valid_item(self):
        fixture = self.fixture
        authority = replace(fixture.authority, text=f"甲方段：{FIRST}。\n另证：未收款。\n附注：未收款。")
        valid = unit(authority, FIRST, subject="甲")
        ambiguous = unit(authority, "未收款")
        profile = profile_for(authority, {"good": valid, "duplicate-anchor": ambiguous})
        evidence = [{"evidence_id": "receipt-1"}]
        rows = [
            {"fragment_id": "wrong", "fragment": FIRST, "initial_evidence": evidence, "review_check_ids": ["other"]},
            {"fragment_id": "ambiguous", "fragment": "另证：未收款。", "initial_evidence": evidence,
             "review_check_ids": ["duplicate-anchor"]},
            {"fragment_id": "valid", "fragment": FIRST, "initial_evidence": evidence, "review_check_ids": ["good"]},
        ]
        model = fixtures.Model()
        code, value = http(fixture, authority, base(fixture, items=rows), profile, model=model)
        self.assertEqual(code, 200)
        self.assertEqual([row.get("error") for row in value["items"]],
                         ["REVIEW_CHECK_NOT_AVAILABLE", "AMBIGUOUS_REVIEW_ANCHOR", None])
        self.assertEqual(model.calls, ["assess_requirements"])
        for wrong in ({"rule_version": "old"}, {"case_id": "different-case"}, {"snapshot_id": "different-snapshot"}):
            with self.subTest(wrong=wrong):
                bad = profile_for(authority, {"good": valid})
                bad["direction_review"]["snapshot"].update(wrong)
                model = fixtures.Model()
                single = {key: value for key, value in rows[-1].items() if key != "fragment_id"}
                code, value = http(fixture, authority, base(fixture, **single), bad, model=model)
                self.assertEqual((code, value["error"]), (400, "REVIEW_SCOPE_MISMATCH"))
                self.assertEqual(model.calls, [])

    def test_mixed_appeal_line_and_selected_fact_and_legacy_shape(self):
        appeal = appeal_fixtures.AppealDeadlineTests()
        appeal.setUp()
        fixture = appeal.fixture
        fragment = f"{appeal_fixtures.PENDING}\n{FIRST}"
        authority = replace(appeal.authority, text=appeal.document + "\n" + FIRST)
        profile = appeal.profile | profile_for(authority, {"pay": unit(authority, FIRST, subject="甲")})
        evidence = [{"evidence_id": key} for key in ("judgment-p1", "service-p1", "receipt-1")]
        payload = base(fixture, stage="second_instance", fragment=fragment, initial_evidence=evidence,
                       review_check_ids=["pay"])
        model = fixtures.Model()
        for batch in (False, True):
            with self.subTest(batch=batch):
                request = payload
                if batch:
                    request = base(fixture, stage="second_instance", items=[
                        {"fragment_id": "combined", **{key: payload[key] for key in
                         ("fragment", "initial_evidence", "review_check_ids")}}])
                code, result = http(fixture, authority, request, profile, model=model, settings=appeal.settings)
                self.assertEqual(code, 200)
                result = result["items"][0] if batch else result
                self.assertEqual(result["review"]["checks"][0]["check_id"], "pay")
                self.assertEqual(result["evidence"]["claims"][0]["quote"], appeal_fixtures.PENDING)
                self.assertEqual(result["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")
        legacy = base(fixture, stage="second_instance", fragment=appeal_fixtures.PENDING, initial_evidence=evidence)
        code, old = http(fixture, authority, legacy, profile, model=model, settings=appeal.settings)
        self.assertEqual(code, 200)
        self.assertNotIn("review", old)
        self.assertEqual(old["evidence"]["claims"][0]["claim_id"], "c1")
        self.assertEqual(model.calls, ["assess_requirements", "assess_requirements"])
