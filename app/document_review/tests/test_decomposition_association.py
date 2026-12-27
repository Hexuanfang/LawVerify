import hashlib
import json
import sqlite3
import unittest
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from document_review.association import (associate, attach_evidence, authority_snapshot, candidate, fragment_blocks,
                                         get_json, put_json, retrieve_candidates, source_catalog)
from document_review.decomposition import PLAN_FILE, build_decomposition, fingerprint, rebind_decomposition
from document_review.decomposition_association import (associate_claims, candidate_clusters, confirmed_source_map,
                                                       validate_association_binding, verify_association_sources)
from document_review.decomposition_claims import extract_decomposition
from document_review.decomposition_normalization import amount_value
from document_review.decomposition_queries import allocate_candidates, candidate_features, map_check, query_views
from document_review.decomposition_review import review_decomposition
from document_review.desktop import LocalParagraphMarker
from document_review.docx import read_document
from retrieval.doclingrag.index import Evidence, add_evidence, initialize
from retrieval.doclingrag.provenance import store_provenance
from test_screening import docx, paragraph
import test_decomposition_review as d5


FACT = ["DOCUMENT", "CASE_EVIDENCE"]
CROSS = ["DOCUMENT", "PROCEDURE_SOURCE"]


def spec(quote, kind="E-FACT", polarity="AFFIRM", modality="ASSERTED", sources=None, attrs=None):
    return (quote, kind, polarity, modality, sources or FACT, attrs or {})


class D6AssociationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.count = 0

    def case(self, title, body, evidence, specs=(), *, procedures=(), restrictions=(), material_scopes=None, content=None, marker=None,
             stage="first_instance", online=True):
        self.count += 1
        folder = self.root / str(self.count)
        folder.mkdir()
        index = folder / "index.sqlite"
        identities = {}
        rows = []
        for i, item in enumerate(evidence):
            path, doc_id, text, *position = item
            pages = tuple(position[0]) if position else (1,)
            locator = position[1] if len(position) > 1 else f"第 {pages[0]} 页 · 第{i+1}段" if pages else f"段落{i+1}"
            identities[path] = (doc_id, "v1", hashlib.sha256(path.encode()).hexdigest())
            rows.append(Evidence(path, locator, pages, text))
        with closing(sqlite3.connect(index)) as db, db:
            initialize(db)
            add_evidence(db, rows)
            store_provenance(db, {"case_id": "case", "snapshot_id": "app-1"}, identities)
        scope, documents = source_catalog(index)
        path = folder / "draft.docx"
        docx(path, content if content is not None else "".join(paragraph(text) for text in (title, *body)))
        report = read_document(path, include_structure=True)
        authority = authority_snapshot(scope, documents, report, None, material_scopes=material_scopes,
                                       procedure_sources=list(procedures))
        context = {"filename": title + ".docx", "confirmed_type": title, "model_transfer_allowed": online,
                   "material_restrictions": list(restrictions), "procedure_sources": [{key: row[key] for key in
                   ("evidence_id", "document_id", "document_version", "kind")} for row in procedures]}
        structure = build_decomposition(report, scope, authority["snapshot"], {"track": "litigation", "stage": stage}, documents, context=context)
        marker = marker or d5.FixedReview(specs)
        plan = review_decomposition(structure, extract_decomposition(structure, marker), marker)
        blocks = [fragment for raw in report["blocks"] if raw["kind"] != "heading" for fragment in fragment_blocks(raw)]
        initial = attach_evidence(blocks, index, scope, documents, 1, 5, {})
        self.info = (plan, index, scope, documents, blocks, authority, initial)
        self.queries = []
        return plan

    def retrieve(self, queries):
        self.queries.extend(queries)
        _, index, scope, docs, *_ = self.info
        return retrieve_candidates([{"text": query} for query in queries], index, scope, docs, 1, 5, {}, None, 1)

    def associated(self, *, retrieve=None, **kwargs):
        return associate_claims(*self.info, retrieve=retrieve or self.retrieve, **kwargs)

    def integrity(self, plan):
        _, index, scope, _, _, authority, _ = self.info
        self.assertIn(plan["association"]["state"], {"COMPLETE", "PARTIAL"})
        self.assertEqual(plan["plan_digest"], fingerprint({k: v for k, v in plan.items() if k != "plan_digest"}))
        validate_association_binding(plan, scope)
        verify_association_sources(plan, scope, index, authority)
        self.assertEqual({r["check_id"] for r in plan["dispatch_mapping"]}, set(plan["review"]["released_check_ids"]))
        self.assertTrue(all(r["approval_state"] == "AWAITING_EXISTING_APPROVAL" for r in plan["dispatch_mapping"]))
        self.assertTrue(all(len(r["initial_evidence_ids"]) <= 20 for r in plan["association"]["fragment_allocations"]))

    def test_loan_totals_locate_contract_by_unique_number_without_inferring_support(self):
        number = "借款编号：L1"
        targets = ["利息合计：1755.62元", "借款本金余额：80000元"]
        evidence = [("借款合同.docx", "contract", number + "\n借款人：甲\n合同本金：100000.00\n年利率：12%")]
        for numbers in ([number], [number, "借款编号：L2"]):
            self.case("民事起诉状", ["事实与理由", *numbers, *targets], evidence,
                      [spec(line) for line in numbers] + [spec(line, "E-CALC") for line in targets],
                      material_scopes={"contract": {"kind": "借款合同"}})
            plan = self.associated()
            self.integrity(plan)
            checks = {row["check_id"]: row["statement"] for row in plan["checks"]}
            views = [view for query in plan["association"]["queries"] if query["text"] == number
                     for view in query["views"] if view["view_kind"] == "CALC_INPUT"]
            self.assertEqual({checks[view["check_id"]] for view in views}, set(targets) if len(numbers) == 1 else set())

    def test_appeal_deadline_receipt_is_bound_only_to_the_correct_appellant_and_case(self):
        number = "（2025）沪0101民初100号"
        fields = [f"原审案号：{number}", "上诉人：甲", "上诉期限：2025-06-03", "裁判类型：民事判决书", "送达日期：2025-05-16"]
        receipt = f"案号：{number}\n受送达人：甲\n送达文书：民事判决书\n送达方式：直接送达\n签收状态：已签收\n送达日期：2025-05-16"
        evidence = [("回证.docx", "receipt", receipt), ("他人.docx", "other", receipt.replace("甲", "乙")),
                    ("他案.docx", "other-case", receipt.replace("100号", "101号"))]
        self.case("民事上诉状", fields, evidence, stage="second_instance",
                  material_scopes={key: {"kind": "送达回证"} for _, key, _ in evidence})
        plan = self.associated()
        self.integrity(plan)
        self.assertEqual([row["statement"] for row in plan["checks"]], fields)
        self.assertEqual([row["element_type"] for row in plan["checks"]], ["E-FACT", "E-SUBJ", "E-CALC", "E-FACT", "E-FACT"])
        catalog = {row["evidence_id"]: row for row in plan["association"]["candidate_catalog"]}
        self.assertEqual({row["document_id"] for row in catalog.values()}, {"receipt"})
        self.assertFalse(plan["association"]["initial_evidence_ids"])
        mappings = {row["check_id"]: row for row in plan["dispatch_mapping"]}
        for row in plan["checks"]:
            ids = mappings[row["check_id"]]["procedure_candidate_ids"]
            self.assertEqual(len(ids), int(row["statement"] in (fields[1], fields[4])))

    def test_dc03_separate_agreement_and_delivery_queries(self):
        quotes = ["双方签订借款合同约定本金50万元", "原告随后实际转账交付50万元"]
        self.case("民事起诉状", ["事实与理由", "，".join(quotes)+"。"],
                  [("借款合同.pdf", "contract", "双方签订借款合同约定本金50万元，借期一年。"),
                   ("银行回单.pdf", "bank", "原告随后实际转账交付50万元。")], [spec(q) for q in quotes],
                  material_scopes={"contract": {"kind": "合同"}, "bank": {"kind": "银行流水"}})
        plan = self.associated()
        self.integrity(plan)
        checks = {row["check_id"]: row for row in plan["checks"]}
        catalog = {r["evidence_id"]: r for r in plan["association"]["candidate_catalog"]}
        sources = [r for r in plan["association"]["source_results"] if r["source_kind"] == "CASE_EVIDENCE"]
        self.assertEqual(len(sources), 2)
        for source in sources:
            first = source["allocated_ids"][0]
            expected = "contract" if "约定" in checks[source["check_id"]]["statement"] else "bank"
            self.assertEqual(catalog[first]["document_id"], expected)
        query_text = {r["text"] for r in plan["association"]["queries"]}
        self.assertTrue(set(quotes) <= query_text)
        self.assertIn("，".join(quotes)+"。", query_text)
        self.assertEqual(len(self.queries), len(set(self.queries)))

    def test_dc05_response_procedure_isolation_and_relative_period_context(self):
        quotes = ["原告所称4月1日付款3万元与事实不符", "答辩人于4月11日付款3.5万元", "此后未再付款"]
        procedures = [{"evidence_id": "procedure-plaintiff", "document_id": "opponent", "document_version": "v1", "path": "procedure/opponent",
                       "kind": "民事起诉状", "locator": {"location": {"position": "专项文书片段1", "pages": [1]}}, "text": "原告称4月1日付款3万元。"}]
        self.case("答辩状", [quotes[0]+"。", "，".join(quotes[1:])+"。"],
                  [("银行回单.pdf", "bank", "答辩人于4月11日付款3.5万元。"),
                   ("民事起诉状.docx", "pleading", "民事起诉状\n答辩人于4月11日付款3.5万元。")],
                  [spec(quotes[0], "E-CROSS", "NEGATE", "REPORTED", CROSS, {"speaker": "原告", "stance": "DENY"}), spec(quotes[1]), spec(quotes[2], polarity="NEGATE")],
                  procedures=procedures)
        plan = self.associated()
        self.integrity(plan)
        catalog = {r["evidence_id"]: r for r in plan["association"]["candidate_catalog"]}
        self.assertFalse(any(row["document_id"] == "pleading" for row in catalog.values()))
        procedure, = [r for r in plan["association"]["source_results"] if r["source_kind"] == "PROCEDURE_SOURCE"]
        self.assertEqual(procedure["candidate_ids"], ["procedure-plaintiff"])
        self.assertNotIn("procedure-plaintiff", plan["association"]["initial_evidence_ids"])
        negative = next(r for r in plan["association"]["source_results"] if r["source_kind"] == "CASE_EVIDENCE" and "complete_period" in r["missing_inputs"])
        self.assertIn("complete_period", negative["missing_inputs"])
        views = [q for q in plan["association"]["queries"] if q["query_id"] in negative["query_ids"]]
        self.assertTrue(any(quotes[1] in q["text"] and quotes[2] in q["text"] for q in views))

    def test_dc06_same_amount_different_account_stays_separate(self):
        q1 = "答辩人于5月10日就合同A支付5万元至账户A"
        q2 = "于同日就合同B支付5万元至账户B"
        self.case("答辩状", [q1+"，"+q2+"。"], [("A.pdf", "A", q1+"。"), ("B.pdf", "B", q2+"。")], [spec(q1), spec(q2)])
        plan = self.associated()
        self.integrity(plan)
        checks = {r["check_id"]: r for r in plan["checks"]}
        catalog = {r["evidence_id"]: r for r in plan["association"]["candidate_catalog"]}
        sources = [r for r in plan["association"]["source_results"] if r["source_kind"] == "CASE_EVIDENCE"]
        self.assertEqual(len(sources), 2)
        for source in sources:
            expected = "A" if "账户A" in checks[source["check_id"]]["statement"] else "B"
            self.assertTrue(source["allocated_ids"])
            self.assertEqual({catalog[eid]["document_id"] for eid in source["allocated_ids"]}, {expected})

    def test_dc07_one_evidence_two_purposes_get_independent_context(self):
        table = (paragraph("证据清单") + '<w:tbl><w:tr><w:trPr><w:tblHeader/></w:trPr>'
                 + ''.join(f'<w:tc>{paragraph(t)}</w:tc>' for t in ("证据编号", "证据名称", "证明目的")) + '</w:tr><w:tr>'
                 + ''.join(f'<w:tc>{paragraph(t)}</w:tc>' for t in ("02", "微信聊天记录", "承认欠款并构成欺诈")) + '</w:tr></w:tbl>')
        self.case("证据清单", [], [("微信聊天.pdf", "chat", "微信聊天记录，承认欠款。"), ("微信聊天.pdf", "chat", "微信聊天记录，构成欺诈相关陈述。")],
                  [spec("承认欠款", "E-PURP"), spec("构成欺诈", "E-PURP")], content=table)
        plan = self.associated()
        self.integrity(plan)
        source_results = {r["check_id"]: r for r in plan["association"]["source_results"] if r["source_kind"] == "CASE_EVIDENCE"}
        queries = {row["query_id"]: row["text"] for row in plan["association"]["queries"]}
        purposes = [c for c in plan["checks"] if c["element_type"] == "E-PURP"]
        self.assertEqual(len(purposes), 2)
        for purpose in purposes:
            texts = [queries[qid] for qid in source_results[purpose["check_id"]]["query_ids"]]
            self.assertTrue(any("微信聊天记录" in text and purpose["statement"] in text for text in texts))

    def test_dc08_missing_target_and_legal_intent_do_not_search_procedure_as_fact(self):
        q = "对证据X的真实性不予认可，理由为签署信息不明"
        self.case("质证意见", [q+"。"], [("普通合同.pdf", "contract", "签署信息。")],
                  [spec(q,"E-CROSS","NEGATE","ASSERTED",CROSS,{"stance":"DENY"})])
        plan = self.associated()
        self.integrity(plan)
        requirement = next(r for r in plan["association"]["source_results"] if r["source_kind"] == "PROCEDURE_SOURCE")
        self.assertEqual(requirement["state"], "SOURCE_SCOPE_UNCONFIRMED")
        self.assertEqual(requirement["candidate_ids"], [])
        self.case("民事起诉状", ["《测试法》第一条。"], [], online=False)
        legal = self.associated()
        self.assertEqual(self.queries, [])
        row = next(r for r in legal["association"]["source_results"] if r["source_kind"] == "STATUTE")
        self.assertEqual(row["state"], "PERMISSION_REQUIRED")
        self.assertEqual(row["legal_intent"]["source_hint"], ["《测试法》第一条"])

    def test_dc18_cross_fragment_mapping_and_repeated_anchor(self):
        q = "甲转账100元"
        class JointMarker(d5.FixedReview):
            def review_claims(self,batch):
                refs = [{"id": item["id"], "quote": quote} for quote in (q,"该笔转账的流水号为TX-01") for item in batch if quote in item["text"]]
                if len(refs) != 2:
                    return super().review_claims(batch)
                result = {"blocks":[{"id":item["id"],"unresolved":[]} for item in batch], "checks": [{"element_type":"E-FACT","anchors":refs,
                           "annotations":[{"field":"polarity","value":"AFFIRM","anchor":refs[0]}, {"field":"modality","value":"ASSERTED","anchor":refs[0]}], "source_kinds":FACT}]}
                return result
            def repair_claims(self,batch,issues):
                return self.review_claims(batch)
        structure = self.case("民事起诉状", [q+"。", "该笔转账的流水号为TX-01。"], [("回单.pdf","bank","甲转账100元，流水号为TX-01。")], marker=JointMarker([]))
        self.assertEqual(len(structure["review"]["released_check_ids"]),1)
        plan = self.associated()
        self.integrity(plan)
        m, = plan["dispatch_mapping"]
        self.assertEqual(m["mapping_state"], "CROSS_FRAGMENT_MAPPING_PENDING")
        self.assertEqual(m["initial_evidence_ids"], [])
        self.assertTrue(any(row["candidate_ids"] for row in plan["association"]["source_results"] if row["source_kind"] == "CASE_EVIDENCE"))
        repeated = "📄 2025年5月10日甲向乙转账1万元"
        self.case("民事起诉状", [repeated+"。",repeated+"。"], [("回单.pdf","bank",repeated+"。")], [spec(repeated)])
        plan = self.associated()
        self.integrity(plan)
        m, = plan["dispatch_mapping"]
        self.assertEqual(m["mapping_state"], "REPEATED_ANCHOR")
        self.assertEqual(len(m["anchor_refs"]),2)

    def test_dc22_stale_index_and_excluded_page_block_queries(self):
        q = "甲于5月1日交付100元"
        self.case("民事起诉状", [q+"。"], [("凭证.pdf","doc",q+"。")], [spec(q)])
        plan,index,scope,docs,blocks,authority,initial = self.info
        stale = associate_claims(plan,index,{**scope,"index_generation":"different"},docs,blocks,authority,initial,retrieve=lambda _: self.fail("旧索引不得检索"))
        self.assertEqual(stale["association"]["state"], "UNAVAILABLE")
        self.assertEqual(stale["dispatch_mapping"], [])
        self.case("民事起诉状", [q+"。"], [("混合材料.pdf","doc",q+"。",[1])], [spec(q)],
                  restrictions=[{"materialId":"doc","excluded":False,"pages":[1],"lockedPages":[1]}])
        rejected = self.associated(retrieve=lambda _: self.fail("排除页仍入库时应阻断"))
        self.assertEqual(rejected["association"]["reason"], "ASSOCIATION_SCOPE_OR_INDEX_INVALID")

    def test_forged_search_candidate_and_partial_query_failure(self):
        q1,q2="甲实际交付100元","甲实际交付200元"
        self.case("民事起诉状", [q1+"。",q2+"。"], [("交付.pdf","doc",q1+"。"),("交付.pdf","doc",q2+"。")], [spec(q1),spec(q2)])
        # 对照旧入口明确失败，不复用这两段结果；新查询只完成一个合法候选。
        for block in self.info[4]:
            block["checks"][0]["status"] = "failed"
        def retrieve(queries):
            rows = self.retrieve(queries)
            for query in rows:
                if q2 in query:
                    rows[query] = None
                elif rows[query]:
                    rows[query].append({**rows[query][0],"text":"伪造原文"})
            return rows
        plan = self.associated(retrieve=retrieve)
        self.integrity(plan)
        self.assertTrue(any(r["state"] == "QUERY_FAILED" for r in plan["association"]["queries"]))
        self.assertTrue(any(r.get("rejected_candidates",0) for r in plan["association"]["queries"]))
        self.assertTrue(all(r.get("text") != "伪造原文" for r in plan["association"]["candidate_catalog"]))

    def test_approved_exact_source_id_retrieved_even_with_empty_query(self):
        q = "甲实际交付100元"
        plan = self.case("民事起诉状", [q+"。"], [("交付.pdf","doc",q+"。")], [spec(q)])
        source = self.info[-1][0]
        check = plan["checks"][0]
        anchors = [{k:a[k] for k in ("start","end","quote")} for a in check["anchors"]]
        old = {"candidates":[{"candidate_id":"old-check","anchors":anchors}]}
        upstream = {"confirmed":{"checks":{"old-check":{"approved":True,"anchors":anchors,"evidenceId":source["evidence_id"]}}}}
        self.assertEqual(confirmed_source_map(plan,old,upstream), {check["check_id"]:[source["evidence_id"]]})
        for block in self.info[4]:
            block["checks"][0]["status"] = "failed"
        associated = self.associated(retrieve=lambda qs:{q:[] for q in qs},review_plan=old,upstream=upstream)
        self.integrity(associated)
        result = next(r for r in associated["association"]["source_results"] if r["source_kind"] == "CASE_EVIDENCE")
        self.assertEqual(result["specified_candidate_ids"],[source["evidence_id"]])
        self.assertEqual(result["allocated_ids"][0],source["evidence_id"])

    def test_transaction_counterevidence_and_adjacent_cluster(self):
        q = "甲于5月1日转账100元，流水号为TX-01"
        self.case("民事起诉状", [q+"。"], [
            ("回单.pdf", "bank", q+"。", [1], "第 1 页 · 第1段"),
            ("回单.pdf", "bank", q+"，收到款项。", [1], "第 1 页 · 第2段"),
            ("复核回单.pdf", "counter", "甲于5月1日转账120元，流水号为TX-01。"),
            ("其他回单.pdf", "other", "甲于5月1日转账100元，流水号为TX-02。"),
        ], [spec(q)])
        plan = self.associated()
        self.integrity(plan)
        association = plan["association"]
        source = next(r for r in association["source_results"] if r["source_kind"] == "CASE_EVIDENCE")
        by_id = {r["evidence_id"]: r for r in association["candidate_catalog"]}
        details = source["candidate_details"]
        self.assertTrue(any(by_id[eid]["document_id"] == "counter" and row["candidate_role"] == "POTENTIAL_COUNTEREVIDENCE" for eid, row in details.items()))
        self.assertFalse(any(by_id[eid]["document_id"] == "other" for eid in source["allocated_ids"]))
        self.assertTrue(any(len(cluster["candidate_ids"]) == 2 and all(by_id[eid]["document_id"] == "bank" for eid in cluster["candidate_ids"]) for cluster in association["clusters"]))

    def test_numbered_payment_records_are_ranked_by_complete_event(self):
        text = "甲公司于2025年7月5日支付编号AB-19的货款人民币7893元。"
        check = {"statement": text, "polarity": "AFFIRM", "fields": []}
        source = {"source_hint": [], "expected_material_kinds": []}
        def features(value):
            return candidate_features(check, {"text": value, "path": "scan.pdf"}, source)
        self.assertEqual(features(text.replace("7893", "7 893")), (4, 2, False, False))
        self.assertEqual(features(text.replace("7893", "8 900")), (4, 1, True, False))
        self.assertTrue(features(text.replace("AB-19", "AB-20"))[-1])

    def test_equivalent_money_and_date_formats_are_not_counterevidence(self):
        check = {"statement": "甲于2025年4月8日转账100.00元，流水号为TX-01", "polarity": "AFFIRM",
                 "fields": [{"name": "amount", "raw": "100.00元", "value": amount_value("100.00元")}]}
        source = {"source_hint": [], "expected_material_kinds": []}
        identity, fields, counter, scope_conflict = candidate_features(
            check, {"text": "甲于2025-04-08转账100元，流水号为TX-01"}, source)
        self.assertGreater(identity, 0)
        self.assertEqual(fields, 2)
        self.assertFalse(counter)
        self.assertFalse(scope_conflict)
        wrapped = {"text": "甲于2025年4月8\n日转账100元，流水号为TX-01"}
        self.assertEqual(candidate_features(check, wrapped, source)[1], 2)
        self.assertTrue(candidate_features(check, {"text": "甲于2025-04-08转账120元，流水号为TX-01"}, source)[2])

    def test_amount_format_does_not_create_false_claim_conflict(self):
        quotes = ["甲于5月1日转账100.00元，流水号为TX-01", "甲于5月1日转账100元，流水号为TX-01",
                  "甲于5月1日转账120元，流水号为TX-01"]
        plan = self.case("民事起诉状", [quote+"。" for quote in quotes],
                         [("回单.pdf", "bank", quotes[0]+"。")], [spec(quote) for quote in quotes])
        statements = {row["check_id"]: row["statement"] for row in plan["checks"]}
        conflicts = {frozenset((statements[row["source_check_id"]], statements[row["target_check_id"]]))
                     for row in plan["relations"] if row["relation_type"] == "CONFLICTS_WITH"}
        self.assertNotIn(frozenset(quotes[:2]), conflicts)
        self.assertIn(frozenset((quotes[0], quotes[2])), conflicts)

    def test_evidence_amount_matching_respects_explicit_hkd_currency(self):
        check = {"statement":"甲转账100港元，流水号为TX-01", "polarity":"AFFIRM", "fields":[
            {"name":"amount","raw":"100港元","value":amount_value("100港元"),"currency":"HKD"}]}
        source = {"source_hint":[],"expected_material_kinds":[]}
        same = candidate_features(check,{"text":"甲转账港币100.00元，流水号为TX-01"},source)
        different = candidate_features(check,{"text":"甲转账人民币100元，流水号为TX-01"},source)
        self.assertEqual(same[1],1)
        self.assertFalse(same[2])
        self.assertEqual(different[1],0)
        self.assertTrue(different[2])

    def test_contract_and_order_identity_distinguish_same_amount_and_different_field(self):
        source = {"source_hint": [], "expected_material_kinds": []}
        for statement, amount, other, difference, unrelated_field in [
            ("合同编号C-1001，合同总价10000元", "10000元", "合同号C-1002，合同总价10000元",
             "合同号C-1001，合同总价9000元", "合同号C-1001，实际付款9000元"),
            ("订单编号PO-1001，订单金额为500元", "500元", "订单号PO-1002，订单金额为500元",
             "订单号PO-1001，订单金额为600元", "订单号PO-1001，已付600元"),
        ]:
            with self.subTest(statement=statement):
                check = {"statement": statement, "polarity": "AFFIRM", "fields": [
                    {"name": "amount", "raw": amount, "value": amount_value(amount)}]}
                self.assertTrue(candidate_features(check, {"text": other}, source)[3])
                identity, _, counter, scope_conflict = candidate_features(check, {"text": difference}, source)
                self.assertGreater(identity, 0)
                self.assertTrue(counter)
                self.assertFalse(scope_conflict)
                self.assertFalse(candidate_features(check, {"text": unrelated_field}, source)[2])

    def test_contract_amount_counterevidence_reaches_authorized_initial_catalog(self):
        q = "双方签订合同编号C-1001的合同，合同总价为10000元"
        self.case("民事起诉状", [q+"。"], [
            ("签署合同.pdf", "contract", q+"。"),
            ("对照合同.pdf", "counter", "合同号C-1001，合同总价为9000元。"),
            ("其他合同.pdf", "other", "合同号C-1002，合同总价为10000元。"),
            ("付款凭证.pdf", "payment", "合同号C-1001，实际付款9000元。"),
        ], [spec(q)])
        plan = self.associated()
        self.integrity(plan)
        association = plan["association"]
        source = next(row for row in association["source_results"] if row["source_kind"] == "CASE_EVIDENCE")
        by_id = {row["evidence_id"]: row for row in association["candidate_catalog"]}
        classified = {by_id[eid]["document_id"]: detail["candidate_role"] for eid, detail in source["candidate_details"].items()}
        self.assertEqual(classified.get("counter"), "POTENTIAL_COUNTEREVIDENCE")
        self.assertNotEqual(classified.get("payment"), "POTENTIAL_COUNTEREVIDENCE")
        self.assertIn("counter", {by_id[eid]["document_id"] for eid in source["allocated_ids"]})
        self.assertNotIn("other", {by_id[eid]["document_id"] for eid in source["allocated_ids"]})

    def test_identifier_view_supplies_counter_candidate_when_original_results_omit_it(self):
        q = "双方签订合同编号C-1001的设备采购合同，合同总价为10000元"
        supporting = [(f"合同复印件{i}.pdf", f"support-{i}", q+f"。复印件第{i+1}份。") for i in range(5)]
        self.case("民事起诉状", [q+"。"], [*supporting,
            ("合同补充记录.pdf", "counter", "合同号C-1001，合同总价为9000元。"),
            ("其他合同.pdf", "other", "合同号C-1002，合同总价为10000元。"),
        ], [spec(q)])
        plan, index, scope, documents, blocks, authority, _ = self.info
        # 固定原段返回的五个原件候选，隔离查询视角的影响；所有候选仍须通过正常索引回查。
        with closing(sqlite3.connect(index)) as db:
            entries = [candidate({"case_id":scope["case_id"], "path":path, "document_id":documents[path]["document_id"],
                                  "document_version":documents[path]["document_version"], "text":body,
                                  "location":{"position":position,"pages":json.loads(pages)}}, documents, scope["case_id"])
                       for path, position, pages, body in db.execute("SELECT source,position,pages,body FROM evidence ORDER BY id")]
        initial = [row for row in entries if row["document_id"].startswith("support-")]
        counter = next(row for row in entries if row["document_id"] == "counter")
        for block in blocks:
            block["citations"]["evidence"] = initial
            block["checks"][0].update(status="candidates", evidence_ids=[row["evidence_id"] for row in initial])
        self.info = (plan, index, scope, documents, blocks, authority, initial)
        result = self.associated(retrieve=lambda queries: {q: [counter] if q == "C-1001" else initial for q in queries})
        plan = result
        self.integrity(plan)
        association = plan["association"]
        self.assertIn("C-1001", {row["text"] for row in association["queries"]})
        source = next(row for row in association["source_results"] if row["source_kind"] == "CASE_EVIDENCE")
        by_id = {row["evidence_id"]: row for row in association["candidate_catalog"]}
        self.assertIn("counter", {by_id[eid]["document_id"] for eid in source["allocated_ids"]})

    def test_identifier_view_requires_one_typed_identity(self):
        for quote, expected in [
            ("合同编号C-1001，合同号C-1001，合同总价10000元", ["C-1001"]),
            ("合同编号C-1001，订单号C-1001，合同总价10000元", []),
            ("合同编号C-1001与合同编号C-1002", []),
        ]:
            with self.subTest(quote=quote):
                views = query_views({"anchors": [{"quote": quote, "start": 0, "end": len(quote)}]},
                                    [], {}, {"occurrences": []})
                self.assertEqual([row["text"] for row in views if row["view_kind"] == "CLAIM_PART"], expected)

    def test_required_source_keeps_non_counter_candidate_before_reserving_counter(self):
        for limit in (1, 2):
            row = {"requirement_id":"r", "check_id":"c", "source_kind":"CASE_EVIDENCE", "required":True,
                   "allocated_ids":[], "slots":[{"slot_id":"r", "candidate_ids":["counter", "candidate"], "allocated_ids":[],
                   "candidate_details":{"counter":{"identity_match":4,"candidate_role":"POTENTIAL_COUNTEREVIDENCE"},
                                        "candidate":{"identity_match":3,"candidate_role":"CANDIDATE"}}}]}
            mapping = [{"check_id":"c", "fragment_id":"f", "initial_evidence_ids":[]}]
            ids, _ = allocate_candidates({"r":row}, mapping, {"counter":{}, "candidate":{}}, fragment_limit=limit)
            self.assertEqual(ids, ["candidate", "counter"][:limit])

    def test_no_review_release_makes_no_fact_queries(self):
        q = "甲实际交付100元"
        self.case("民事起诉状", [q+"。"], [("交付.pdf", "doc", q+"。")], [spec(q)], online=False)
        result = self.associated(retrieve=lambda _: self.fail("未放行主张不应查询"))
        self.assertEqual(result["association"]["reason"], "NO_RELEASED_CHECKS")
        self.assertEqual(result["association"]["queries"], [])
        self.assertEqual(result["dispatch_mapping"], [])

    def test_approved_prior_judgment_uses_specialized_index_channel(self):
        number = "（2025）京01民初1号"
        quote = "一审认定被告已付全部货款错误"
        self.case("民事上诉状", [quote+"。"], [
            ("一审裁判.pdf", "judgment", f"民事判决书\n{number}\n一审认定被告已付全部货款。"),
            ("其他裁判.pdf", "wrong", "民事判决书\n（2025）京01民初2号\n一审认定被告已付全部货款。"),
        ], [spec(quote, "E-ERR", "AFFIRM", "REPORTED", CROSS, {"speaker":"一审"})],
            stage="second_instance", material_scopes={"judgment":{"kind":"民事判决书"},"wrong":{"kind":"民事判决书"}})
        result = self.associated(own_cases={"judgment":number}, retrieve=lambda _: self.fail("原审比较不应查询普通证据"))
        self.integrity(result)
        association = result["association"]
        procedure = next(row for row in association["source_results"] if row["source_kind"] == "PROCEDURE_SOURCE")
        self.assertEqual(procedure["state"], "PROCEDURE_CANDIDATES")
        self.assertTrue(procedure["candidate_ids"])
        self.assertEqual({row["document_id"] for row in association["candidate_catalog"]}, {"judgment"})
        self.assertTrue(all(row["source_channel"] == "AUTHORIZED_INDEX_PROCEDURE" for row in association["candidate_catalog"]))
        self.assertEqual(association["initial_evidence_ids"], [])

    def test_budget_20_per_fragment_500_catalog_and_required_first(self):
        reqs, mappings, catalog = {}, [], {}
        for i in range(27):
            for j in range(21):
                cid,rid,eid = f"c{i}-{j}",f"r{i}-{j}",f"e{i}-{j}"
                catalog[eid] = {}
                mappings.append({"check_id":cid,"fragment_id":f"f{i}","initial_evidence_ids":[]})
                reqs[rid] = {"requirement_id":rid,"check_id":cid,"source_kind":"CASE_EVIDENCE","required":j!=0,"allocated_ids":[],
                             "slots":[{"slot_id":rid,"candidate_ids":[eid],"allocated_ids":[]}]}
        ids,frags=allocate_candidates(reqs,mappings,catalog)
        self.assertEqual(len(ids),500)
        self.assertTrue(all(len(f["initial_evidence_ids"])<=20 for f in frags))
        self.assertFalse(any(eid.endswith("-0") for eid in ids))
        self.assertTrue(any(r["slots"][0]["allocation_state"]=="BUDGET_PENDING" for r in reqs.values()))

    def test_same_budget_protects_original_ranking_until_specific_source_matches(self):
        original = [f"original-{i}" for i in range(1, 6)]
        unrelated = "weak-independent"
        exact = "exact-transaction"
        catalog = {eid: {} for eid in original + [unrelated, exact]}
        original_details = {eid: {"view_ranks": [[2, i]], "candidate_role": "CANDIDATE"} for i, eid in enumerate(original, 1)}
        def requirement(cid, specific=False):
            details = {**original_details, unrelated: {"view_ranks": [[0, 1]], "candidate_role": "CANDIDATE"}}
            ids = [unrelated, *original]
            if specific:
                ids.insert(0, exact)
                details[exact] = {"view_ranks": [[0, 1]], "identity_match": 4, "candidate_role": "CANDIDATE"}
            return {"requirement_id":cid,"check_id":cid,"source_kind":"CASE_EVIDENCE","required":True,"allocated_ids":[],
                    "slots":[{"slot_id":cid,"candidate_ids":ids,"candidate_details":details,"allocated_ids":[]}]}
        for specific in (False, True):
            rows = {"a":requirement("a",specific),"b":requirement("b")}
            mappings = [{"check_id":cid,"fragment_id":"f","initial_evidence_ids":[]} for cid in rows]
            ids, _ = allocate_candidates(rows, mappings, catalog, fragment_limit=5)
            expected = {exact,*original[:4]} if specific else set(original)
            self.assertEqual(set(ids),expected)
            self.assertTrue(all(row["allocated_ids"] for row in rows.values()))

    def test_several_atomic_claims_do_not_each_expand_with_weak_unanchored_candidates(self):
        mappings = [{"check_id":cid,"fragment_id":"f","initial_evidence_ids":[]} for cid in ("a","b")]
        reqs = {}
        for cid, specific in (("a","direct"),("b","counter")):
            details = {"original":{"view_ranks":[[2,1]],"candidate_role":"CANDIDATE"},
                       "weak-"+cid:{"view_ranks":[[0,1]],"candidate_role":"CANDIDATE"},
                       specific:{"view_ranks":[[0,2]],"candidate_role":"POTENTIAL_COUNTEREVIDENCE" if cid=="b" else "CANDIDATE",
                                 "identity_match":4}}
            reqs[cid] = {"requirement_id":cid,"check_id":cid,"source_kind":"CASE_EVIDENCE","required":True,"allocated_ids":[],
                         "slots":[{"slot_id":cid,"candidate_ids":[specific,"original","weak-"+cid],"candidate_details":details,"allocated_ids":[]}]}
        result, _ = allocate_candidates(reqs,mappings,{eid:{} for eid in ("original","direct","counter","weak-a","weak-b")})
        self.assertEqual(set(result),{"original","direct","counter"})
        self.assertTrue(all(row["allocated_ids"] for row in reqs.values()))

    def test_scope_bound_cache_rebind_and_tamper(self):
        q="甲实际交付100元"
        self.case("民事起诉状",[q+"。"],[("交付.pdf","doc",q+"。")],[spec(q)])
        associated=self.associated()
        self.integrity(associated)
        _, index, scope, _, _, authority, _=self.info
        new_scope={**scope,"snapshot_id":"app-2"}
        new_snapshot={**associated["snapshot"],"snapshot_id":"app-2"}
        rebound=rebind_decomposition(associated,associated["snapshot"],new_snapshot,new_scope)
        with closing(sqlite3.connect(index)) as db, db:
            db.execute("UPDATE index_scope SET snapshot_id='app-2' WHERE singleton=1")
        verify_association_sources(rebound,new_scope,index,{**authority,"snapshot":new_snapshot})
        self.assertEqual(rebound["association"]["input_identity"]["review_bound_run_key"],rebound["run_key"])
        forged=deepcopy(rebound)
        forged["association"]["candidate_catalog"][0]["text"]="伪造原文"
        forged["association"]["association_digest"]=fingerprint({k:v for k,v in forged["association"].items() if k!="association_digest"})
        with self.assertRaises(ValueError):
            validate_association_binding(forged,new_scope)

    def test_real_associate_publishes_internal_mapping_without_changing_legacy_checks(self):
        q="甲实际交付100元"
        self.case("民事起诉状",[q+"。"],[("交付.pdf","doc",q+"。")],[spec(q)])
        _,index,scope,_,_,_,_=self.info
        work=index.parent
        corpus=self.root/"materials"
        corpus.mkdir()
        put_json(work/"build.json",{"scope":scope,"corpus":str(corpus)})
        class Marker(d5.FixedReview):
            def mark(self,report): return LocalParagraphMarker().mark(report)
        associate(work,work/"draft.docx",Marker([spec(q)]),{"track":"litigation","stage":"first_instance"},models={},
                  decomposition_context={"confirmed_type":"民事起诉状","model_transfer_allowed":True})
        plan=get_json(work/"associated"/PLAN_FILE)
        legacy=get_json(work/"associated"/"connections.json")
        self.assertTrue(plan["dispatch_mapping"])
        self.assertTrue(plan["association"]["source_results"])
        self.assertNotIn("association",legacy)
        self.assertTrue(all(len(row["checks"])==1 and row["checks"][0]["query"]==row["text"] for row in legacy["blocks"]))


if __name__=="__main__":
    unittest.main()
