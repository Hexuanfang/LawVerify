import unittest
from dataclasses import replace

import test_service as fixtures
from evidence_harness.core.contracts import Document, Evidence
from evidence_harness.service import VERIFY_PATH
from evidence_harness.verify import Verification
from test_batch import assessment as batch_assessment
from test_harness import FIRST, Scripted, span


NUMBER = "（2025）沪0101民初100号"
PARTY = "合成甲"
PENDING = "上诉期限：待核验"
JUDGMENT = f"合成一审法院民事判决书\n案号：{NUMBER}\n裁判类型：民事判决书\n可上诉：是\n判决如下：被告向原告支付借款。"
RECEIPT = (f"合成一审法院送达回证\n案号：{NUMBER}\n受送达人：{PARTY}\n送达文书：民事判决书\n"
           "送达方式：直接送达\n签收状态：已签收\n送达日期：2025-05-16")


class AppealDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()
        self.settings = self.fixture.settings
        self.authority = self.fixture.authority
        self.document = f"民事上诉状\n上诉人：{PARTY}\n原审案号：{NUMBER}\n上诉请求：撤销原审判决。\n{PENDING}"
        self.authority = replace(self.authority, text=self.document)
        self.register("judgment-p1", "民事判决书", JUDGMENT)
        self.register("service-p1", "送达回证", RECEIPT)
        self.profile = {"appeal_deadline": {
            "document_type": "appeal", "scope": "ordinary_domestic_civil",
            "rule": {"rule_id": "cn-civil-appeal-85-171", "version": self.authority.snapshot.rule_version,
                     "authority_url": "https://ipc.court.gov.cn/zh-cn/news/view-6231.html",
                     "effective_from": "2024-01-01", "effective_until": "2025-12-31",
                     "days": {"民事判决书": 15, "民事裁定书": 10}},
            "calendar": {"version": "cn-2025-dragon-boat-fixture", "from": "2025-05-31", "until": "2025-06-06",
                         "closed_dates": ["2025-05-31", "2025-06-01", "2025-06-02"]},
        }}

    def register(self, evidence_id, kind, text):
        document = Document(evidence_id, "v1", f"{evidence_id}.txt")
        excerpt = Evidence(evidence_id, document, {"line_start": 1, "line_end": len(text.splitlines())}, text)
        catalog = self.settings.catalog
        self.settings = replace(self.settings, catalog=replace(catalog, by_path={**catalog.by_path, document.path: document},
                                initial={**catalog.initial, evidence_id: excerpt}))
        prototype = next(iter(self.authority.materials.values()))
        self.authority = replace(self.authority, materials={**self.authority.materials, document.document_id:
                                 replace(prototype, document=document, kind=kind)})

    def invoke(self, text=PENDING, ids=("judgment-p1", "service-p1"), *, batch_item=None, model=None):
        procedure = {key: self.fixture.payload[key] for key in ("schema_version", "snapshot", "track")}
        deadline = {"fragment": text, "initial_evidence": [{"evidence_id": value} for value in ids]}
        if batch_item is not None:
            deadline = {"items": [{"fragment_id": "deadline", **deadline}, batch_item]}
        search = fixtures.Retrieval()
        model = model or Scripted()
        verifier = Verification(self.settings, model, search)
        with fixtures.listen(verifier, self.authority, self.fixture.token, review_profile=self.profile) as port:
            code, value = fixtures.call(port, "POST", VERIFY_PATH, token=self.fixture.token,
                                         payload=procedure | {"stage": "second_instance", **deadline})
        self.assertEqual(code, 200)
        self.assertEqual(search.queries, [])
        if batch_item is None:
            self.assertEqual(model.calls, [])
        return value

    def test_signed_receipt_recalculates_trial_judgment_and_holiday_roll_forward(self):
        result = self.invoke()
        self.assertEqual(result["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")
        claim, = result["evidence"]["claims"]
        self.assertEqual(claim["verdict"], "SUPPORTED")
        self.assertEqual(claim["quote"], PENDING)
        self.assertIn("按 15 日计算至 2025-05-31", claim["reason"])
        self.assertIn("休假顺延至 2025-06-03", claim["reason"])
        self.assertEqual([row["evidence_id"] for row in claim["references"]], ["judgment-p1", "service-p1"])
        for row in claim["references"]:
            raw = self.settings.catalog.initial[row["evidence_id"]].text
            self.assertEqual(raw[row["start"]:row["end"]], row["quote"])

    def test_missing_or_wrong_recipient_only_reports_receipt_gap(self):
        self.register("other-party", "送达回证", RECEIPT.replace(PARTY, "合成乙"))
        self.register("other-case", "送达回证", RECEIPT.replace(NUMBER, "（2025）沪0101民初200号"))
        for ids in (("judgment-p1",), ("judgment-p1", "other-party"), ("judgment-p1", "other-case")):
            with self.subTest(ids=ids):
                result = self.invoke(ids=ids)
                self.assertEqual(result["conclusion"]["status"], "REVIEW_REQUIRED")
                claim, = result["evidence"]["claims"]
                self.assertEqual(claim["verdict"], "INDETERMINATE")
                self.assertEqual(claim["missing"], ["缺少该上诉人签收对应一审裁判的有效送达回证。"])
                self.assertEqual(claim["reason"], claim["missing"][0])
                self.assertEqual(claim["references"], [])
                self.assertNotIn("2025-06-03", str(result))

    def test_conflicting_receipts_and_calendar_gap_leave_deadline_unset(self):
        self.register("other-date", "送达回证", RECEIPT.replace("2025-05-16", "2025-05-17"))
        result = self.invoke(ids=("judgment-p1", "service-p1", "other-date"))
        self.assertIn("日期不一致", result["evidence"]["claims"][0]["reason"])
        self.assertNotIn("2025-06-03", str(result))
        self.profile["appeal_deadline"]["calendar"]["until"] = "2025-06-02"
        result = self.invoke()
        self.assertIn("已核休假日历", result["evidence"]["claims"][0]["reason"])
        self.assertNotIn("2025-06-03", str(result))

    def test_wrong_stated_deadline_conflicts_and_a_partial_line_is_rejected(self):
        wrong = "上诉期限：2025-06-02"
        self.authority = replace(self.authority, text=self.document.replace(PENDING, wrong))
        result = self.invoke(wrong)
        self.assertEqual(result["conclusion"]["status"], "REVIEW_REQUIRED")
        claim, = result["evidence"]["claims"]
        self.assertEqual(claim["verdict"], "CONTRADICTED")
        self.assertIn("2025-06-03", claim["reason"])
        self.authority = replace(self.authority, text=self.document.replace(PENDING, wrong + "暂定"))
        result = self.invoke(wrong)
        self.assertEqual(result["evidence"]["claims"][0]["verdict"], "INDETERMINATE")
        self.assertNotIn("2025-06-03", str(result))

    def test_mixed_batch_keeps_order_and_the_other_item_calls_model_at_most_30_seconds(self):
        self.authority = replace(self.authority, text=self.document + "\n" + FIRST)
        source = {"evidence_id": "b2e1", "spans": [{"span_id": "b2e1s1"}]}
        fact = {"fragment_id": "b2", "overflow": False, "excluded_spans": [],
                "claims": [span(FIRST, FIRST, statement=FIRST, assessment=batch_assessment([source], source))]}
        model = Scripted({"items": [fact]})
        result = self.invoke(batch_item={"fragment_id": "fact", "fragment": FIRST,
                                        "initial_evidence": [{"evidence_id": "receipt-1"}]}, model=model)
        self.assertEqual([item["fragment_id"] for item in result["items"]], ["deadline", "fact"])
        self.assertEqual([item["conclusion"]["status"] for item in result["items"]], ["ALL_CHECKED_SUPPORTED"] * 2)
        ((stage, payload, timeout),) = model.calls
        self.assertEqual(stage, "batch_initial")
        self.assertEqual(len(payload["items"]), 1)
        self.assertLessEqual(timeout, 30.0)

    def test_appealable_ruling_uses_its_own_period(self):
        self.register("ruling", "民事裁定书", JUDGMENT.replace("民事判决书", "民事裁定书"))
        self.register("ruling-service", "送达回证", RECEIPT.replace("民事判决书", "民事裁定书"))
        self.profile["appeal_deadline"]["calendar"]["from"] = "2025-05-26"
        result = self.invoke(ids=("ruling", "ruling-service"))
        self.assertIn("按 10 日计算至 2025-05-26", result["evidence"]["claims"][0]["reason"])
