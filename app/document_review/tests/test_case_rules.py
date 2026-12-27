import json
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from document_review.association import associate, authority_snapshot, candidate, get_json, put_json, source_catalog
from document_review.desktop import LocalParagraphMarker
from document_review.docx import read_document
from document_review.run_local import HARNESS, verify
from retrieval.doclingrag.index import Evidence, initialize, add_evidence
from retrieval.doclingrag.provenance import store_provenance
from test_review_plan import Model, PROCEDURE, unused_search
from test_screening import docx, paragraph


class RuleFixture:
    def __init__(self, root, lines, source_specs, assignments, *, procedure=PROCEDURE):
        self.work = root / "review"
        self.work.mkdir()
        self.document = root / "draft.docx"
        self.corpus = root / "materials"
        self.corpus.mkdir()
        docx(self.document, "".join(paragraph(line) for line in lines))
        index = self.work / "index.sqlite"
        with closing(sqlite3.connect(index)) as db, db:
            initialize(db)
            docs = {}
            for key, (kind, body) in source_specs.items():
                path = f"{key}.docx"
                add_evidence(db, [Evidence(path, "#/texts/0", (), body)])
                docs[path] = (key, "v1", "a" * 64)
            store_provenance(db, {"case_id": "rule-case", "snapshot_id": "s1"}, docs)
        scope, documents = source_catalog(index)
        put_json(self.work / "build.json", {"scope": scope, "corpus": str(self.corpus)})
        approved = authority_snapshot(scope, documents, read_document(self.document), None)
        self.snapshot = approved["snapshot"]
        self.snapshot["rule_version"] = "reviewed-v1"
        for material in approved["materials"]:
            material.update(kind=source_specs[material["document_id"]][0], matter="S1", subject="甲")
        auth = root / "authority.json"
        put_json(auth, approved)
        associate(self.work, self.document, LocalParagraphMarker(), procedure, approved=auth, models={})
        folder = self.work / "associated"
        inventory = get_json(folder / "coverage-inventory.json")
        blocks = get_json(folder / "connections.json")["blocks"]
        self.profile = {"direction_review": {"approved": True, "snapshot": self.snapshot, "issues": {"issue": {"title": "复算争点", "fact_ids": []}}, "checks": {}}, "facts": {}}
        self.direction = self.profile["direction_review"]
        self.evidence_ids = {}
        for key, (kind, body) in source_specs.items():
            row = candidate({"case_id": scope["case_id"], "path": f"{key}.docx", "document_id": key, "document_version": "v1", "text": body,
                             "location": {"position": "#/texts/0", "pages": []}}, documents, scope["case_id"])
            self.evidence_ids[key] = row["evidence_id"]
        self.check_ids = []
        for i, (line, key) in enumerate(zip(lines, assignments, strict=True)):
            fragment = next(row for row in blocks if row["text"] == line)
            check = f"check-{i}"
            self.check_ids.append(check)
            self.direction["checks"][check] = {"issue_id": "issue", "statement": line,
                "anchors": [inventory["fragments"][fragment["id"]] | {"quote": line}], "requirements": [
                    {"requirement_id": "source", "purpose": "核对材料具体字段", "kinds": [source_specs[key][0]],
                     "matter": "S1", "evidence_id": self.evidence_ids[key]}]}
        self.config = self.work / "policy.toml"
        self.config.write_text((HARNESS / "config.example.toml").read_text(encoding="utf-8").replace('catalog = "case.catalog.json"', 'catalog = "associated/case.catalog.json"')
            .replace('snapshot = "examples/case.snapshot.example.json"', 'snapshot = "associated/case.snapshot.json"')
            .replace('# review_profile = "review-profile.json"', 'review_profile = "profile.json"')
            .replace('allow_model_transfer = false', 'allow_model_transfer = true').replace('base_url = ""', 'base_url = "https://example.invalid"'), encoding="utf-8")

    def fact(self, identifier, i, value):
        check = self.check_ids[i]
        self.profile["facts"][identifier] = {"check_id": check, "anchor_quote": self.direction["checks"][check]["statement"], "value": value}
        self.direction["issues"]["issue"]["fact_ids"].append(identifier)

    def calculation(self, kind, target, needed, slots):
        self.profile["case_calculations"] = {"approved": True, "snapshot": self.snapshot, "checks": {"calculation": {
            "kind": kind, "issue_id": "issue", "target_check_id": self.check_ids[target],
            "required_check_ids": [self.check_ids[i] for i in needed], "input_facts": slots}}}

    def run(self, filename="final.json"):
        (self.work / "profile.json").write_text(json.dumps(self.profile, ensure_ascii=False), encoding="utf-8")
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "fixture"}), patch("document_review.run_local.search_server", unused_search), \
                patch("document_review.run_local.Qwen", return_value=Model()):
            _, output, _ = verify(self.work, self.config, 10, self.work / filename)
        return get_json(output)


class CaseRulesTests(unittest.TestCase):
    def test_p1_b01_b02_b04_b05_sale_actual_cross_batch_and_local_law(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        header = "买卖合同编号：S1\n买方：甲\n币种：CNY\n"
        contract = header + "账期起日：2025-01-01\n到期货款核定截止日：2025-03-01\n已到期货款：100.00"
        ledger = header + "覆盖起日：2025-01-01\n覆盖截止日：2025-03-01\n分配明细：\nP1|支付货款|2025-02-01|40.00"
        fixture = RuleFixture(root, ["买卖合同编号：S1", "买方：甲", "核算截止日：2025-03-01", "货款余额：70元",
                                    "已到期货款：100.00", "已分配付款40元。"],
            {"contract": ("买卖合同", contract), "ledger": ("货款分配流水", ledger)},
            ["contract", "contract", "contract", "contract", "contract", "ledger"])
        for key, index, value in (("number", 0, "S1"), ("buyer", 1, "甲"), ("cutoff", 2, "2025-03-01")):
            fixture.fact(key, index, value)
        fixture.profile["sale_balance"] = {"approved": True, "rule_id": "sale-fixture", "version": "v1", "snapshot_rule_version": "reviewed-v1",
                                            "method": "due_less_allocated_payments", "currency": "CNY"}
        fixture.calculation("sale_balance", 3, [0, 1, 2, 4, 5], {"number": "number", "buyer": "buyer", "cutoff": "cutoff"})
        citation = {"law_id": "fixture-law", "name": "合成规则", "provision": "第一条", "version": "v1", "mode": "quote", "text": "合成规则示例。"}
        fixture.direction["issues"]["issue"]["rule_ids"] = ["rule"]
        fixture.profile["applicability"] = {"rule": {"approved": True, "version": "v1", "snapshot_rule_version": "reviewed-v1", "start_fact": "cutoff",
            "conditions": [{"fact_id": "buyer", "equals": "甲"}], "exceptions": [], "windows": [{"from": "2025-01-01", "until": "2026-01-01", "citation": citation}]}}
        fixture.profile["statutes"] = {"snapshot_version": "fixture", "records": {"fixture-law": {"name": "合成规则", "provisions": {"第一条": [
            {"authority_verified": True, "detail_kind": "FULL_TEXT", "authority": "合成规则来源", "url": "https://example.invalid/law", "version": "v1", "locator": "第一条",
             "effective_from": "2025-01-01", "effective_until": "2026-01-01", "text": "合成规则示例。"}]}}}}
        receipt = fixture.run()
        self.assertEqual(len(receipt["batches"]), 2)
        result, = receipt["case_review"]["calculations"]
        self.assertEqual(result["status"], "CONTRADICTED")
        self.assertEqual((result["calculated"], result["asserted"], result["difference"]), ("60.00", "70.00", "-10.00"))
        task, = [row for row in receipt["recheck"]["tasks"] if row["action"] == "REVIEW_CONFLICT"]
        conflict, = receipt["case_review"]["professional_conflicts"]
        self.assertEqual(conflict["skills"], ["S1", "S4"])
        self.assertEqual((task["check_id"], task["action"]), ("check-3", "REVIEW_CONFLICT"))
        self.assertEqual(task["anchors"][0]["quote"], "货款余额：70元")
        self.assertEqual(receipt["case_review"]["status"], "PARTIAL")
        issue, = receipt["case_review"]["issues"]
        self.assertEqual(issue["applicability"][0]["status"], "REVIEWED_RULE_MATCH")
        fixture.profile["case_calculations"]["checks"]["calculation"]["required_check_ids"].remove("check-5")
        missing, = fixture.run("missing.json")["case_review"]["calculations"]
        self.assertEqual(missing["status"], "INDETERMINATE")
        fixture.profile["applicability"]["rule"]["windows"][0]["until"] = "2025-03-01"
        current = fixture.run("expired.json")["case_review"]["issues"][0]["applicability"][0]
        self.assertEqual(current["status"], "NO_APPROVED_RULE_WINDOW")

    def test_p1_b04_loan_interest_and_principal_with_multiple_repayments(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        header = "借款编号：S1\n借款人：甲\n币种：CNY\n"
        contract = header + "合同本金：100000.00\n年利率：12%"
        ledger = header + "覆盖起日：2025-01-01\n覆盖截止日：2025-03-01\n流水明细：\nD1|放款|2025-01-01|100000.00\nP1|归还本金|2025-02-01|20000.00"
        fixture = RuleFixture(root, ["借款编号：S1", "借款人：甲", "计息截止日：2025-03-01", "利息合计：1755.62元",
                                    "合同本金：100000.00", "本金流水P1。", "借款本金余额：80000元"],
            {"contract": ("借款合同", contract), "ledger": ("放款及还款流水", ledger)},
            ["contract", "contract", "ledger", "contract", "contract", "ledger", "contract"])
        for key, index, value in (("number", 0, "S1"), ("borrower", 1, "甲"), ("cutoff", 2, "2025-03-01")):
            fixture.fact(key, index, value)
        fixture.profile["loan_interest"] = {"approved": True, "rule_id": "loan-fixture", "version": "v1", "snapshot_rule_version": "reviewed-v1",
            "method": "simple_interest_actual_days", "currency": "CNY", "day_basis": 365, "minor_units": 2, "rounding": "HALF_UP", "repayment_basis": "principal_on_transaction_date"}
        slots = {"number": "number", "borrower": "borrower", "cutoff": "cutoff"}
        fixture.calculation("loan_interest", 3, [0, 1, 2, 4, 5], slots)
        definitions = fixture.profile["case_calculations"]["checks"]
        definitions["principal"] = definitions["calculation"] | {"kind": "loan_balance", "target_check_id": "check-6"}
        results = {row["calculation_id"]: row for row in fixture.run()["case_review"]["calculations"]}
        self.assertEqual(results["calculation"]["status"], "SUPPORTED")
        self.assertEqual(results["calculation"]["calculated"], "1755.62")
        self.assertEqual([row["days"] for row in results["calculation"]["segments"]], [31, 28])
        self.assertEqual(results["principal"]["calculated"], "80000.00")

    def test_p1_b03_b04_appeal_date_and_holiday_rule(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        number = "（2025）沪0101民初100号"
        judgment = f"案号：{number}\n裁判类型：民事判决书\n可上诉：是\n判决如下：合成甲偿还借款。"
        receipt = f"案号：{number}\n受送达人：合成甲\n送达文书：民事判决书\n送达方式：直接送达\n签收状态：已签收\n送达日期：2025-05-16"
        fixture = RuleFixture(root, [f"原审案号：{number}", "上诉人：合成甲", "上诉期限：2025-06-03", "裁判类型：民事判决书", "送达日期：2025-05-16"],
            {"decision": ("民事判决书", judgment), "receipt": ("送达回证", receipt)},
            ["decision", "receipt", "decision", "decision", "receipt"], procedure={"track": "litigation", "stage": "second_instance"})
        fixture.fact("case_number", 0, number)
        fixture.fact("appellant", 1, "合成甲")
        fixture.profile["appeal_deadline"] = {"document_type": "appeal", "scope": "ordinary_domestic_civil",
            "rule": {"rule_id": "appeal-fixture", "version": "reviewed-v1", "authority_url": "https://example.invalid/law",
                     "effective_from": "2024-01-01", "effective_until": "2025-12-31", "days": {"民事判决书": 15, "民事裁定书": 10}},
            "calendar": {"version": "calendar-fixture", "from": "2025-05-31", "until": "2025-06-06", "closed_dates": ["2025-05-31", "2025-06-01", "2025-06-02"]}}
        fixture.calculation("appeal_deadline", 2, [0, 1, 3, 4], {"case_number": "case_number", "appellant": "appellant"})
        answer, = fixture.run()["case_review"]["calculations"]
        self.assertEqual(answer["status"], "SUPPORTED")
        self.assertEqual(answer["calculated"], "2025-06-03")
        self.assertEqual(answer["difference_days"], 0)
