from dataclasses import asdict, replace
import json
from pathlib import Path
import unittest

import test_appeal_deadline as deadline
import test_service as fixtures
from test_verify_direction_context import base, http, profile_for, unit
from test_verify_direction_case_search import PUBLIC_NUMBER, SearchSource, activate
from test_verify_direction_reasoning import ArgumentFixture


GOLD = json.loads((Path(__file__).resolve().parents[1] / "examples" / "civil-v1-gold.json").read_text(encoding="utf-8"))
APPEAL = GOLD["appeal"]
CASES = APPEAL["cases"]


class AppealComparisonTests(unittest.TestCase):
    def setUp(self):
        self.case = deadline.AppealDeadlineTests()
        self.case.setUp()
        self.case.register("original", "民事判决书", "\n".join([
            f"案号：{APPEAL['number']}", "本院认为：双方争议在付款。",
            "判决如下：", APPEAL["principal"], APPEAL["interest"], APPEAL["dismissal"]
        ]))
        self.original = {
            "evidence_id": "original", "complete": True, "items": [
                {"id": "p1", "matter": "货款", "quote": APPEAL["principal"],
                 "values": {"outcome": "支付", "amount": "80,000", "party": "合成甲", "beneficiary": "合成乙"}},
                {"id": "p2", "matter": "利息", "quote": APPEAL["interest"], "values": {"amount": "3,000"}},
                {"id": "p3", "matter": "其余请求", "quote": APPEAL["dismissal"], "values": {"outcome": "驳回"}},
            ],
        }

    def invoke(self, rows, ids=("original",), *, decision=None, batch=False, period=False, model=None, tail="",
               expected_http=200):
        quotes = [quote for quote, _ in rows.values()]
        fragment = "\n".join([*quotes, *([deadline.PENDING] if period else []), *([tail] if tail else [])])
        prefix = f"民事上诉状\n上诉人：{deadline.PARTY}\n原审案号：{APPEAL['number']}\n"
        authority = replace(self.case.authority, text=prefix + fragment)
        checks = {key: unit(authority, quote, issue=key, kind="民事判决书")
                  for key, (quote, _) in rows.items()}
        profile = profile_for(authority, checks) | self.case.profile | {"appeal_comparison": {
            "approved": True, "snapshot": asdict(authority.snapshot), "original_number": APPEAL["number"],
            "decision": decision or {"original": self.original},
            "checks": {key: value for key, (_, value) in rows.items()},
        }}
        inputs = {"fragment": fragment,
                  "initial_evidence": [{"evidence_id": item} if isinstance(item, str) else item for item in ids],
                  "review_check_ids": list(rows)}
        chosen_model = model or fixtures.Model()
        request = base(self.case.fixture, stage="second_instance") | (
            {"items": [{"fragment_id": "p2", **inputs}]} if batch else inputs)
        status, body = http(self.case.fixture, authority, request, profile, settings=self.case.settings, model=chosen_model)
        self.assertEqual(status, expected_http, body)
        if model is None:
            self.assertEqual(chosen_model.calls, [])
        return body["items"][0] if batch else body

    def comparison(self, result):
        return result["review"]["appeal_comparison"]["checks"]

    def test_ap_01_original_disposition_exact_match(self):
        gold = CASES["AP-01"]
        rows = {"a": (gold["quote"], {"kind": "statement", "targets": ["p1"], "values":
                                     {"outcome": "支付", "amount": "80,000", "party": "合成甲"}})}
        single = self.invoke(rows)
        row, = self.comparison(single)
        self.assertEqual(row["code"], gold["expected"])
        self.assertEqual(row["anchor"]["quote"], gold["quote"])
        source = row["relations"][0]["original"]
        self.assertEqual(source["quote"], APPEAL["principal"])
        self.assertEqual(source["document_version"], "v1")
        raw = self.case.settings.catalog.initial["original"].text
        self.assertEqual(raw[source["start"]:source["end"]], source["quote"])
        self.assertEqual(self.comparison(single), self.comparison(self.invoke(rows, batch=True)))
        self.assertEqual(single["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")

    def test_ap_02_misstatement_and_requested_change(self):
        gold = CASES["AP-02"]
        result = self.invoke({
            "quote": (gold["quote"], {"kind": "statement", "targets": ["p1"], "values": {"outcome": "驳回"}}),
            "request": (gold["request"], {"kind": "change_request", "targets": ["p1"], "values": {"outcome": "驳回"}}),
        })
        rows = self.comparison(result)
        self.assertEqual([row["code"] for row in rows], gold["expected"])
        self.assertEqual([row["verdict"] for row in rows], ["CONTRADICTED", "SUPPORTED"])
        self.assertEqual(result["conclusion"]["status"], "REVIEW_REQUIRED")

    def test_ap_03_multiple_targets_and_missing_disambiguation(self):
        gold = CASES["AP-03"]
        result = self.invoke({
            "explicit": (gold["quote"], {"kind": "change_request", "targets": ["p1", "p2"]}),
            "unclear": (gold["unidentified"], {"kind": "change_request"}),
        })
        first, second = self.comparison(result)
        self.assertEqual([first["code"], second["code"]], gold["expected"])
        self.assertEqual([row["item_id"] for row in first["relations"]], ["p1", "p2"])
        self.assertEqual(second["candidate_ids"], ["p1", "p2", "p3"])

    def test_ap_04_missing_original_other_docket_and_anchored_correction(self):
        gold = CASES["AP-04"]
        rows = {"a": (gold["quote"], {"kind": "statement", "targets": ["p1"], "values": {"amount": "70,000"}})}
        stale = f"案号：{APPEAL['number']}\n本院认为：\n{APPEAL['principal']}"
        self.case.register("old", "民事判决书", stale)
        self.assertEqual(self.comparison(self.invoke(rows, ("old",)))[0]["code"], gold["expected"][0])
        unverified = self.original | {"evidence_id": "old"}
        self.assertEqual(self.comparison(self.invoke(rows, ("old",), decision={"original": unverified}))[0]["code"],
                         "MISSING_DISPOSITION")
        self.case.register("wrong-case", "民事判决书", stale.replace(APPEAL["number"], "（2025）沪0101民初999号"))
        mismatched = self.original | {"evidence_id": "wrong-case"}
        self.assertEqual(self.comparison(self.invoke(rows, ("wrong-case",), decision={"original": mismatched}))[0]["code"],
                         "ORIGINAL_CASE_MISMATCH")
        stale_version = self.case.settings.catalog.initial["original"].public() | {"document_version": "v0"}
        self.assertEqual(self.invoke(rows, (stale_version,), expected_http=400)["error"], "UNVERIFIED_INITIAL_EVIDENCE")
        self.case.register("correction", "补正裁定书", f"原审案号：{APPEAL['number']}\n补正如下：\n{APPEAL['corrected']}")
        correction = {"evidence_id": "correction", "complete": True, "items": [
            {"id": "p1", "matter": "货款", "quote": APPEAL["corrected"], "values": {"amount": "70,000"}}]}
        result = self.invoke(rows, ("original", "correction"), decision={"original": self.original, "correction": correction})
        row, = self.comparison(result)
        self.assertEqual(row["code"], gold["expected"][1])
        self.assertEqual(row["relations"][0]["superseded"]["quote"], APPEAL["principal"])
        self.assertEqual(row["relations"][0]["original"]["quote"], APPEAL["corrected"])

    def test_ap_05_new_evidence_and_additional_request_kept_separate(self):
        gold = CASES["AP-05"]
        self.case.register("payment", "银行回单", "案涉货款支付1,000元。")
        self.case.register("agreed", "当事人同意记录", "双方同意二审审理新增请求。")
        rows = {
            "money": (gold["quote"], {"kind": "new_evidence", "targets": ["p1"],
                                     "sources": [{"evidence_id": "payment", "quote": "案涉货款支付1,000元。"}]}),
            "new": (gold["additional"], {"kind": "new_request",
                                         "sources": [{"evidence_id": "agreed", "quote": "双方同意二审审理新增请求。"}]}),
        }
        with_record = self.comparison(self.invoke(rows, ("original", "payment", "agreed")))
        without = self.comparison(self.invoke(rows, ("original", "payment")))
        self.assertEqual([row["code"] for row in with_record], gold["expected"])
        self.assertTrue(with_record[1]["prerequisites_available"])
        self.assertEqual(with_record[1]["references"][0]["evidence_id"], "agreed")
        self.assertFalse(without[1]["prerequisites_available"])
        self.assertEqual(without[0], with_record[0])

    def test_ap_06_opponent_attribution_and_separate_deadline(self):
        gold = CASES["AP-06"]
        self.case.register("other-party", "送达回证", deadline.RECEIPT.replace(deadline.PARTY, "他人"))
        rows = {"reply": (gold["quote"], {"kind": "opponent_request", "targets": ["p1"]})}
        for receipt in ("service-p1", None, "other-party"):
            with self.subTest(receipt=receipt):
                ids = ["original", "judgment-p1", *([receipt] if receipt else [])]
                output = self.invoke(rows, ids, period=True)
                row, = self.comparison(output)
                self.assertEqual((row["code"], row["role"]), (gold["expected"], "OPPONENT"))
                claim, = output["evidence"]["claims"]
                if receipt == "service-p1":
                    self.assertEqual(claim["verdict"], "SUPPORTED")
                    self.assertIn(gold["deadline"], claim["reason"])
                else:
                    self.assertEqual(claim["verdict"], "INDETERMINATE")
                    self.assertNotIn(gold["deadline"], claim["reason"])

    def test_procedural_material_and_case_number_stay_local_in_mixed_request(self):
        gold = CASES["AP-01"]
        tail = f"原审案号{APPEAL['number']}。另有普通说明。"
        ordinary = "另有普通说明。"
        checks = self

        class ObservedModel(fixtures.Model):
            def call(self, stage, payload, timeout):
                checks.assertEqual(stage, "split")
                checks.assertGreater(timeout, 0)
                checks.assertLessEqual(timeout, 30)
                self.calls.append(stage)
                content = payload["fragment"]
                checks.assertNotIn(APPEAL["number"], content)
                checks.assertNotIn(gold["quote"], content)
                start = content.index(ordinary)
                return {"claims": [], "excluded_spans": [{"start": start, "end": start + len(ordinary),
                        "quote": ordinary, "reason": "普通说明"}], "overflow": False}

        rows = {"a": (gold["quote"], {"kind": "statement", "targets": ["p1"], "values": {"amount": "80,000"}})}
        model = ObservedModel()
        result = self.invoke(rows, model=model, tail=tail)
        self.assertEqual(model.calls, ["split"])
        self.assertEqual(self.comparison(result)[0]["code"], "MATCH")
        self.assertEqual(result["legal_references"]["items"], [])

    def test_origin_case_is_removed_from_public_case_leads_in_the_same_issue(self):
        scenario = ArgumentFixture()
        scenario.payload["stage"] = "second_instance"
        activate(scenario.profile)
        scenario.profile["appeal_comparison"] = {
            "approved": True, "snapshot": asdict(scenario.authority.snapshot), "original_number": APPEAL["number"],
            "decision": {"original": self.original},
            "checks": {"c2": {"kind": "change_request", "targets": ["p1"]}},
        }

        class Source(SearchSource):
            def search_cases(self, query, *, timeout):
                attempts, rows = super().search_cases(query, timeout=timeout)
                return attempts, rows + [{"provider": "yuandian", "case_number": APPEAL["number"]}]

        status, data = scenario.result(source=Source())
        self.assertEqual(status, 200)
        comparison = data["review"]["issues"][0]["case_comparison"]
        self.assertEqual([lead["case_number"] for lead in comparison["directions"]["supporting"]["candidates"]],
                         [PUBLIC_NUMBER])
        self.assertEqual(comparison["directions"]["adverse"]["candidates"], [])
