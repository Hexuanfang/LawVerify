from dataclasses import replace
import unittest

import test_service as fixtures
from test_e04_statutes import RAW, detail
from test_verify_direction_context import base, http


LAW = "测试条例"
SECOND = "另一条例"
VERSION = "reviewed-v1"
PROVISION = "第十二条"
URL = "https://example.invalid/official"


class CitationSource:
    def __init__(self):
        self.calls = []

    def statute(self, name, provision, version, event, *, timeout):
        self.calls.append((name, provision, version, event))
        locator = PROVISION if "款" in provision else provision
        record = detail(VERSION, effective_from="2020-01-01", locator=locator) | {
            "reviewed_paraphrases": [], "required_terms": []}
        return [{"provider": "pkulaw", "status": "LOCATED"}], [record]


class DirectionCitationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()

    def invoke(self, fragment, *, sources=None, corrections=None):
        authority = replace(self.fixture.authority, text=fragment)
        policy = {"approved": True, "snapshot_rule_version": authority.snapshot.rule_version,
                  "sources": sources or {LAW: {"kind": "ADMIN_REGULATION", "url": URL}}}
        if corrections is not None:
            policy["corrections"] = corrections
        service_profile = {"citation_policy": policy, "legal_egress": {"statutes": True}}
        mcp = CitationSource()
        code, result = http(self.fixture, authority, base(self.fixture, fragment=fragment, initial_evidence=[],
                            event_date="2021-06-01"), service_profile,
                            settings=replace(self.fixture.settings, allow_model_transfer=False), legal_sources=mcp)
        self.assertEqual(code, 200)
        return result["legal_references"], mcp.calls

    def test_d03_1_continuation_only_resolves_a_single_prior_title(self):
        fragment = f"《{LAW}》{PROVISION}。又依该法第十三条。讨论民法分则的术语。"
        result, calls = self.invoke(fragment)
        self.assertEqual([row["identity"] for row in result["items"]],
                         [{"name": LAW, "provision": PROVISION}, {"name": LAW, "provision": "第十三条"}])
        self.assertEqual(result["items"][1]["anchor"]["quote"], "该法第十三条")
        self.assertEqual(len(calls), 2)
        fragment = f"《{LAW}》{PROVISION}及《{SECOND}》第一条。前述法律第十三条。"
        result, calls = self.invoke(fragment)
        self.assertEqual(result["items"][-1]["verification"]["source_status"], "LAW_TITLE_UNRESOLVED")
        self.assertEqual({call[0] for call in calls}, {LAW, SECOND})
        self.assertEqual(len(calls), 2)

    def test_d03_2_wide_source_or_unreviewed_paraphrase_remains_a_gap(self):
        source = {LAW: {"kind": "ADMIN_REGULATION", "url": URL,
                        "texts": [{"provision": PROVISION, "version": VERSION, "required_terms": ["特定例外除外"],
                                   "reviewed_paraphrases": ["甲项适用但排除特定例外"]}]}}
        fragment = (f"《{LAW}》{PROVISION}规定：“{RAW}”。《{LAW}》{PROVISION}规定：“本款适用甲项……”。"
                    f"《{LAW}》{PROVISION}概括为：“甲项适用但排除特定例外”。《{LAW}》{PROVISION}大意为：“无例外”。"
                    f"《{LAW}》{PROVISION}第一款。《九民纪要》载明：“未经证实的文字”。")
        rows = self.invoke(fragment, sources=source)[0]["items"]
        self.assertEqual([row["verification"]["citation"]["status"] for row in rows[:4]],
                         ["VERIFIED_QUOTE", "QUALIFIER_OMITTED", "VERIFIED_PARAPHRASE", "REVIEW_PARAPHRASE"])
        self.assertEqual(rows[4]["verification"]["source_status"], "AUTHORITATIVE_DETAIL_REQUIRED")
        self.assertEqual(rows[5]["verification"]["source_status"], "PROFILE_QUOTE_UNVERIFIED")

    def test_d03_3_usage_and_verified_replacement(self):
        wrong = "《民法分则》第十二条"
        fragment = f"参照《九民纪要》。裁判依据为《九民纪要》。另提《九民纪要》。另见{wrong}。"
        result, calls = self.invoke(fragment, corrections={wrong: {"name": LAW, "provision": PROVISION,
                                                                    "version": VERSION}})
        first, second, third, _ = result["citation_policy"]["items"]
        self.assertEqual(first["asserted_usage"], "REASONING")
        self.assertIn("USE_OUTSIDE_PERMITTED_ROLE", second["reasons"])
        self.assertEqual(third["asserted_usage"], "UNSPECIFIED")
        replacement = result["items"][-1]["verification"]["verified_replacement"]
        self.assertEqual((replacement["name"], replacement["provision"], replacement["source"]["version"]),
                         (LAW, PROVISION, VERSION))
        self.assertEqual([row[:3] for row in calls], [(LAW, PROVISION, VERSION)])
        no_fix, calls = self.invoke(fragment)
        self.assertNotIn("verified_replacement", no_fix["items"][-1]["verification"])
        self.assertEqual(calls, [])
