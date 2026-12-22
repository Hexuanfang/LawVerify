import unittest

import test_service as fixtures
from evidence_harness.verification.review_services import ReviewServices
from evidence_harness.runtime.skill_runtime import skill_handler


def fixture_cases():
    case = {"case_number": "样例-2020-100", "court": "合成法院", "case_status": "fixture",
            "version": "v1", "authority": "合成详情", "authority_verified": True,
            "url": "https://example.invalid/case", "locator": "正文", "detail_kind": "FULL_TEXT",
            "reasoning": {"locator": "理由第一段", "text": "该文件只能证明约定。"},
            "disposition": {"locator": "主文第一项", "text": "驳回甲的请求。",
                            "reviewed_paraphrases": ["甲的请求被驳回。"], "reviewed_opposites": ["甲的请求获支持。"]}}
    return {"snapshot_version": "fixtures-v1", "records": {
        case["case_number"]: case,
        "明确效力的裁判": {**case, "case_number": "明确效力的裁判", "effective_status": "生效",
                             "disposition": {"locator": "裁判主文", "text": "驳回甲的请求。\n本判决为终审判决。"}},
        "主文明确终审的裁判": {**case, "case_number": "主文明确终审的裁判",
                                "disposition": {"locator": "裁判主文", "text": "驳回乙的请求。\n本判决为终审判决。"}},
        "摘要案": {**case, "case_number": "摘要案", "detail_kind": "SUMMARY"},
    }}


class CaseTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        self.context = ReviewServices(fixture.authority, fixture.settings.catalog, {
            "cases": fixture_cases(), "case_file_citations": {"本案原审": "receipt-1"},
        })

    def verify(self, **change):
        return skill_handler("harness-verify-case-citation", "citation")(
            self.context, {"case_number": "样例-2020-100", "mode": "paraphrase", "text": "甲的请求被驳回。",
                           "part": "disposition", **change})

    def test_e05_1_exact_number_verified_paraphrase_and_reversed_disposition(self):
        result = self.verify()
        self.assertEqual(result["citation"]["status"], "VERIFIED_PARAPHRASE")
        self.assertEqual(result["source"]["locator"], "主文第一项")
        self.assertNotIn("effective_status", result)
        self.assertEqual(result["comparability"], "NOT_ASSESSED")
        self.assertEqual(self.verify(case_number="样例-2020-101")["source_status"], "NOT_FOUND")
        self.assertEqual(self.verify(text="甲的请求获支持。")["citation"]["status"], "DISPOSITION_MISMATCH")
        self.assertEqual(self.verify(court="另一法院")["source_status"], "IDENTITY_MISMATCH")

    def test_e05_2_own_judgment_and_external_summary_are_separate(self):
        own = self.verify(case_number="本案原审")
        self.assertEqual((own["source_type"], own["source_status"]), ("CASE_FILE", "CASE_FILE_CHECK_REQUIRED"))
        self.assertTrue(own["citation"]["locator"])
        result = self.verify(case_number="摘要案")
        self.assertEqual(result["source_status"], "AUTHORITATIVE_DETAIL_REQUIRED")
        self.assertNotIn("citation", result)

    def test_e05_3_effective_status_and_source_target(self):
        result = self.verify(case_number="明确效力的裁判", mode="quote", text="支持甲的请求。")
        self.assertEqual(result["case_status"], "fixture")
        self.assertEqual(result["effective_status"], "生效")
        self.assertEqual(result["citation"], {"status": "DISPOSITION_MISMATCH", "spans": []})
        self.assertEqual(result["source"]["target_text"], "驳回甲的请求。")

        final = self.verify(case_number="主文明确终审的裁判", part="reasoning")
        self.assertEqual(final["effective_status"], "FINAL")
        self.assertEqual(final["source"]["target_text"], "该文件只能证明约定。")
