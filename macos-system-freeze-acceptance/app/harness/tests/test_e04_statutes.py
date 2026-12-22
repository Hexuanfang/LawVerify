import unittest

import test_service as fixtures
from evidence_harness.verification.review_services import ReviewServices
from evidence_harness.runtime.skill_runtime import skill_handler


RAW = "本款适用甲项，但是特定例外除外。"


def detail(version, **extra):
    return {"version": version, "authority": "合成来源", "authority_verified": True,
            "url": "https://example.invalid/source", "locator": "第十二条第一款", "detail_kind": "FULL_TEXT",
            "text": RAW, "required_terms": ["特定例外除外"],
            "reviewed_paraphrases": ["适用甲项但有特定例外。"], **extra}


def fixture_statutes():
    return {"snapshot_version": "fixtures-v1", "records": {
        "act": {"name": "测试条例", "provisions": {"12(1)": [
            detail("old", effective_from="2010-01-01", effective_until="2021-01-01"),
            detail("new", current=True, effective_from="2021-01-01", transition_review_required=True),
        ]}},
    }, "failures": {"timed": "TIMEOUT", "absent": "AUTHORITY_NO_RECORD"}}


class StatuteTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        self.context = ReviewServices(fixture.authority, fixture.settings.catalog, {"statutes": fixture_statutes()})

    def verify(self, **change):
        return skill_handler("harness-verify-statute-citation", "citation")(
            self.context, {"law_id": "act", "name": "测试条例", "provision": "12(1)",
                           "mode": "quote", "text": RAW, **change})

    def test_e04_1_exact_reference_paraphrase_and_omitted_exception(self):
        result = self.verify()
        self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")
        loc = result["citation"]["spans"][0]
        self.assertEqual(RAW[loc["start"]:loc["end"]], loc["quote"])
        self.assertEqual(self.verify(mode="paraphrase", text="适用甲项但有特定例外。")["citation"]["status"],
                         "VERIFIED_PARAPHRASE")
        self.assertEqual(self.verify(mode="excerpt", text="本款适用甲项……")["citation"]["status"],
                         "QUALIFIER_OMITTED")
        self.assertEqual(self.verify(mode="paraphrase", text="一律适用甲项。")["citation"]["status"],
                         "REVIEW_PARAPHRASE")
        self.assertEqual(self.verify(provision="12(2)")["source_status"], "PROVISION_NOT_FOUND")
        self.assertEqual(self.verify(name="测试条令")["source_status"], "IDENTITY_MISMATCH")

    def test_e04_2_versions_and_provider_outcomes_remain_distinct(self):
        old = self.verify(event_date="2020-12-30")
        self.assertEqual((old["source"]["version"], old["temporal_status"]), ("old", "WITHIN_DOCUMENTED_WINDOW"))
        later = self.verify(event_date="2021-01-01")
        self.assertEqual((later["source"]["version"], later["temporal_status"]), ("new", "TRANSITION_REVIEW_REQUIRED"))
        self.assertEqual(self.verify(version="old")["temporal_status"], "EVENT_DATE_UNKNOWN")
        self.assertEqual(self.verify(version="old", event_date="2021-01-01")["temporal_status"],
                         "OUTSIDE_DOCUMENTED_WINDOW")
        self.assertEqual(self.verify(law_id="timed")["source_status"], "TIMEOUT")
        self.assertEqual(self.verify(law_id="absent")["source_status"], "AUTHORITY_NO_RECORD")
        self.assertEqual(self.verify(law_id="missing")["source_status"], "NOT_FOUND")

    def test_e04_3_mismatch_can_still_open_approved_statute_text(self):
        result = self.verify(text="特定例外除外，但本款适用乙项。")
        self.assertEqual(result["citation"], {"status": "QUOTE_MISMATCH", "spans": []})
        self.assertEqual(result["source"]["target_text"], RAW)
