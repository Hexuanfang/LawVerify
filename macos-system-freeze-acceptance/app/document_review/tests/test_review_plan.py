import json
import os
import sqlite3
import unittest
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from document_review.association import associate, authority_snapshot, get_json, put_json, source_catalog
from document_review.desktop import LocalParagraphMarker, prepare as desktop_prepare, finish as desktop_finish
from document_review.docx import read_document
from document_review.review_plan import build_mapping, draft_plan, report_plan
from document_review.run_local import HARNESS, prepare, verify
from retrieval.doclingrag.index import Evidence, add_evidence, initialize
from retrieval.doclingrag.neural import Encoder
from retrieval.doclingrag.provenance import store_provenance
from test_screening import docx, paragraph


FACT = "被告向原告支付 16,000 元，流水号 0612-0831。"
RECEIPT = "银行电子回单。交易流水号0612-0831，金额16,000元。"
PROCEDURE = {"track": "litigation", "stage": "first_instance"}


class Model:
    def __init__(self):
        self.calls = []

    def call(self, stage, payload, timeout):
        self.calls.append(stage)
        if stage == "batch_initial":
            return {"items": [{"fragment_id": row["fragment_id"], "claims": [], "overflow": False,
                               "excluded_spans": [{"start": 0, "end": len(row["fragment"]),
                                                   "quote": row["fragment"], "reason": "套话"}]}
                              for row in payload["items"]]}
        assert stage == "assess_requirements"
        by_id = {row["evidence_id"]: row for row in payload["evidence"]}
        return {"assessments": [{"claim_id": claim["claim_id"], "coverage": "FULL", "missing": [],
                                "reason": "合成原件一致", "reviewed_evidence_ids": claim["allowed_evidence_ids"],
                                "references": [{"evidence_id": key, "start": 0, "end": len(by_id[key]["text"]),
                                                "quote": by_id[key]["text"], "relation": "SUPPORT", "reason": "同笔付款"}
                                               for key in claim["allowed_evidence_ids"]]}
                               for claim in payload["claims"]]}


@contextmanager
def unused_search(*_):
    yield 1


class ReviewPlanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        corpus = self.root / "materials"
        corpus.mkdir()
        self.document = self.root / "draft.docx"
        docx(self.document, paragraph("民事起诉状") + paragraph(FACT) + paragraph("综上所述。"))
        index = self.work / "index.sqlite"
        with closing(sqlite3.connect(index)) as db, db:
            initialize(db)
            add_evidence(db, [Evidence("receipt.docx", "#/texts/0", (), RECEIPT)])
            store_provenance(db, {"case_id": "case-1", "snapshot_id": "snapshot-1"},
                             {"receipt.docx": ("receipt-1", "v2", "f" * 64)})
        scope, documents = source_catalog(index)
        put_json(self.work / "build.json", {"scope": scope, "corpus": str(corpus)})
        approved = authority_snapshot(scope, documents, read_document(self.document), None)
        approved["snapshot"]["rule_version"] = "approved-rules-v1"
        approved["materials"][0]["kind"] = "银行回单"
        self.approved = self.root / "authority.json"
        put_json(self.approved, approved)
        associate(self.work, self.document, LocalParagraphMarker(), PROCEDURE, approved=self.approved, models={})
        self.folder = self.work / "associated"
        self.connections = get_json(self.folder / "connections.json")
        catalog = get_json(self.folder / "case.catalog.json")
        self.evidence_id = catalog["initial_evidence"][0]["evidence_id"]
        draft = get_json(self.folder / "review-plan.json")
        self.payment = next(row for row in draft["candidates"] if row["statement"] == FACT)
        self.profile = {"direction_review": {"approved": True, "snapshot": approved["snapshot"],
                         "issues": {"pay": {"title": "付款"}}, "checks": {"payment": {
                             "issue_id": "pay", "statement": FACT, "anchors": self.payment["anchors"],
                             "requirements": [{"requirement_id": "receipt", "purpose": "核对付款",
                                               "kinds": ["银行回单"], "evidence_id": self.evidence_id}]}}}}
        self.fixture_profile = self.work / "profile.json"
        put_json(self.fixture_profile, self.profile)
        self.config = self.work / "policy.toml"
        template = (HARNESS / "config.example.toml").read_text(encoding="utf-8")
        self.config.write_text(template.replace('catalog = "case.catalog.json"', 'catalog = "associated/case.catalog.json"')
                               .replace('snapshot = "examples/case.snapshot.example.json"', 'snapshot = "associated/case.snapshot.json"')
                               .replace('# review_profile = "review-profile.json"', 'review_profile = "profile.json"')
                               .replace('allow_model_transfer = false', 'allow_model_transfer = true')
                               .replace('base_url = ""', 'base_url = "https://example.invalid"'), encoding="utf-8")

    def prepared(self):
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-token"}):
            settings, authority, _, _, _, _ = prepare(self.work, self.config)
        return settings, authority

    def test_p0_a01_real_managed_http_and_draft_not_authority(self):
        model = Model()
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-token"}), \
                patch("document_review.run_local.search_server", unused_search), \
                patch("document_review.run_local.Qwen", return_value=model):
            _, output, incomplete = verify(self.work, self.config, 5, None)
        self.assertFalse(incomplete)
        result = get_json(output)
        checked = result["items"][0]["result"]
        self.assertEqual(checked["review"]["checks"][0]["check_id"], "payment")
        self.assertTrue(checked["review"]["checks"][0]["all_necessary_supported"])
        self.assertEqual(result["review_plan"]["checks"], [{"check_id": "payment", "fragment_id": "b2", "status": "EXECUTED"}])
        self.assertNotIn("review", result["items"][1]["result"])
        self.assertIn("assess_requirements", model.calls)
        self.assertTrue(all(row["status"] == "UNREVIEWED" for row in get_json(self.folder / "review-plan.json")["candidates"]))

    def test_p0_a03_invalid_profile_and_independent_checks(self):
        settings, authority = self.prepared()
        stale = {"direction_review": self.profile["direction_review"] | {"snapshot": asdict(authority.snapshot) | {"rule_version": "old"}}}
        mapping = build_mapping(self.connections, authority, settings.catalog, stale)
        self.assertTrue(mapping["invalid"])
        self.assertEqual(mapping["items"], {})
        self.assertEqual(mapping["checks"][0]["reason"], "REVIEW_SCOPE_MISMATCH")
        direction = self.profile["direction_review"]
        direction["checks"]["bad"] = {**direction["checks"]["payment"], "anchors": [{"start": 1, "end": 3, "quote": "错"}]}
        mapped = build_mapping(self.connections, authority, settings.catalog, self.profile)
        self.assertEqual(mapped["items"]["b2"]["review_check_ids"], ["payment"])
        self.assertEqual(mapped["checks"][1]["status"], "INVALID")

    def test_p0_a02_sse_managed_reply_matches_plain(self):
        receipts = []
        for name, progress in (("plain.json", None), ("stream.json", lambda _: None)):
            with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-token"}), \
                    patch("document_review.run_local.search_server", unused_search), \
                    patch("document_review.run_local.Qwen", return_value=Model()):
                _, output, incomplete = verify(self.work, self.config, 5, self.work / name, progress=progress)
            self.assertFalse(incomplete)
            receipt = get_json(output)
            receipts.append((receipt["review_plan"], receipt["items"][0]["result"]["review"]))
        self.assertEqual(receipts[0], receipts[1])

    def test_p0_a01_desktop_approved_authority_is_bound_before_service(self):
        staging = self.root / "desktop"
        staging.mkdir()
        (staging / "materials").mkdir()
        document = staging / "document.docx"
        docx(document, paragraph(FACT))
        scope = {"case_id": "desk", "snapshot_id": "app-1"}
        put_json(staging / "manifest.json", {**scope, "documents": []})
        authority = authority_snapshot(scope, {}, read_document(document), None)
        authority["snapshot"]["rule_version"] = "desk-approved"
        put_json(staging / "authority.json", authority)
        direction = self.profile["direction_review"]
        direction["snapshot"] = authority["snapshot"]
        direction["checks"]["payment"]["anchors"] = [{"start": 0, "end": len(FACT), "quote": FACT}]
        put_json(staging / "profile.json", self.profile)
        policy = staging / "policy.toml"
        template = (HARNESS / "config.example.toml").read_text(encoding="utf-8")
        policy.write_text(template.replace('snapshot = "examples/case.snapshot.example.json"', 'snapshot = "authority.json"')
                          .replace('# review_profile = "review-profile.json"', 'review_profile = "profile.json"'), encoding="utf-8")
        with patch.object(Encoder, "fingerprint", "test-encoder"), \
                patch("retrieval.doclingrag.neural.bundled_models", return_value={}):
            desktop_prepare(staging, "first_instance", policy)
        with patch("document_review.run_local.search_server", unused_search), \
                patch("document_review.run_local.Qwen", return_value=Model()):
            result = desktop_finish(staging, policy)
        self.assertEqual(result["snapshot"]["rule_version"], "desk-approved")
        self.assertEqual(result["review_plan"]["checks"][0]["status"], "EXECUTED")
        self.assertFalse(result["items"][0]["result"]["review"]["checks"][0]["all_necessary_supported"])

    def test_p0_a04_limits_cross_fragment_and_preferred_evidence(self):
        settings, authority = self.prepared()
        checks = self.profile["direction_review"]["checks"]
        origin = checks["payment"]
        trailing = "综上所述。"
        start = len(authority.text[:authority.text.index(trailing)].encode("utf-16-le")) // 2
        checks["cross"] = {**origin, "anchors": [*origin["anchors"], {"start": start, "end": start + len(trailing), "quote": trailing}]}
        for index in range(10):
            checks[f"extra-{index}"] = origin
        mapping = build_mapping(self.connections, authority, settings.catalog, self.profile)
        self.assertEqual(len(mapping["items"]["b2"]["review_check_ids"]), 10)
        self.assertEqual(mapping["items"]["b2"]["evidence_ids"], [self.evidence_id])
        self.assertEqual(mapping["checks"][1]["reason"], "CHECK_SPANS_FRAGMENTS")
        self.assertEqual(mapping["checks"][-1]["reason"], "REVIEW_CHECK_LIMIT")
        report = report_plan(mapping, None, self.connections["snapshot"], {})
        self.assertEqual(report["status"], "PARTIAL")
        self.assertTrue(all(row["status"] == "NOT_EXECUTED" for row in report["checks"]))

    def test_p0_a01_explicit_evidence_recovered_from_current_index(self):
        path = self.folder / "case.catalog.json"
        catalog = get_json(path)
        catalog["initial_evidence"] = []
        path.write_text(json.dumps(catalog), encoding="utf-8")
        connection_path = self.folder / "connections.json"
        for item in self.connections["blocks"]:
            item["initial_evidence_ids"] = []
        connection_path.write_text(json.dumps(self.connections), encoding="utf-8")
        settings, authority = self.prepared()
        self.assertEqual(list(settings.catalog.initial), [self.evidence_id])
        self.assertEqual(settings.catalog.initial[self.evidence_id].text, RECEIPT)
        mapping = build_mapping(self.connections, authority, settings.catalog, self.profile)
        self.assertEqual(mapping["items"]["b2"]["evidence_ids"], [self.evidence_id])

    def test_p0_a05_utf16_anchor_and_fallback(self):
        docx(self.document, paragraph("📎") + paragraph(FACT))
        report = read_document(self.document)
        scope, documents = source_catalog(self.work / "index.sqlite")
        authority = authority_snapshot(scope, documents, report, None)
        draft = draft_plan(report, report["blocks"][1:], authority)
        candidate, = draft["candidates"]
        self.assertEqual(candidate["status"], "UNREVIEWED")
        self.assertEqual(candidate["anchors"][0]["start"], 3)
        self.assertIn("银行回单", candidate["suggested_kinds"])
