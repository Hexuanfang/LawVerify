import json
import math
import os
import sqlite3
import unittest
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from document_review.association import associate, authority_snapshot, candidate, get_json, put_json, source_catalog
from document_review.coverage import validate_anchors
from document_review.desktop import LocalParagraphMarker
from document_review.docx import read_document
from document_review.review_plan import build_mapping
from document_review.run_local import HARNESS, prepare, verify
from document_review.case_pipeline import review_case
from retrieval.doclingrag.evidence_v2 import Record
from retrieval.doclingrag.index import STRUCTURED_INDEX_VERSION, Evidence, add_evidence, initialize
from retrieval.doclingrag.provenance import store_provenance
from test_review_plan import Model, PROCEDURE, unused_search
from test_screening import docx, paragraph


class CaseFixture:
    def __init__(self, root, rows, *, count=None, checks_per_row=1, snapshot_id="s1"):
        self.root = root
        self.work = root / "review"
        self.work.mkdir()
        corpus = root / "materials"
        corpus.mkdir()
        self.document = root / "draft.docx"
        self.rows = rows
        statements = [f"合同{matter}，2025年5月10日，交易流水号{identifier}，人民币{amount}元。"
                      for matter, identifier, amount, _ in rows]
        docx(self.document, "".join(paragraph(statement) for statement in statements))
        index = self.work / "index.sqlite"
        with closing(sqlite3.connect(index)) as db, db:
            initialize(db, version=STRUCTURED_INDEX_VERSION)
            documents = {}
            for i in range(count or len(rows)):
                path = f"source-{i}.docx"
                body = statements[i] if i < len(rows) else f"独立合同其他材料编号{i}。"
                add_evidence(db, [(Evidence(path, "#/texts/0", (), body), Record(f"source-{i}"))], structured=True)
                documents[path] = (f"source-{i}", "v1", sha256(body.encode("utf-8")).hexdigest())
            store_provenance(db, {"case_id": "case-p1", "snapshot_id": snapshot_id}, documents)
        scope, documents = source_catalog(index)
        put_json(self.work / "build.json", {"scope": scope, "corpus": str(corpus)})
        approved = authority_snapshot(scope, documents, read_document(self.document), None)
        approved["snapshot"]["rule_version"] = "reviewed-v1"
        for material in approved["materials"]:
            i = int(material["document_id"].split("-")[-1])
            matter, _, _, kind = rows[i] if i < len(rows) else ("other", "other", "0", "合同")
            material.update(kind=kind, matter=matter, subject="甲", account="account-1", channel="bank")
        authority = root / "authority.json"
        put_json(authority, approved)
        associate(self.work, self.document, LocalParagraphMarker(), PROCEDURE, approved=authority, models={})
        folder = self.work / "associated"
        self.inventory = get_json(folder / "coverage-inventory.json")
        self.connections = get_json(folder / "connections.json")
        self.draft = get_json(folder / "review-plan.json")
        self.profile = {"direction_review": {"approved": True, "snapshot": approved["snapshot"], "issues": {}, "checks": {}},
                        "facts": {}, "case_events": {"approved": True, "snapshot": approved["snapshot"], "events": {}}}
        direction = self.profile["direction_review"]
        for i, (matter, identifier, amount, kind) in enumerate(rows):
            statement = statements[i]
            block = self.connections["blocks"][i]
            pos = self.inventory["fragments"][block["id"]]
            identity = documents[f"source-{i}.docx"]
            evidence = candidate({"case_id": scope["case_id"], "path": f"source-{i}.docx", "document_id": identity["document_id"],
                                  "document_version": identity["document_version"], "text": statement,
                                  "location": {"position": "#/texts/0", "pages": []}}, documents, scope["case_id"])
            issue = direction["issues"].setdefault(matter, {"title": matter, "fact_ids": []})
            n = checks_per_row if isinstance(checks_per_row, int) else checks_per_row[i]
            for j in range(n):
                key = f"check-{i}-{j}"
                direction["checks"][key] = {"issue_id": matter, "statement": statement,
                    "anchors": [pos | {"quote": statement}], "requirements": [{"requirement_id": "source", "purpose": "核对本项",
                        "kinds": [kind], "subject": "甲", "matter": matter, "evidence_id": evidence["evidence_id"]}]}
                for name, value in (("amount", amount + "元"), ("currency", "人民币"), ("identifier", identifier)):
                    fact_id = f"{key}-{name}"
                    issue["fact_ids"].append(fact_id)
                    self.profile["facts"][fact_id] = {"check_id": key, "anchor_quote": statement, "value": value}
                self.profile["case_events"]["events"][f"event-{i}-{j}"] = {"kind": "PAYMENT" if kind == "银行回单" else "CONTRACT",
                    "matter": matter, "check_ids": [key], "fields": {name: [f"{key}-{name}"] for name in ("amount", "currency", "identifier")}}
        self.policy = self.work / "profile.json"
        self.config = self.work / "config.toml"
        template = (HARNESS / "config.example.toml").read_text(encoding="utf-8")
        self.config.write_text(template.replace('catalog = "case.catalog.json"', 'catalog = "associated/case.catalog.json"')
                               .replace('snapshot = "examples/case.snapshot.example.json"', 'snapshot = "associated/case.snapshot.json"')
                               .replace('# review_profile = "review-profile.json"', 'review_profile = "profile.json"')
                               .replace('allow_model_transfer = false', 'allow_model_transfer = true')
                               .replace('base_url = ""', 'base_url = "https://example.invalid"'), encoding="utf-8")

    def run(self, name="final.json", model=None, **options):
        self.policy.write_text(json.dumps(self.profile, ensure_ascii=False), encoding="utf-8")
        model = model or Model()
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-token"}), \
                patch("document_review.run_local.search_server", unused_search), \
                patch("document_review.run_local.Qwen", return_value=model):
            _, output, _ = verify(self.work, self.config, 10, self.work / name, **options)
        return get_json(output), model

    def aggregate(self, receipt):
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-token"}):
            settings, authority, _, profile, _, _ = prepare(self.work, self.config)
        spans = validate_anchors(self.inventory, self.connections["snapshot"], authority.text, self.connections["blocks"])
        mapping = build_mapping(self.connections, authority, settings.catalog, profile, spans)
        return review_case(self.work, authority, settings.catalog, profile, mapping, spans, receipt, self.draft)


class WholeCaseTests(unittest.TestCase):
    def test_p1_a01_a02_a03_cross_batch_conflict_and_role_boundaries(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        fixture = CaseFixture(root, [("A", "A001", "16", "银行回单"), ("B", "B001", "16", "银行回单"),
            ("A", "A001", "17", "银行回单"), ("C", "C001", "16", "买卖合同"),
            ("D", "D001", "20", "银行回单"), ("E", "E001", "20", "银行回单")])
        events = fixture.profile["case_events"]["events"]
        events["event-0-0"]["check_ids"].append("check-2-0")
        for name in ("amount", "currency", "identifier"):
            events["event-0-0"]["fields"][name].append(f"check-2-0-{name}")
        del events["event-2-0"]
        events["event-3-0"]["kind"] = "PAYMENT"
        events["event-4-0"]["matter"] = "B"
        receipt, _ = fixture.run()
        self.assertEqual(len(receipt["batches"]), 2)
        report = receipt["case_review"]
        by_id = {row["event_id"]: row for row in report["events"]}
        self.assertEqual(by_id["event-0-0"]["status"], "PARTIAL")
        self.assertEqual(by_id["event-1-0"]["status"], "VERIFIED")
        self.assertEqual(by_id["event-3-0"]["status"], "PARTIAL")
        self.assertEqual(by_id["event-4-0"]["status"], "PARTIAL")
        self.assertEqual(by_id["event-5-0"]["status"], "VERIFIED")
        self.assertEqual(report["conflicts"][0]["field"], "amount")
        self.assertEqual(set(report["conflicts"][0]["check_ids"]), {"check-0-0", "check-2-0"})
        self.assertTrue(all(ref["source_status"] == "VERIFIED" for row in report["statements"] for ref in row["references"]))
        reordered = receipt | {"items": [*reversed(receipt["items"]), receipt["items"][0]]}
        self.assertEqual(fixture.aggregate(reordered), report)
        changed = json.loads(json.dumps(receipt))
        changed["items"][1]["result"]["review"]["checks"][0]["sources"][0]["references"][0]["quote"] = "伪造"
        forged = fixture.aggregate(changed)
        self.assertEqual(next(row for row in forged["events"] if row["event_id"] == "event-1-0")["status"], "PARTIAL")
        changed["items"][5]["result"] = {"fragment_id": changed["items"][5]["fragment_id"], "conclusion": {"status": "INCOMPLETE"}, "error": "MODEL_TIMEOUT"}
        self.assertEqual(next(row for row in fixture.aggregate(changed)["events"] if row["event_id"] == "event-5-0")["status"], "PARTIAL")

    def test_p1_a05_scale_100_materials_50_checks_and_20_fragments(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        fixture = CaseFixture(root, [(f"A{i}", f"A{i:03d}", str(i + 16), "银行回单") for i in range(20)],
                              count=101, checks_per_row=[3] * 10 + [2] * 10)
        receipt, _ = fixture.run()
        self.assertEqual(len(receipt["batches"]), 5)
        self.assertEqual(len(receipt["case_review"]["facts"]), 150)
        self.assertEqual(len(receipt["case_review"]["events"]), 50)
        samples = []
        for _ in range(30):
            before = perf_counter()
            result = fixture.aggregate(receipt)
            samples.append(perf_counter() - before)
            self.assertEqual(result, receipt["case_review"])
        p95 = sorted(samples)[math.ceil(0.95 * len(samples)) - 1]
        self.assertLessEqual(p95, 3.0)
        print(f"P1-A05 30 aggregate replays P95={p95 * 1000:.3f}ms max={max(samples) * 1000:.3f}ms")

    def test_p1_a05_500_materials_and_near_snapshot_limit_remain_explicit(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        work, corpus = root / "review", root / "materials"
        work.mkdir()
        corpus.mkdir()
        doc = root / "draft.docx"
        text = "甲" * 99_950
        docx(doc, paragraph(text))
        index = work / "index.sqlite"
        with closing(sqlite3.connect(index)) as db, db:
            initialize(db, version=STRUCTURED_INDEX_VERSION)
            docs = {}
            for i in range(500):
                name = f"source-{i}.docx"
                add_evidence(db, [(Evidence(name, "#/texts/0", (), f"独立材料{i}"), Record(name))], structured=True)
                docs[name] = (f"doc-{i}", "v1", f"{i:064x}")
            store_provenance(db, {"case_id": "limit", "snapshot_id": "s1"}, docs)
        scope, _ = source_catalog(index)
        put_json(work / "build.json", {"scope": scope, "corpus": str(corpus)})
        associate(work, doc, LocalParagraphMarker(), PROCEDURE, models={})
        with patch("document_review.run_local.search_server", unused_search):
            _, output, _ = verify(work, None, 10, None)
        receipt = get_json(output)
        self.assertEqual(sum(len(row["text"]) for row in receipt["items"]), len(text))
        self.assertEqual(receipt["coverage"]["status"], "PARTIAL")
        self.assertEqual(receipt["case_review"]["status"], "PARTIAL")
