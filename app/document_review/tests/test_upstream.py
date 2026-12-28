import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from document_review.association import associate, get_json, put_json, source_catalog
from document_review.desktop import prepare_document
from document_review.upstream import context_input, document_dates, event_date, material_candidate, profile_for
from document_review.run_local import prepare
from document_review.review_plan import build_mapping
from document_review.coverage import validate_anchors
from desktop_backend.review import online_review_policy
from retrieval.doclingrag.index import Evidence, add_evidence, initialize
from retrieval.doclingrag.provenance import store_provenance
from test_screening import docx, paragraph


PAYMENT = "甲于2026年1月2日支付人民币100元，合同编号A-1。"
NUMBER = "（2026）京0101民初1号"
OTHER = "（2026）京0101民初2号"


class UpstreamTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.manifest = {"documents": [{"document_id": "receipt"}, {"document_id": "judgment"}]}
        self.snapshot = {"type": "买卖合同纠纷", "side": "原告", "materials": [
            {"id": "receipt", "name": "银行回单.pdf", "regions": [{"text": PAYMENT}]},
            {"id": "judgment", "name": "民事判决书.pdf", "regions": [{"text": f"民事判决书\n{NUMBER}\n判决如下：支付100元。"}]}]}
        self.document = {"documentType": "民事起诉状"}

    def upstream(self, confirmed=None):
        document = {**self.document, "reviewContext": confirmed} if confirmed is not None else self.document
        return context_input(self.snapshot, document, self.manifest, "source-1", "first_instance")

    def prepare_folder(self, name, upstream, provisional=False):
        folder = self.root / name
        folder.mkdir()
        work = folder / "review"
        work.mkdir()
        corpus = folder / "materials"
        corpus.mkdir()
        docx(folder / "document.docx", paragraph("民事起诉状") + paragraph("诉讼请求：") + paragraph("判令被告付款。")
             + paragraph("事实与理由：") + paragraph(PAYMENT) + paragraph(f"原审案号：{NUMBER}，另参考{OTHER}。"))
        index = work / "index.sqlite"
        with closing(sqlite3.connect(index)) as db:
            initialize(db)
            add_evidence(db, [Evidence("receipt.pdf", "page-1", (1,), PAYMENT),
                              Evidence("judgment.pdf", "page-1", (1,), f"民事判决书\n{NUMBER}\n判决如下：支付100元。")])
            store_provenance(db, {"case_id": "case-1", "snapshot_id": "app-1"},
                             {"receipt.pdf": ("receipt", "1", "a"*64), "judgment.pdf": ("judgment", "1", "b"*64)})
            db.commit()
        scope, _ = source_catalog(index)
        put_json(work / "build.json", {"scope": scope, "corpus": str(corpus)})
        put_json(folder / "upstream.json", upstream)
        policy = None
        if provisional:
            put_json(folder / "decomposition-input.json", {
                **upstream["decompositionContext"], "defer_decomposition": True, "policy_mode": "online"})
            policy = folder / "policy.toml"
            policy.write_text("[case]\nallow_model_transfer = true\n", encoding="utf-8")
        with patch("document_review.association.associate", side_effect=lambda *args, **kwargs: associate(*args, **(kwargs | {"models": {}}))):
            prepare_document(folder, "first_instance", policy)
        return folder

    def test_online_unconfirmed_plan_is_available_without_gateway(self):
        with patch("desktop_backend.gateway.desktop_gateway", return_value=False), \
                patch("document_review.paragraph_marker.QwenParagraphMarker", side_effect=AssertionError("未确认方案不应请求云端")):
            folder = self.prepare_folder("provisional", self.upstream(), provisional=True)
        associated = folder / "review/associated"
        connections = get_json(associated / "connections.json")
        candidates = get_json(associated / "upstream-candidates.json")
        self.assertIsNone(connections["paragraph_selection"]["model"])
        self.assertIn(PAYMENT, [row["text"] for row in connections["blocks"]])
        self.assertTrue(candidates["caseDetailsCandidates"])

    def test_candidates_approved_profile_and_current_evidence_bind_through_desktop(self):
        folder = self.prepare_folder("draft", self.upstream())
        prepared = get_json(folder / "review/associated/upstream-candidates.json")
        check = next(row for row in prepared["checks"] if row["statement"] == PAYMENT)
        self.assertEqual(check["amounts"], ["人民币100元"])
        self.assertIn("2026年1月2日", check["dates"])
        self.assertEqual(check["identifiers"], ["A-1"])
        self.assertEqual(prepared["materials"][0]["kind"], "银行回单")
        self.assertGreater(prepared["elementCounts"]["E-CLAIM"], 0)
        self.assertGreater(prepared["elementCounts"]["E-FACT"], 0)
        draft = get_json(folder / "review-profile.json")
        self.assertNotIn("direction_review", draft)
        evidence = next(row["id"] for row in check["sources"] if row["materialId"] == "receipt")
        approved = {"sourceKey": "source-1", "confirmed": True, "documentType": "民事起诉状", "eventDate": "2026-01-02",
                    "materials": {"receipt": {"kind": "银行回单", "matter": "A-1", "account": "账户甲", "channel": "银行"},
                                  "judgment": {"kind": "民事判决书", "ownCase": True}},
                    "legal": {"statutes": True, "externalCases": [NUMBER, OTHER]},
                    "checks": {check["candidate_id"]: {"approved": True, "anchors": check["anchors"], "issue": "付款争点",
                                                       "kinds": ["银行回单"], "matter": "A-1", "eventKind": "PAYMENT", "evidenceId": evidence,
                                                       "account": "账户甲", "channel": "银行", "first": "2026-01-02", "last": "2026-01-02", "completePeriod": True,
                                                       "facts": {"amount": "人民币100元", "identifier": "A-1"}}}}
        folder = self.prepare_folder("approved", self.upstream(approved))
        associated = folder / "review/associated"
        profile = get_json(folder / "review-profile.json")
        authority = get_json(associated / "case.snapshot.json")
        connections = get_json(associated / "connections.json")
        self.assertEqual(connections["event_date"], "2026-01-02")
        self.assertEqual(authority["materials"][0]["kind"], "民事判决书")
        self.assertEqual(authority["complete_periods"], [{"evidence_id": evidence, "period": {"first": "2026-01-02", "last": "2026-01-02"}}])
        self.assertEqual(profile["case_context"]["case"]["type"], "买卖合同纠纷")
        self.assertIn(NUMBER, profile["case_file_citations"])
        self.assertFalse(profile["legal_egress"]["statutes"])
        candidates = get_json(associated / "upstream-candidates.json")
        online = profile_for(self.upstream(approved), authority["snapshot"], candidates, get_json(associated / "review-plan.json"),
                             get_json(associated / "case.catalog.json"), online=True)
        self.assertEqual(online["legal_egress"]["external_case_numbers"], [OTHER])
        self.assertTrue(online["legal_egress"]["statutes"])
        limited = approved | {"checkCategories": ["facts", "amounts"], "case": {"side": "待确认"}}
        limited_profile = profile_for(self.upstream(limited), authority["snapshot"], candidates,
                                      get_json(associated / "review-plan.json"),
                                      get_json(associated / "case.catalog.json"), online=True)
        self.assertEqual(limited_profile["review_categories"], ["facts", "amounts"])
        self.assertEqual(limited_profile["case_context"]["case"]["side"], "待确认")
        self.assertFalse(limited_profile["legal_egress"]["statutes"])
        self.assertFalse(limited_profile["legal_egress"]["guiding_cases"])
        self.assertEqual(limited_profile["legal_egress"]["external_case_numbers"], [])
        policy = online_review_policy(folder, profile=profile, allow_model=False)
        settings, bound, _, loaded, _, _ = prepare(folder / "review", policy, bind_desktop_policy=True)
        inventory = get_json(associated / "coverage-inventory.json")
        mapping = build_mapping(connections, bound, settings.catalog, loaded, validate_anchors(inventory, authority["snapshot"], bound.text, connections["blocks"]))
        self.assertEqual(mapping["checks"][0]["status"], "SELECTED")
        self.assertIn(check["candidate_id"], loaded["case_events"]["events"])

    def test_stale_confirmation_and_restricted_scope(self):
        stale = {"sourceKey": "old", "confirmed": True, "eventDate": "2026-01-02", "scope": "requests", "modelTransfer": False}
        self.assertIsNone(event_date(self.upstream(stale)))
        self.assertEqual(self.upstream(stale)["preparationScope"], "requests")
        self.assertTrue(self.upstream(stale)["modelDisabled"])
        confirmed = {"sourceKey": "source-1", "confirmed": True, "scope": "requests", "eventDate": "2026-02-30"}
        self.assertIsNone(event_date(self.upstream(confirmed)))
        folder = self.prepare_folder("restricted", self.upstream(confirmed))
        associated = folder / "review/associated"
        self.assertNotIn(PAYMENT, [row["text"] for row in get_json(associated / "connections.json")["blocks"]])
        inventory = get_json(associated / "coverage-inventory.json")
        self.assertTrue(any(row["reason"] == "OUTSIDE_REQUESTED_SCOPE" for row in inventory["units"]))
        self.assertTrue(any(row["reason"] == "LIMITED_REVIEW_SCOPE" for row in inventory["limitations"]))

    def test_party_register_is_selectable_without_classifying_it_as_a_contract(self):
        material = {"id": "party", "name": "L1当事人登记表.docx", "parsedText": "原告：乙\n被告：甲\n借款编号：L1"}
        result = material_candidate(material)
        self.assertEqual(result["kind"], "当事人登记表")
        self.assertEqual(result["metadataCandidates"]["matter"][0]["value"], "L1")

    def test_service_date_keeps_its_own_label_and_current_original(self):
        report = {"blocks": [{"id": "b1", "text": "付款日期：2026年1月2日，送达日期：2026年1月3日。"},
                             {"id": "b2", "text": "拟送达日期：2026年1月4日，货物签收日：2026年1月5日。"}]}
        entries = document_dates(report)
        self.assertEqual([row["purpose"] for row in entries], ["fact", "service", "fact", "fact"])
        self.assertEqual(entries[1]["quote"], "送达日期：2026年1月3日")
        selected = {"eventDate": entries[1]["value"], "eventDateSource": entries[1]}
        self.assertEqual(event_date({"confirmed": selected}, report), "2026-01-03")
        self.assertIsNone(event_date({"confirmed": selected}, {"blocks": report["blocks"][1:]}))
        material = {"id": "proof", "name": "送达回证.pdf", "parseRevision": 2,
                    "regions": [{"id": "region-2", "locator": {"page": 2}, "text": "签收日期：2026-01-06"}]}
        proof = material_candidate(material)
        source = {**proof["dates"][0], "materialId": "proof"}
        self.assertEqual(source["locator"], {"page": 2})
        self.assertEqual(source["parseRevision"], 2)
        upstream = {"confirmed": {"eventDate": source["value"], "eventDateSource": source}, "materials": [proof]}
        self.assertEqual(event_date(upstream), "2026-01-06")
        upstream["materials"] = [material_candidate({**material, "parseRevision": 3})]
        self.assertIsNone(event_date(upstream))
        self.assertEqual(material_candidate({**material, "name": "送货单.pdf"})["dates"][0]["purpose"], "fact")
        self.assertEqual(material_candidate({**material, "name": "合同对账单.docx"})["kind"], "合同对账单")
        self.assertEqual(material_candidate({**material, "name": "买卖合同及对账单.docx"})["kind"], "未分类")

    def test_necessary_evidence_group_is_bound_as_a_unit(self):
        row = {"candidate_id": "payment", "statement": PAYMENT, "anchors": [{"quote": PAYMENT}],
               "sources": [{"id": "receipt-1", "materialId": "receipt"}, {"id": "contract-1", "materialId": "contract"}]}
        choice = {"approved": True, "anchors": row["anchors"], "issue": "付款", "kinds": ["银行回单"],
                  "evidenceId": "receipt-1", "requiredSources": [{"evidenceId": "contract-1", "purpose": "核对合同"}]}
        approved = {"checks": {"payment": choice}, "materials": {"receipt": {"kind": "银行回单"}, "contract": {"kind": "买卖合同"}}}
        upstream = self.upstream(approved)
        upstream["confirmed"] = approved
        def profile():
            return profile_for(upstream, {"rule_version": "test"}, {"checks": [row], "materials": [], "caseNumbers": []},
                               {"candidates": [row]}, {"initial_evidence": []}, online=False)
        requirements = profile()["direction_review"]["checks"]["payment"]["requirements"]
        self.assertEqual([item["evidence_id"] for item in requirements], ["receipt-1", "contract-1"])
        self.assertTrue(requirements[1]["necessary"])
        self.assertEqual(requirements[1]["kinds"], ["买卖合同"])
        self.assertEqual(requirements[1]["purpose"], "核对合同")
        choice["purpose"] = "核对付款金额"
        self.assertEqual(profile()["direction_review"]["checks"]["payment"]["requirements"][0]["purpose"], "核对付款金额")
        row["sources"].append(row["sources"][1].copy())
        self.assertNotIn("direction_review", profile())
        row["sources"].pop()
        approved["materials"]["receipt"]["kind"] = "买卖合同"
        self.assertNotIn("direction_review", profile())
        approved["materials"]["receipt"]["kind"] = "银行回单"
        choice["requiredSources"][0]["purpose"] = "甲" * 501
        self.assertNotIn("direction_review", profile())
        choice["requiredSources"][0]["purpose"] = "核对合同"
        for key in ("stale", "receipt-1"):
            choice["requiredSources"][0]["evidenceId"] = key
            self.assertNotIn("direction_review", profile())

    def test_filing_sources_are_only_in_authority_and_specialized_profile(self):
        separate = {"evidence_id": "procedure-complaint", "document_id": "claim",
                    "document_version": "1", "path": "procedure/claim", "kind": "民事起诉状",
                    "locator": {"location": {"position": "第1页", "pages": [1]}},
                    "text": "民事起诉状\n原告：合成甲\n被告：合成乙\n诉讼请求：判令合成乙支付货款。"}
        answer = separate | {"evidence_id": "procedure-answer", "document_id": "answer", "path": "procedure/answer",
                             "kind": "民事答辩状", "text": "答辩请求：驳回合成甲对合成乙的诉请。"}
        folder = self.prepare_folder("procedure-before", self.upstream() | {"procedureSources": [separate, answer]})
        candidates = get_json(folder / "review/associated/upstream-candidates.json")
        row = next(row for row in candidates["checks"] if row["statement"] == "判令被告付款。")
        self.assertEqual(candidates["procedureSources"][0]["id"], separate["evidence_id"])
        self.assertTrue(all(item["id"] != separate["evidence_id"] for check in candidates["checks"] for item in check["sources"]))
        confirmed = {"sourceKey": "source-1", "confirmed": True,
                     "case": {"side": "被告", "plaintiff": "合成甲", "defendant": "合成乙"},
                     "checks": {row["candidate_id"]: {"approved": True, "anchors": row["anchors"], "issue": "诉请对照",
                                                      "matter": "设备A", "procedureSourceIds": [separate["evidence_id"], answer["evidence_id"]]}}}
        folder = self.prepare_folder("procedure-after", self.upstream(confirmed) | {"procedureSources": [separate, answer]})
        associated = folder / "review/associated"
        profile = get_json(folder / "review-profile.json")
        self.assertEqual(profile["first_instance"]["checks"][row["candidate_id"]]["sources"][0]["source"]["evidence_id"],
                         separate["evidence_id"])
        self.assertEqual(profile["first_instance"]["checks"][row["candidate_id"]]["sources"][1]["purpose"], "original_defense")
        self.assertEqual(get_json(associated / "case.snapshot.json")["procedure_sources"], [separate, answer])
        self.assertNotIn(separate["evidence_id"], {row["evidence_id"] for row in get_json(associated / "case.catalog.json")["initial_evidence"]})
        policy = online_review_policy(folder, profile=profile, allow_model=False)
        settings, authority, _, loaded, _, _ = prepare(folder / "review", policy, bind_desktop_policy=True)
        self.assertIn(separate["evidence_id"], authority.procedure_sources)
        self.assertNotIn(separate["evidence_id"], settings.catalog.initial)
        self.assertEqual(loaded["first_instance"], profile["first_instance"])
