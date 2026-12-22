import unittest
from importlib import import_module
import test_service as fixtures

from evidence_harness.core.contracts import Document, Evidence
from evidence_harness.core.service_contracts import reviewed_request
from evidence_harness.verify import Verification

summarize_materials = import_module(
    "evidence_harness.skills.harness-verify-evidence.scripts.material_usage"
).summarize_materials


def source(requirement, evaluated=(), references=()):
    return {"requirement_id": requirement, "scope": {"subject": "甲"},
            "evaluated_evidence_ids": evaluated, "references": references}


class MaterialUsageTests(unittest.TestCase):
    def test_e02_1_versions_roles_and_deduplication(self):
        old = Document("receipt", "v1", "old")
        new = Document("receipt", "v2", "new")
        fragment = Evidence("old", old, {"page": 1}, "回单")
        reference = {"document_id": "receipt", "document_version": "v1", "locator": {"page": 1},
                     "start": 0, "end": 2, "quote": "回单", "relation": "SUPPORT"}
        checks = [
            {"check_id": "甲", "sources": [source("证明", ["old"], [reference, reference])]},
            {"check_id": "乙", "sources": [source("证明", ["old"], [dict(reference, relation="OPPOSE")])]},
        ]
        result = summarize_materials([old, new], {"old": fragment}, checks, set(), False, [])
        first, second = result["materials"]
        self.assertEqual(first["document_version"], "v1")
        self.assertEqual([(use["check_id"], use["role"]) for use in first["uses"]],
                         [("甲", "SUPPORT"), ("乙", "OPPOSE")])
        self.assertEqual(second["status"], "UNCOVERED")
        self.assertEqual(result, summarize_materials([old, new], {"old": fragment}, checks, set(), False, []))

    def test_e02_2_unreferenced_uncovered_and_unauthorized(self):
        docs = [Document(key, "v1", key) for key in ("seen", "pending", "absent", "restricted")]
        evidence = {item.document_id: Evidence(item.document_id, item, {"page": 1}, item.path)
                    for item in docs if item.document_id != "absent"}
        checks = [{"check_id": "c", "sources": [source("r", ["seen", "restricted"])]}]
        result = summarize_materials(docs[:3], evidence, checks, {"pending"}, True,
                                     [{"code": "UNAUTHORIZED_SEARCH_RESULT"}])
        statuses = {item["document_id"]: (item["status"], item["coverage_reason"])
                    for item in result["materials"]}
        self.assertEqual(statuses, {"seen": ("NOT_REFERENCED_THIS_RUN", None),
                                   "pending": ("UNCOVERED", "ASSESSMENT_INCOMPLETE"),
                                   "absent": ("UNCOVERED", "NOT_RETRIEVED")})
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["limitations"], ["ACCESS_RESTRICTED"])

    def test_reviewed_run_reports_retrieved_material_and_retains_existing_result(self):
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        verifier = Verification(fixture.settings, fixtures.Model(), fixtures.Retrieval([fixture.ledger]))
        result = verifier._verify_reviewed(reviewed_request(fixture.review_payload), fixture.authority)
        self.assertEqual(result["material_usage"]["counts"], {"REFERENCED": 2})
        self.assertTrue(all(item["all_necessary_supported"] for item in result["checks"]))
