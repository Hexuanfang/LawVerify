import copy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from document_review.association import get_json, put_json
from document_review.coverage import validate_anchors
from document_review.run_local import prepare, verify
from document_review.incremental import fragment_dependencies, plan_resume, reusable_legal_item
from document_review.review import desktop_document_timeout, finish, make_receipt, review_batches
from document_review.review_plan import build_mapping
from evidence_harness.legal.legal_egress import identity_text
from evidence_harness.verification.case_review import fingerprint
from test_case_review import CaseFixture
from test_review_plan import unused_search
from test_screening import TOKEN, paragraph


def case_header(label, number):
    normalized = identity_text(number)
    return {"kind": "case", "status": "SOURCE_LINKED", "identity": {"case_number": normalized},
            "anchor": {"start": len(label), "end": len(label + number), "quote": number},
            "verification": {"source_status": "REVIEW_PROFILE_LOCATED", "source_type": "CURRENT_CASE_METADATA",
                             "case_number": normalized}}


class ResumeTests(unittest.TestCase):
    def test_retry_only_schedules_missing_fragment_when_case_header_is_current(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        number = "(2026)京0101民初19号"
        label = "本案案号："
        with patch("test_case_review.paragraph", side_effect=[paragraph("待核对的合同内容。"), paragraph(label + number)]):
            fixture = CaseFixture(root, [("甲", "ID1", "100", "合同"), ("乙", "ID2", "200", "合同")],
                                  checks_per_row=0)
        work, connections = fixture.work, fixture.connections
        settings, authority, _, profile, legal, _ = prepare(work, None)
        anchors = validate_anchors(fixture.inventory, connections["snapshot"], authority.text, connections["blocks"])
        mapping = build_mapping(connections, authority, settings.catalog, profile, anchors)
        dependencies = fragment_dependencies(work, authority, settings, legal, profile, connections, mapping, anchors)
        header = case_header(label, number)
        results = {"b1": {"fragment_id": "b1", "conclusion": {"status": "INCOMPLETE"}},
                   "b2": {"fragment_id": "b2", "conclusion": {"status": "REVIEW_REQUIRED"},
                          "evidence": {"run_status": "COMPLETE", "summary": {"incomplete": 0}, "claims": []},
                          "legal_references": {"status": "COMPLETE", "items": [header]}}}
        receipt, _ = make_receipt(connections, connections["scope"], results, [], None, "", None, None)
        receipt["initial_candidates"] = {row["id"]: row["citations"]["evidence"] for row in connections["blocks"]}
        prior = {"run_id": "previous", "status": "PARTIAL", "procedure": receipt["procedure"],
                 "dependencies": dependencies, "receipt": receipt, "receipt_sha256": fingerprint(receipt)}
        put_json(root / "retry-incomplete.json", {"runId": prior["run_id"]})
        with patch("document_review.run_local.search_server", unused_search), patch("document_review.run_local.finish") as dispatch:
            with self.assertRaisesRegex(ValueError, "已停止定向重试"):
                verify(work, None, 5, work / "blocked.json", bind_desktop_policy=True, previous=prior)
            dispatch.assert_not_called()
            put_json(root / "current-case-number.json", number)
            verify(work, None, 5, work / "retry.json", bind_desktop_policy=True, previous=prior)
            self.assertEqual(dispatch.call_args.kwargs["reuse_report"]["rerun_fragment_ids"], ["b1"])
            self.assertEqual(set(dispatch.call_args.kwargs["reused_results"]), {"b2"})

    def test_retry_rechecks_current_case_header_without_reusing_case_citations(self):
        number = "(2026)京0101民初19号"
        item = case_header("案号：", number)
        verification = item["verification"]
        text = "案号：" + number
        self.assertTrue(reusable_legal_item(text, item, number))
        for other in (None, "", "(2026)京0101民初20号"):
            self.assertFalse(reusable_legal_item(text, item, other))
        for changed in ("参见：" + number, text + "裁判主文另有表述"):
            self.assertFalse(reusable_legal_item(changed, item, number))
        for fields in ({"status": "REVIEW_REQUIRED"}, {"identity": {"case_number": "other"}},
                       {"verification": {**verification, "source_type": "EXTERNAL_CASE"}},
                       {"verification": {**verification, "case_number": "other"}}):
            self.assertFalse(reusable_legal_item(text, {**item, **fields}, number))

    def test_retry_preserves_authorized_external_case_status_and_exact_anchor(self):
        text = "（2026）京0101民初19号"
        number = identity_text(text)
        item = case_header("", text)
        source = dict(provider="pkulaw", authority="法院", version="v1", source_id="doc",
                      locator="原文", url="https://example.invalid/case")
        located = dict(source_type="EXTERNAL_CASE", source_status="LOCATED", case_number=number,
                       providers=[dict(provider="pkulaw", status="LOCATED")], source=source,
                       citation=dict(status="SOURCE_LOCATED", spans=[]))
        item["verification"] = located
        self.assertFalse(reusable_legal_item(text, item, None))

        def accepted(row):
            return reusable_legal_item(text, row, None, external_numbers={number})

        self.assertTrue(accepted(item))
        for change in ({"case_number": "other"}, {"source": {}}, {"providers": []},
                       {"source_status": "TIMEOUT"}, {"citation": {"status": "VERIFIED_QUOTE"}},
                       {"source": {**source, "provider": "other"}}):
            self.assertFalse(accepted({**item, "verification": {**located, **change}}))
        missing = dict(source_type="EXTERNAL_CASE", source_status="NOT_FOUND", case_number=number,
                       providers=[dict(provider="pkulaw", status="NOT_FOUND")])
        pending = {**item, "status": "REVIEW_REQUIRED", "verification": missing}
        self.assertTrue(accepted(pending))
        self.assertFalse(accepted({**pending, "status": "SOURCE_LINKED"}))
        missing["providers"][0]["status"] = "TIMEOUT"
        self.assertFalse(accepted(pending))

    def test_complex_fragment_gets_own_request_budget_in_document_order(self):
        blocks = [{"id": str(index), "text": "事实" * size} for index, size in enumerate((10, 15, 120, 10, 10, 110))]
        self.assertEqual([[row["id"] for row in group] for group in review_batches(blocks)],
                         [["0", "1"], ["2"], ["3", "4"], ["5"]])
        self.assertEqual(desktop_document_timeout(blocks), 540)

    def test_long_document_has_budget_for_all_batches(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        fixture = CaseFixture(root, [(f"S{i}", f"ID-{i}", "100", "银行回单") for i in range(59)])
        clock, batches = [0], []

        def transport(port, token, timeout, payload):
            self.assertEqual(timeout, 120)
            batches.append(len(payload["items"]))
            clock[0] += 30
            return {"schema_version": 2, "snapshot": payload["snapshot"], "run_id": "test", "items": [
                {"fragment_id": row["fragment_id"], "conclusion": {"status": "REVIEW_REQUIRED"}}
                for row in payload["items"]]}

        self.assertEqual(desktop_document_timeout(1), 275)
        self.assertEqual(desktop_document_timeout(59), 1860)
        with patch("document_review.review.monotonic", side_effect=lambda: clock[0]):
            summary, _, incomplete = finish(fixture.work, 0, TOKEN, 120, transport=transport,
                                            document_timeout=desktop_document_timeout(59))
        self.assertFalse(incomplete)
        self.assertEqual(summary["total"], 59)
        self.assertEqual(batches, [4] * 14 + [3])
        self.assertGreater(clock[0], 275)

    def test_partial_resume_revalidates_ordinary_claims_and_dispatches_only_remaining(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        fixture = CaseFixture(root, [(f"S{i}", f"ID-{i}", "100", "银行回单") for i in range(5)])
        work, connections = fixture.work, fixture.connections
        settings, authority, _, profile, legal, _ = prepare(work, None)
        anchors = validate_anchors(fixture.inventory, connections["snapshot"], authority.text, connections["blocks"])
        mapping = build_mapping(connections, authority, settings.catalog, profile, anchors)
        dependencies = fragment_dependencies(work, authority, settings, legal, profile, connections, mapping, anchors)
        results = {}
        for block in connections["blocks"]:
            key, text = block["id"], block["text"]
            source = settings.catalog.initial[block["initial_evidence_ids"][0]]
            reference = source.public()
            del reference["text"]
            reference.update(start=0, end=len(source.text), quote=source.text, relation="SUPPORT", reason="合成出处")
            results[key] = {"fragment_id": key, "run_id": "old-run", "conclusion": {"status": "ALL_CHECKED_SUPPORTED"},
                            "evidence": {"run_status": "COMPLETE", "summary": {"status": "ALL_SUPPORTED", "incomplete": 0},
                                         "claims": [{"start": 0, "end": len(text), "quote": text, "assessment_complete": True,
                                                     "references": [reference]}]},
                            "legal_references": {"status": "COMPLETE", "items": []}}
        results["b2"]["conclusion"]["status"] = "INCOMPLETE"
        results["b3"]["legal_references"]["items"] = [{"kind": "statute"}]
        results["b4"]["evidence"]["claims"][0]["references"][0]["quote"] = "错误引文"
        results["b5"]["evidence"]["claims"] = []
        results["b5"]["evidence"]["summary"] = {"status": "NO_CLAIMS", "incomplete": 0}
        results["b5"]["conclusion"]["status"] = "NO_VERIFIABLE_CONTENT"
        receipt, _ = make_receipt(connections, connections["scope"], results, [], None, "", None, None)
        receipt["initial_candidates"] = {block["id"]: block["citations"]["evidence"] for block in connections["blocks"]}
        history_dependencies = copy.deepcopy(dependencies)
        for value in (receipt, history_dependencies):
            value["scope"] = {**value["scope"], "snapshot_id": "old-revision"}
            value["snapshot"] = {**value["snapshot"], "snapshot_id": "old-revision"}
        previous = {"run_id": "previous-run", "status": "PARTIAL", "receipt": receipt, "receipt_sha256": fingerprint(receipt),
                    "procedure": receipt["procedure"], "dependencies": history_dependencies}

        reused, report = plan_resume(work, authority, settings, dependencies, connections, previous)
        self.assertEqual(set(reused), {"b1", "b5"})
        self.assertEqual(set(report["rerun_fragment_ids"]), {"b2", "b3", "b4"})
        dispatched = []

        def transport(port, token, timeout, payload):
            dispatched.extend(row["fragment_id"] for row in payload["items"])
            return {"schema_version": 2, "snapshot": payload["snapshot"], "run_id": "new-run", "items": [
                {"fragment_id": row["fragment_id"], "conclusion": {"status": "REVIEW_REQUIRED"}}
                for row in payload["items"]]}

        summary, output, incomplete = finish(work, 0, TOKEN, 5, transport=transport, reused_results=reused, reuse_report=report)
        self.assertEqual(dispatched, ["b2", "b3", "b4"])
        self.assertFalse(incomplete)
        self.assertEqual(summary["total"], 5)
        self.assertEqual(get_json(output)["items"][0]["result"]["run_id"], "old-run")
        for key, value in (("runtime_sha256", "changed"), ("projection_sha256", "changed"), ("materials", {}),
                           ("profile_sha256", "changed"), ("event_date", "2026-01-02")):
            changed = {**dependencies, key: value}
            self.assertEqual(plan_resume(work, authority, settings, changed, connections, previous)[0], {})

        # 托管入口必须实际选中续跑分支，并在本轮回执重新收拢当前结果。
        with patch("document_review.run_local.search_server", unused_search):
            _, output, _ = verify(work, None, 5, work / "managed-resume.json", previous=previous,
                                  dependency_output=work / "managed-dependencies.json")
        managed = get_json(output)
        self.assertEqual(set(managed["reuse"]["reused_fragment_ids"]), {"b1", "b5"})
        self.assertEqual(managed["items"][0]["result"]["run_id"], "old-run")
        self.assertEqual(get_json(work / "managed-dependencies.json")["scope"], connections["scope"])

        # 对同一完整执行输入也复用已经通过原文及证据版本核验的普通片段。
        completed = copy.deepcopy(previous)
        completed["status"] = "COMPLETE"
        completed["receipt"]["summary"]["complete"] = True
        next(row for row in completed["receipt"]["items"] if row["fragment_id"] == "b2")["result"]["conclusion"]["status"] = "ALL_CHECKED_SUPPORTED"
        completed["receipt_sha256"] = fingerprint(completed["receipt"])
        same, _ = plan_resume(work, authority, settings, dependencies, connections, completed)
        self.assertEqual(set(same), {"b1", "b2", "b5"})
        changed = copy.deepcopy(connections)
        first = next(row for row in changed["blocks"] if row["id"] == "b1")
        first["citations"]["evidence"] = ["changed-candidate"]
        unaffected, change_report = plan_resume(work, authority, settings, dependencies, changed, completed)
        self.assertEqual(set(unaffected), {"b2", "b5"})
        self.assertEqual(change_report["reasons"]["b1"], "FRAGMENT_CANDIDATES_CHANGED")
        self.assertFalse(plan_resume(work, authority, settings, dependencies, changed, completed, incomplete_only=True)[0])
        # 唯有绑定仍有效且仅缺少主张映射，才复用完整段落。真实冲突必须保留重核。
        pending = copy.deepcopy(completed)
        pending["receipt"]["claim_review"] = {"checks": [{"check_id": "a", "binding": "same"}]}
        task = {"check_id": "a", "fragment_id": "b1", "reason": "CLAIM_RESULT_MISSING", "action": "REVERIFY"}
        pending["receipt"]["recheck"] = {"tasks": [task]}
        def may_reuse(binding):
            pending["receipt_sha256"] = fingerprint(pending["receipt"])
            return "b1" in plan_resume(work, authority, settings, dependencies, connections, pending,
                                       profile={"claim_completion": {"a": binding}})[0]
        self.assertTrue(may_reuse("same"))
        self.assertFalse(may_reuse("stale"))
        task["causes"] = ["CLAIM_RESULT_MISSING", "REFERENCE_REVALIDATION_FAILED"]
        self.assertFalse(may_reuse("same"))
        task.update(action="REVIEW_CONFLICT", causes=[])
        self.assertFalse(may_reuse("same"))
        with patch("document_review.run_local.search_server", unused_search):
            _, output, _ = verify(work, None, 5, work / "managed-repeat.json", previous=completed,
                                  dependency_output=work / "managed-repeat-dependencies.json")
        repeated = get_json(output)
        self.assertEqual(set(repeated["reuse"]["reused_fragment_ids"]), {"b1", "b2", "b5"})

        # 本地重审必须全部复用。即使只有一处引文失效，也不能转成在线重核。
        put_json(work.parent / "retry-incomplete.json", {"runId": completed["run_id"], "auditOnly": True})
        with patch("document_review.run_local.search_server", side_effect=AssertionError("unexpected search")):
            with self.assertRaisesRegex(ValueError, "已停止本地重审"):
                verify(work, None, 5, work / "local-audit.json", bind_desktop_policy=True, previous=completed)
            for row in completed["receipt"]["items"]:
                if row["fragment_id"] in ("b3", "b4"):
                    row["result"] = copy.deepcopy(results["b1"])
                    row["result"]["fragment_id"] = row["fragment_id"]
                    claim = row["result"]["evidence"]["claims"][0]
                    claim.update(quote=row["text"], end=len(row["text"]))
            completed["receipt_sha256"] = fingerprint(completed["receipt"])
            _, output, _ = verify(work, None, 5, work / "local-audit.json", bind_desktop_policy=True, previous=completed)
            local = get_json(output)
            self.assertTrue(local["reuse"]["audit_only"])
            self.assertEqual(local["reuse"]["rerun_fragment_ids"], [])
            self.assertEqual(local["batches"], [])
