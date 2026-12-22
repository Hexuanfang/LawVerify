from dataclasses import asdict, replace
import json
from pathlib import Path
import unittest

import test_appeal_deadline as fixtures
from test_service import Model
from test_verify_direction_context import base, http, profile_for, unit
from test_harness import Scripted, split
from test_service import Retrieval
from evidence_harness.core.review_contracts import _ProcedureSource
from evidence_harness.core.contracts import Document, Evidence
from evidence_harness.verification.procedure_review import statement_evidence


GOLD = json.loads((Path(__file__).resolve().parents[1] / "examples" / "civil-v1-stage3-gold.json").read_text(encoding="utf-8"))


def entry(purpose, evidence_id, quote, *, necessary=False):
    return {"purpose": purpose, "source": {"evidence_id": evidence_id, "quote": quote}, "necessary": necessary}


class FirstInstanceTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.AppealDeadlineTests()
        self.case.setUp()
        fi = GOLD["first_instance"]
        self.complaint = fi["FI-01"]["complaint"]
        self.transaction = "双方签署设备买卖合同，事项为设备A货款。"
        self.correct_payment = "设备A货款已支付8000元。"
        self.wrong_payment = "设备B货款已支付8000元。"
        self.evidence_list = "证据目录：设备A合同及设备B回单。"
        self.register("complaint", "民事起诉状", self.complaint)
        self.register("transaction", "买卖合同", self.transaction, "设备A")
        self.register("correct", "银行回单", self.correct_payment, "设备A")
        self.register("incorrect", "银行回单", self.wrong_payment, "设备B")
        self.register("inventory", "证据清单", self.evidence_list)
        self.register("counterclaim", "民事反诉状", fi["FI-02"]["counterclaim"], "仓储费")

    def register(self, identifier, kind, text, matter=""):
        self.case.register(identifier, kind, text)
        authority = self.case.authority
        scope = replace(authority.materials[identifier], matter=matter)
        self.case.authority = replace(authority, materials=authority.materials | {identifier: scope})

    def invoke(self, rows, evidence, *, batch=False, caption=""):
        fragment = "\n".join(quote for quote, _ in rows.values())
        authority = replace(self.case.authority, text=caption + fragment)
        checks = {key: {**unit(authority, quote, issue=key),
                        "requirements": [{"requirement_id": "source", "purpose": "核对原文",
                                          "kinds": ["民事起诉状", "民事反诉状", "买卖合同", "银行回单"]}]}
                  for key, (quote, _) in rows.items()}
        profile = profile_for(authority, checks) | {"first_instance": {
            "approved": True, "snapshot": asdict(authority.snapshot),
            "checks": {key: raw for key, (_, raw) in rows.items()},
        }}
        inputs = {"fragment": fragment, "initial_evidence": [{"evidence_id": key} for key in evidence],
                  "review_check_ids": list(rows)}
        request = base(self.case.fixture, stage="first_instance") | (
            {"items": [{"fragment_id": "fi", **inputs}]} if batch else inputs)
        model = Model()
        code, result = http(self.case.fixture, authority, request, profile, settings=self.case.settings, model=model)
        self.assertEqual(code, 200, result)
        self.assertEqual(model.calls, [])
        item = result["items"][0] if batch else result
        return item["review"]["first_instance"]["checks"]

    def test_fi_01_action_and_same_matter_sources(self):
        gold = GOLD["first_instance"]["FI-01"]
        inputs = {"claim": (self.complaint, {
                      "actor": "合成甲", "opponent": "合成乙", "role": "PLAINTIFF", "matter": "设备A",
                      "sources": [entry("transaction", "transaction", self.transaction),
                                  entry("payment", "complaint", self.complaint, necessary=True),
                                  entry("payment", "incorrect", self.wrong_payment, necessary=True),
                                  entry("evidence_list", "inventory", self.evidence_list, necessary=True),
                                  entry("payment", "correct", self.correct_payment, necessary=True)],
                  }),
                  "defense": (gold["defense"], {
                      "actor": "合成乙", "opponent": "合成甲", "role": "DEFENDANT", "matter": "设备A",
                      "sources": [entry("original_claim", "complaint", self.complaint)],
                  })}
        evidence = ("complaint", "transaction", "incorrect", "inventory", "correct")
        result = self.invoke(inputs, evidence)
        self.assertEqual([row["filing_type"] for row in result], [gold["claim_type"], gold["defense_type"]])
        self.assertEqual([item["evidence_id"] for item in result[0]["references"]], ["transaction", "inventory", "correct"])
        self.assertEqual(result[1]["references"][0]["quote"], self.complaint)
        self.assertEqual(result, self.invoke(inputs, evidence, batch=True))
        only_caption = {"claim": ("诉讼请求：判令被告支付设备货款。", inputs["claim"][1])}
        caption = "民事起诉状\n原告：合成甲\n被告：合成乙\n"
        identified, = self.invoke(only_caption, evidence, caption=caption)
        self.assertEqual(identified["filing_type"], "COMPLAINT")
        inconsistent, = self.invoke(only_caption, evidence, caption=caption.replace("原告：合成甲", "原告：另一人"))
        self.assertEqual(inconsistent["code"], "ROLE_ACTION_UNCONFIRMED")
        missing = self.invoke(inputs, evidence[:-1])
        self.assertEqual(missing[0]["missing_sources"], ["payment"])
        self.assertEqual(missing[1], result[1])

    def test_fi_02_independent_relief_is_separate_from_defense_and_recital(self):
        gold = GOLD["first_instance"]["FI-02"]
        common = {"actor": "合成乙", "opponent": "合成甲", "role": "DEFENDANT"}
        original = entry("original_claim", "complaint", self.complaint)
        inputs = {"defense": (gold["defense"], common | {"matter": "设备A", "sources": [original]}),
                  "counterclaim": (gold["counterclaim"], common | {
                      "matter": "仓储费", "sources": [original, entry("counterclaim_filing", "counterclaim", gold["counterclaim"])],
                  }),
                  "recital": (gold["reported"], common | {"matter": "仓储费", "sources": [original]})}
        rows = self.invoke(inputs, ("complaint", "counterclaim"))
        self.assertEqual([row["code"] for row in rows], gold["expected"])
        self.assertEqual(rows[1]["anchor"]["quote"], gold["counterclaim"])
        missing = self.invoke(inputs, ("complaint",))
        self.assertEqual(missing[1]["code"], "COUNTERCLAIM_MATERIAL_MISSING")
        self.assertEqual(missing[1]["missing_sources"], ["counterclaim_filing"])
        self.assertEqual(missing[0], rows[0])

    def test_dedicated_complaint_can_only_be_read_by_filing_review(self):
        complaint = self.case.settings.catalog.initial["complaint"]
        authority = self.case.authority
        material = authority.materials["complaint"]
        self.case.authority = replace(authority,
                                      materials={key: value for key, value in authority.materials.items() if key != "complaint"},
                                      procedure_sources={"complaint": _ProcedureSource(complaint, material)})
        catalog = self.case.settings.catalog
        self.case.settings = replace(self.case.settings, catalog=replace(
            catalog, by_path={key: value for key, value in catalog.by_path.items() if value.document_id != "complaint"},
            initial={key: value for key, value in catalog.initial.items() if key != "complaint"}))
        gold = GOLD["first_instance"]["FI-01"]
        row, = self.invoke({"defense": (gold["defense"], {
            "actor": "合成乙", "opponent": "合成甲", "role": "DEFENDANT", "matter": "设备A",
            "sources": [entry("original_claim", "complaint", self.complaint)],
        })}, ())
        self.assertEqual(row["verdict"], "SUPPORTED")
        self.assertEqual(row["references"][0]["relation"], "CONTEXT")
        self.assertEqual(row["references"][0]["document_id"], "complaint")

    def test_dedicated_answer_is_context_for_first_instance_comparison(self):
        text = "民事答辩状\n被告：合成乙\n原告：合成甲\n答辩请求：驳回合成甲的诉讼请求。"
        document = Document("answer", "1", "procedure/answer")
        answer = Evidence("procedure-answer", document, {"paragraph": "答辩正文"}, text)
        self.case.authority = replace(self.case.authority, procedure_sources={"procedure-answer": _ProcedureSource(
            answer, replace(self.case.authority.materials["complaint"], document=document, kind="民事答辩状"))})
        row, = self.invoke({"claim": (self.complaint, {
            "actor": "合成甲", "opponent": "合成乙", "role": "PLAINTIFF", "matter": "设备A",
            "sources": [entry("transaction", "transaction", self.transaction), entry("original_defense", "procedure-answer", text)],
        })}, ("transaction",))
        self.assertEqual(row["verdict"], "SUPPORTED")
        self.assertEqual(row["references"][-1]["evidence_id"], "procedure-answer")
        self.assertEqual(row["references"][-1]["relation"], "CONTEXT")

    def test_party_statements_do_not_enter_ordinary_initial_or_supplement(self):
        authority = replace(self.case.authority, text=self.correct_payment)
        catalog = self.case.settings.catalog
        statement_ids = ("complaint", "inventory")
        model = Scripted(split(self.correct_payment, (self.correct_payment,)))
        search = Retrieval([catalog.initial[key] for key in statement_ids])
        request = base(self.case.fixture, stage="first_instance", fragment=self.correct_payment,
                       initial_evidence=[{"evidence_id": key} for key in statement_ids])
        code, result = http(self.case.fixture, authority, request, {}, settings=self.case.settings, model=model, search=search)
        self.assertEqual(code, 200, result)
        self.assertEqual([stage for stage, _, _ in model.calls], ["split"])
        self.assertTrue(search.queries)
        claim, = result["evidence"]["claims"]
        self.assertEqual(claim["references"], [])
        self.assertEqual(claim["verdict"], "NOT_FOUND")

    def test_mixed_source_blocks_only_procedural_pages_and_unlocated_excerpts(self):
        authority = self.case.authority
        raw = self.case.settings.catalog.initial["correct"]
        document = raw.document
        first = Evidence("procedure-1", document, {"location": {"pages": [1], "position": "第1页"}}, self.complaint)
        authority = replace(authority, procedure_sources={"procedure-1": _ProcedureSource(
            first, replace(authority.materials["correct"], kind="民事起诉状"))})
        self.assertTrue(statement_evidence(authority, Evidence("bad", document, {"page": 1}, self.complaint)))
        self.assertTrue(statement_evidence(authority, Evidence("cross-page", document, {"location": {"pages": [1, 2]}}, self.complaint)))
        self.assertTrue(statement_evidence(authority, Evidence("unknown", document, {"paragraph": "待定位"}, self.complaint)))
        self.assertFalse(statement_evidence(authority, Evidence("original", document, {"page": 2}, self.correct_payment)))
        legacy = Evidence("legacy", Document("legacy", "1", "1/被告质证意见.docx"), {"page": 1}, self.complaint)
        self.assertTrue(statement_evidence(None, legacy))
