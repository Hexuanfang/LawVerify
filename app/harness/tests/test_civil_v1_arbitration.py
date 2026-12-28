from dataclasses import asdict, replace
import unittest

import test_appeal_deadline as fixture
import test_service as fixtures
from test_civil_v1_appeal import GOLD
from test_verify_direction_context import base, http, profile_for, unit


GOLD_AR = GOLD["arbitration"]
CASES = GOLD_AR["cases"]
INSTITUTION = "合成仲裁委员会"
PARTIES = ["合成甲", "合成乙"]
DOCKET = "合成仲裁2026-01"


def source(identity, quote):
    return {"evidence_id": identity, "quote": quote}


class ArbitrationReviewTests(unittest.TestCase):
    def setUp(self):
        self.case = fixture.AppealDeadlineTests()
        self.case.setUp()
        self.case.register("agreement", "仲裁协议", GOLD_AR["agreement"])
        self.case.register("amendment", "仲裁补充协议", GOLD_AR["amendment"])
        self.case.register("alternate", "仲裁协议", GOLD_AR["alternate_agreement"])
        self.agreement = {"id": "agreement", "source": source("agreement", GOLD_AR["agreement"]),
                          "institution": INSTITUTION, "parties": PARTIES, "matters": ["设备买卖"]}
        self.request = {"kind": "claim", "institution": INSTITUTION, "parties": PARTIES, "matter": "设备买卖"}

    def invoke(self, rows, ids, *, agreements=None, rules=(), batch=False):
        fragment = "\n".join(quote for quote, _ in rows.values())
        authority = replace(self.case.authority, text="合成仲裁文书\n" + fragment)
        checks = {key: unit(authority, quote, issue=key, kind="仲裁协议") for key, (quote, _) in rows.items()}
        profile = profile_for(authority, checks) | {"arbitration": {
            "approved": True, "snapshot": asdict(authority.snapshot),
            "agreements": [self.agreement] if agreements is None else agreements, "rules": list(rules),
            "checks": {key: value for key, (_, value) in rows.items()},
        }}
        inputs = {"fragment": fragment, "initial_evidence": [{"evidence_id": key} for key in ids],
                  "review_check_ids": list(rows)}
        request = base(self.case.fixture, track="arbitration", stage="final_award") | (
            {"items": [{"fragment_id": "arbitration", **inputs}]} if batch else inputs)
        model = fixtures.Model()
        status, body = http(self.case.fixture, authority, request, profile, settings=self.case.settings, model=model)
        self.assertEqual(status, 200, body)
        self.assertEqual(model.calls, [])
        result = body["items"][0] if batch else body
        return result["review"]["arbitration"]["checks"]

    def test_ar_01_agreement_parties_institution_matter_and_batch(self):
        gold = CASES["AR-01"]
        rows = {"target": (gold["quote"], self.request)}
        first, = self.invoke(rows, ("agreement",))
        self.assertEqual(first["code"], gold["expected"])
        self.assertEqual(first["parties"], PARTIES)
        self.assertEqual(first["matters"], ["设备买卖"])
        self.assertEqual(first["references"][0]["quote"], GOLD_AR["agreement"])
        self.assertEqual(first["anchor"]["quote"], gold["quote"])
        self.assertEqual(self.invoke(rows, ("agreement",), batch=True), [first])

    def test_ar_02_agreement_missing_or_requested_institution_conflicts(self):
        gold = CASES["AR-02"]
        rows = {"target": (gold["quote"], self.request | {"institution": "另一仲裁委员会"})}
        missing, = self.invoke(rows, ())
        conflict, = self.invoke(rows, ("agreement",))
        self.assertEqual([missing["code"], conflict["code"]], gold["expected"])
        self.assertEqual(conflict["verdict"], "CONTRADICTED")

    def test_ar_03_counterclaim_and_anchored_amendment(self):
        gold = CASES["AR-03"]
        rows = {"original": (CASES["AR-01"]["quote"], self.request),
                "counterclaim": (gold["quote"], {"kind": "counterclaim", "parties": PARTIES, "matter": "仓储"})}
        baseline = self.invoke(rows, ("agreement",))
        amendment = self.agreement | {"id": "amendment", "source": source("amendment", GOLD_AR["amendment"]),
                                      "matters": ["设备买卖", "仓储"], "supersedes": "agreement"}
        expanded = self.invoke(rows, ("agreement", "amendment"), agreements=[self.agreement, amendment])
        self.assertEqual([baseline[1]["code"], expanded[1]["code"]], gold["expected"])
        self.assertEqual(expanded[1]["request_kind"], "COUNTERCLAIM")
        self.assertEqual(expanded[1]["references"][0]["evidence_id"], "amendment")
        self.assertTrue(all(result[0]["code"] == "AGREEMENT_MATCH" for result in (baseline, expanded)))
        partial = self.invoke({"counterclaim": rows["counterclaim"]}, ("agreement", "amendment"),
                              agreements=[self.agreement, amendment])
        self.assertEqual([row["check_id"] for row in partial], ["counterclaim"])
        self.assertEqual(partial[0]["code"], "AGREEMENT_MATCH")

    def rule(self, identity, first, last, days, *, institution=INSTITUTION):
        clause = f"答辩期限：自通知送达次日起{days}日（自然日，节假日不顺延）。"
        self.case.register(identity, "机构仲裁规则",
                           f"仲裁机构：{institution}\n规则版本：{identity}\n生效日期：{first}\n{clause}")
        return {"source": source(identity, clause), "institution": institution, "version": identity,
                "from": first, "until": last, "period": "答辩期限", "days": days}

    def test_ar_04_notice_rule_version_and_independent_period(self):
        gold = CASES["AR-04"]
        old = self.rule("old", "2025-01-01", "2026-04-01", 10)
        new = self.rule("new", "2026-04-01", "2027-01-01", 15)
        wrong = self.rule("wrong", "2026-01-01", "2027-01-01", 20, institution="另一仲裁委员会")
        notice = f"仲裁案号：{DOCKET}\n仲裁机构：{INSTITUTION}\n送达对象：合成乙\n送达日期：2026-04-01"
        self.case.register("notice", "仲裁答辩通知书", notice)
        rows = {"deadline": (gold["quote"], {
            "kind": "period", "institution": INSTITUTION, "recipient": "合成乙", "case_number": DOCKET,
            "notice": source("notice", "送达日期：2026-04-01"), "period": "答辩期限",
        })}
        computed, = self.invoke(rows, ("notice", "old", "new"), rules=[old, new])
        invalid, = self.invoke(rows, ("notice", "wrong"), rules=[wrong])
        missing, = self.invoke(rows, ("new",), rules=[new])
        self.assertEqual([computed["code"], invalid["code"], missing["code"]], gold["expected"])
        self.assertEqual(computed["deadline"], "2026-04-16")
        self.assertEqual(computed["rule_version"], "new")
        self.assertEqual([ref["evidence_id"] for ref in computed["references"]], ["notice", "new"])
        self.assertNotIn("deadline", invalid)
        self.assertNotIn("deadline", missing)
        overlap = self.rule("overlap", "2026-03-01", "2026-05-01", 12)
        ambiguous, = self.invoke(rows, ("notice", "new", "overlap"), rules=[new, overlap])
        self.assertEqual(ambiguous["code"], "RULE_VERSION_UNCONFIRMED")

    def test_ar_05_competing_terms_and_objection_order(self):
        gold = CASES["AR-05"]
        self.case.register("submission", "仲裁异议提交记录", f"仲裁案号：{DOCKET}\n提交日期：2026-04-01")
        self.case.register("hearing", "仲裁庭审记录", f"仲裁案号：{DOCKET}\n首次开庭日期：2026-04-02")
        alternate = self.agreement | {"id": "alternate", "institution": "另一仲裁委员会",
                                      "source": source("alternate", GOLD_AR["alternate_agreement"])}
        rows = {"arbitration": (CASES["AR-01"]["quote"], self.request),
                "objection": (gold["quote"], {"kind": "objection",
                    "submission": source("submission", "提交日期：2026-04-01"),
                    "hearing": source("hearing", "首次开庭日期：2026-04-02")})}
        first, second = self.invoke(rows, ("agreement", "alternate", "submission", "hearing"),
                                    agreements=[self.agreement, alternate])
        self.assertEqual([first["code"], second["code"]], gold["expected"])
        self.assertEqual(second["timing"], "BEFORE")
        self.assertEqual(len(first["references"]), 2)

    def test_explicit_objection_order_only_for_confirmed_case(self):
        self.case.register("submission", "仲裁异议提交记录", f"仲裁案号：{DOCKET}\n提交日期：2026-04-01")
        self.case.register("hearing", "仲裁庭审记录", f"仲裁案号：{DOCKET}\n首次开庭日期：2026-04-02")
        self.case.register("same", "仲裁庭审记录", f"仲裁案号：{DOCKET}\n首次开庭日期：2026-04-01")
        for statement, number, hearing, date, verdict in [
                ("仲裁异议在首次开庭前提交", DOCKET, "hearing", "02", "SUPPORTED"),
                ("仲裁异议在首次开庭后提交", DOCKET, "hearing", "02", "CONTRADICTED"),
                ("仲裁异议在首次开庭前提交", DOCKET, "same", "01", "INDETERMINATE"),
                ("仲裁异议在首次开庭前提交", "其他案号", "hearing", "02", "INDETERMINATE"),
                ("仲裁异议在首次开庭前提交，故仲裁协议无效", DOCKET, "hearing", "02", "INDETERMINATE")]:
            with self.subTest(statement=statement, number=number, hearing=hearing):
                entry = {"kind": "objection", "case_number": number,
                         "submission": source("submission", "提交日期：2026-04-01"),
                         "hearing": source(hearing, "首次开庭日期：2026-04-" + date)}
                result, = self.invoke({"objection": (statement, entry)}, ("submission", hearing))
                self.assertEqual(result["verdict"], verdict)

    def test_ar_06_outside_scope_and_independent_checked_claim(self):
        gold = CASES["AR-06"]
        for scope in ("AWARD_REVIEW", "LABOR", "FOREIGN"):
            with self.subTest(scope=scope):
                texts = {"AWARD_REVIEW": gold["quote"], "LABOR": "劳动仲裁申请书。", "FOREIGN": "涉外仲裁申请书。"}
                original, outside = self.invoke({"claim": (CASES["AR-01"]["quote"], self.request),
                                                "outside": (texts[scope], {"kind": "outside", "scope": scope})},
                                               ("agreement",))
                self.assertEqual(outside["code"], gold["expected"])
                self.assertEqual(outside["scope"], scope)
                self.assertEqual(original["code"], "AGREEMENT_MATCH")

    def test_existing_first_instance_check_keeps_legacy_result(self):
        gold = GOLD["first_instance"]
        self.case.register("bank", "银行回单", gold["evidence"])
        authority = replace(self.case.authority, text=gold["fragment"])
        profile = profile_for(authority, {"payment": unit(authority, gold["fragment"], evidence_id="bank")})
        request = base(self.case.fixture, track=gold["track"], stage=gold["stage"], fragment=gold["fragment"],
                       initial_evidence=[{"evidence_id": "bank"}], review_check_ids=["payment"])
        status, result = http(self.case.fixture, authority, request, profile, settings=self.case.settings)
        self.assertEqual((status, result["conclusion"]["status"]), (200, "ALL_CHECKED_SUPPORTED"))
        self.assertNotIn("appeal_comparison", result["review"])
        self.assertNotIn("arbitration", result["review"])
