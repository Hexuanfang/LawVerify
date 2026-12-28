import os
import unittest
from copy import deepcopy
from unittest.mock import patch

import test_decomposition_association as d6
from document_review.association import PreparationCacheMiss, associate, get_json, put_json
from document_review.claim_handoff import claim_binding, merge_claim_evidence
from document_review.claim_results import build_claim_review
from document_review.decomposition import PLAN_FILE
from document_review.desktop import LocalParagraphMarker
from document_review.run_local import HARNESS, verify
from document_review.upstream import context_input, profile_for
from test_review_plan import Model, unused_search


class Marker(d6.d5.FixedReview):
    def mark(self, report):
        return LocalParagraphMarker().mark(report)


class D7Tests(unittest.TestCase):
    def test_party_statement_requires_same_explicit_roles_name_and_anchor(self):
        from document_review.claim_results import ordinary_matches

        text = "答辩人（被告）：陈某甲"
        mapping = {"primary_anchor_refs": [{"start": 6, "end": 6 + len(text), "quote": text}]}
        check = {"statement": text, "element_type": "E-SUBJ", "polarity": "AFFIRM", "modality": "ASSERTED"}

        def matches(statement, offset=6, **changes):
            row = {"claim_id": "party", "start": 0, "end": len(text), "quote": text, "statement": statement}
            item = {"text": text, "result": {"evidence": {"claims": [row]}}}
            return ordinary_matches({**check, **changes}, mapping, {"start": offset}, item)

        full = "陈某甲是本案的答辩人及被告"
        self.assertEqual(matches(full)[0][0], "EVIDENCE_CLAIM")
        for value in ("陈某乙是本案的答辩人及被告", "陈某甲是本案的答辩人及原告", "陈某甲是本案被告",
                      "陈某甲不是本案的答辩人及被告", "据称" + full, full + "并承认欠款"):
            self.assertFalse(matches(value), value)
        self.assertFalse(matches(full, offset=7))
        self.assertFalse(matches(full, polarity="NEGATE"))
        self.assertFalse(matches(full, modality="REPORTED"))
        self.assertFalse(matches(full, element_type="E-FACT"))

    def test_payment_after_explicit_denial_requires_review_of_both_originals(self):
        from document_review.claim_results import payment_period_conflicts

        denial = "被告自2023年4月1日后未再付"
        payment = "被告于2023年4月11日支付利息35,000元"
        fragments = {}

        def claim(fid, text, polarity):
            fragments[fid] = {"text": text + "。", "region_id": "body"}
            return {"element_type": "E-FACT", "speaker": "原告", "modality": "ASSERTED",
                    "fragment_id": fid, "polarity": polarity, "statement": text,
                    "anchors": [{"origin": "WORKING_DOCUMENT", "block_id": fid, "quote": text}],
                    "source_results": [{"source_kind": "DOCUMENT", "status": "SUPPORTED"}]}

        first = claim("b2", denial, "NEGATE")
        second = claim("b3", payment, "AFFIRM")
        self.assertEqual(list(payment_period_conflicts([second, first], fragments)), [(first, second)])
        for text in (payment.replace("11日", "1日"), payment.replace("11日", "31日"),
                     payment.replace("被告", "原告"), payment.replace("35,000", "0")):
            other = claim("b4", text, "AFFIRM")
            self.assertFalse(list(payment_period_conflicts([first, other], fragments)))
        for variant in ({"speaker": "被告"}, {"modality": "REPORTED"}, {"original_only": True}):
            self.assertFalse(list(payment_period_conflicts([first, {**second, **variant}], fragments)))
        fragments["b3"]["text"] = "原告称" + payment + "。"
        self.assertFalse(list(payment_period_conflicts([first, second], fragments)))

    def test_confirmed_payment_draft_keeps_missing_and_conflicting_sources_in_review(self):
        text = "甲公司于2026年3月1日支付编号A-101的货款人民币1200元。"
        missing = text.replace("A-101", "A-102")
        conflicting = text.replace("1200", "1500")
        specs = [d6.spec(row.rstrip("。")) for row in (text, missing)]
        case = d6.D6AssociationTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.case("民事起诉状", ["事实与理由", text, missing], [("回单.docx", "bank", conflicting)], specs)
        _, index, scope, _, _, _, _ = case.info
        work = index.parent
        corpus = work / "materials"
        corpus.mkdir()
        put_json(work / "build.json", {"scope": scope, "corpus": str(corpus)})
        marker = Marker(specs)
        marker.gateway = True
        upstream = context_input({"materials": [{"id": "bank"}]},
                                 {"reviewContext": {"confirmed": True, "sourceKey": "key", "documentType": "民事起诉状"}},
                                 {"documents": [{"document_id": "bank"}]}, "key", "first_instance")
        args = (work, work / "draft.docx", marker, {"track": "litigation", "stage": "first_instance"})
        options = {"upstream": upstream, "top_k": None, "decomposition_context": {
            "confirmed_type": "民事起诉状", "model_transfer_allowed": True, "policy_mode": "online"}}
        with patch.object(marker, "mark", side_effect=AssertionError("重复筛选")), \
                patch.object(marker, "extract_claims", side_effect=AssertionError("重复抽取")), \
                patch.object(marker, "review_claims", side_effect=AssertionError("重复复核")), \
                patch("document_review.association.retrieve_candidates",
                      side_effect=lambda blocks, *args, **kwargs: {b["text"]: case.retrieve([b["text"]])[b["text"]]
                                                                  for b in blocks}):
            with self.assertRaises(PreparationCacheMiss):
                associate(*args, **options, cache_only=True)
            associate(*args, **options)
        plan = get_json(work / "associated" / PLAN_FILE)
        self.assertEqual(plan["review"]["state"], "VERIFIED")
        self.assertEqual([row["statement"] for row in plan["checks"]], [text[:-1], missing[:-1]])
        self.assertTrue(all(row["review_basis"] == "INDEPENDENT_MECHANICAL" for row in plan["checks"]))
        self.assertFalse(plan["extraction"]["model_batches"])
        self.assertFalse(plan["review"]["independent_pass"]["calls"])
        self.assertIn(conflicting, [row["text"] for row in plan["association"]["candidate_catalog"]])
        self.assertEqual(len(plan["dispatch_mapping"]), 2)

    def test_confirmation_only_reuses_validated_d5_and_screening(self):
        text = "甲公司于2026年3月1日支付编号A-101的货款人民币1200元。"
        specs = [d6.spec(text.rstrip("。"))]
        case = d6.D6AssociationTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.case("民事起诉状", ["事实与理由", text], [("回单.docx", "bank", text)], specs,
                  material_scopes={"bank": {"kind": "银行回单"}})
        _, index, scope, _, _, authority, _ = case.info
        work = index.parent
        corpus = work / "materials"
        corpus.mkdir()
        put_json(work / "build.json", {"scope": scope, "corpus": str(corpus)})
        put_json(work / "authority.json", authority)
        procedure = {"track": "litigation", "stage": "first_instance"}
        context = {"confirmed_type": "民事起诉状", "model_transfer_allowed": True, "persist_reviewed": True}
        args = (work, work / "draft.docx", Marker(specs), procedure)
        options = {"approved": work / "authority.json", "top_k": None, "decomposition_context": context}
        associate(*args, **options)
        old = work / "associated"
        previous = {"connections": get_json(old / "connections.json"), "selection": get_json(old / "ordinary-selection.json")}
        reviewed = get_json(old / "decomposition-reviewed.json")
        old.rename(work / "previous")
        with patch("document_review.association.retrieve_candidates") as retrieve, \
                patch.object(args[2], "mark", side_effect=AssertionError("重复筛选")):
            for prior, d5 in ((None, reviewed), (previous, {**reviewed, "plan_digest": "invalid"})):
                with self.assertRaises(PreparationCacheMiss):
                    associate(*args, **options, previous_association=prior, previous_reviewed=d5, cache_only=True)
                self.assertFalse(old.exists())
            associate(*args, **options, previous_association=previous, previous_reviewed=reviewed, cache_only=True)
            retrieve.assert_not_called()
        plan = get_json(old / PLAN_FILE)
        self.assertEqual(plan["review"]["reused_from_plan_digest"], reviewed["plan_digest"])
        self.assertEqual(plan["association"]["state"], "COMPLETE")

    def test_desktop_single_payment_uses_only_the_approved_unique_current_record(self):
        text = "甲公司于2025年7月5日支付编号TX-019的货款人民币7893元。"
        for key, competing in (("unique", False), ("competing", True)):
            with self.subTest(key=key):
                case = d6.D6AssociationTests()
                case.setUp()
                self.addCleanup(case.doCleanups)
                rows = [("回单.pdf", "bank", text)]
                if competing:
                    rows.append(("转账.pdf", "second", text.replace("7893", "8888")))
                specs = [d6.spec(text.rstrip("。"))]
                case.case("民事起诉状", ["事实与理由", text], rows, specs,
                          material_scopes={doc: {"kind": "银行回单"} for _, doc, _ in rows})
                _, index, scope, _, _, authority, _ = case.info
                work = index.parent
                corpus = work / "materials"
                corpus.mkdir()
                put_json(work / "build.json", {"scope": scope, "corpus": str(corpus)})
                put_json(work / "authority.json", authority)
                associate(work, work / "draft.docx", Marker(specs), {"track": "litigation", "stage": "first_instance"},
                          approved=work / "authority.json", models={},
                          decomposition_context={"confirmed_type": "民事起诉状", "model_transfer_allowed": True})
                folder = work / "associated"
                draft = get_json(folder / "review-plan.json")
                check, = [row for row in draft["candidates"] if "claim" in row]
                source = next(row for row in get_json(folder / "case.catalog.json")["initial_evidence"]
                              if row["document_id"] == "bank")
                profile = {"direction_review": {"approved": True, "snapshot": authority["snapshot"],
                           "issues": {"payment": {"title": "付款"}}, "checks": {check["candidate_id"]: {
                               "issue_id": "payment", "statement": check["statement"], "anchors": check["anchors"],
                               "requirements": [{"requirement_id": "bank", "purpose": "核对付款", "kinds": ["银行回单"],
                                                 "evidence_id": source["evidence_id"]}]}}}}
                result, model = self.run_case(work, profile, "candidate.json", bind_desktop_policy=True,
                                              expected_search_starts=int(competing))
                self.assertEqual(model.calls, ["assess_requirements"] if competing else [])
                self.assertEqual(result["claim_review"]["checks"][0]["status"], "SUPPORTED")
                self.assertEqual(result["coverage"]["status"], "COMPLETE")
                from document_review.case_sources import current_sources

                checkpoint = work / "checkpoint.json"
                saved, _ = self.run_case(work, profile, "saved.json", bind_desktop_policy=True,
                                         checkpoint_path=checkpoint, checkpoint_identity={"runId": "test"})
                partial = get_json(checkpoint)["receipt"]
                self.assertFalse(partial["summary"]["complete"])
                self.assertEqual(partial["case_review"]["status"], "PARTIAL")
                self.assertEqual(saved["claim_review"], result["claim_review"])
                self.assertEqual(saved["case_review"], result["case_review"])
                if not competing:
                    self.assertEqual(partial["case_review"]["limitations"], [{"reason": "CASE_AUDIT_PENDING"}])
                else:
                    self.assertEqual(partial["claim_review"], result["claim_review"])

                with patch("document_review.case_sources.current_sources", wraps=current_sources) as audit, \
                        patch("document_review.case_pipeline.current_sources", side_effect=AssertionError("重复读取原文")):
                    full, original = self.run_case(work, profile, "full.json", bind_desktop_policy=True, force_full=True)
                # D6 验证候选集合一次，F9 验证本次实际引用一次。
                self.assertEqual(audit.call_count, 2)
                self.assertEqual(original.calls, ["assess_requirements"])
                self.assertEqual(result["claim_review"], full["claim_review"])

    def test_ordinary_payment_proof_preserves_unclassified_original_and_counterevidence(self):
        text = "甲公司于2025年7月5日支付编号TX-019的货款人民币7893元。"
        for amount, verdict, relation in (("7893", "SUPPORTED", "SUPPORT"), ("9003", "CONTRADICTED", "OPPOSE")):
            with self.subTest(amount=amount):
                case = d6.D6AssociationTests()
                case.setUp()
                self.addCleanup(case.doCleanups)
                specs = [d6.spec(text.rstrip("。"))]
                source = text.replace("7893", amount)
                case.case("民事起诉状", ["事实与理由", text], [("原件.docx", "bank", source)], specs)
                _, index, scope, _, _, authority, _ = case.info
                work = index.parent
                corpus = work / "materials"
                corpus.mkdir()
                put_json(work / "build.json", {"scope": scope, "corpus": str(corpus)})
                put_json(work / "authority.json", authority)
                associate(work, work / "draft.docx", Marker(specs), {"track": "litigation", "stage": "first_instance"},
                          approved=work / "authority.json", models={},
                          decomposition_context={"confirmed_type": "民事起诉状", "model_transfer_allowed": True})
                path = work / "dependencies.json"
                result, model = self.run_case(work, {}, "local.json", bind_desktop_policy=True, expected_search_starts=0,
                                              dependency_output=path)
                self.assertEqual(model.calls, [])
                claim, = result["items"][0]["result"]["evidence"]["claims"]
                self.assertEqual(claim["verdict"], verdict)
                reference, = claim["references"]
                self.assertEqual((reference["relation"], reference["quote"]), (relation, source))
                self.assertEqual(result["claim_review"]["checks"][0]["status"], verdict)
                full, full_model = self.run_case(work, {}, "full.json", bind_desktop_policy=True, force_full=True,
                                                 expected_search_starts=0)
                self.assertEqual(full_model.calls, [])
                self.assertEqual(full["claim_review"], result["claim_review"])
                self.assertEqual(full["items"][0]["result"]["evidence"], result["items"][0]["result"]["evidence"])
                from document_review.incremental import closed_payment

                item, = result["items"]
                dependency = get_json(path)["fragments"][item["fragment_id"]]
                self.assertEqual(dependency["eligible"], verdict == "SUPPORTED")
                if dependency["eligible"]:
                    self.assertTrue(closed_payment(item, dependency, result))
                    for change in ({"assessment_complete": False}, {"verdict": "CONTRADICTED"},
                                   {"references": [reference, reference]}, {"quote": text[:-1]}):
                        altered = deepcopy(item)
                        altered["result"]["evidence"]["claims"][0].update(change)
                        self.assertFalse(closed_payment(altered, dependency, result))

    def test_original_scope_can_be_approved_without_releasing_unresolved_claim(self):
        from document_review.claim_handoff import original_scope_blocks
        from document_review.association import _ordinary_selection

        quote = "原文📄待核"
        anchor = {"origin": "WORKING_DOCUMENT", "block_id": "b1", "start": 0, "end": len(quote.encode("utf-16-le"))//2, "quote": quote}
        plan = {"blocks": [{"block_id": "b1", "snapshot_anchor": {"start": 0}, "text": quote,
                           "quality": "READABLE", "kind": "paragraph", "in_scope": True}]}
        self.assertEqual(original_scope_blocks(plan, [anchor]), ["b1"])
        self.assertFalse(original_scope_blocks(plan, [{**anchor, "quote": "不一致"}]))
        self.assertFalse(original_scope_blocks(plan, [{**anchor, "origin": "ATTACHMENT"}]))
        plan["blocks"][0]["in_scope"] = False
        self.assertFalse(original_scope_blocks(plan, [anchor]))
        plan["blocks"][0]["in_scope"] = True
        from types import SimpleNamespace
        report = {"sha256": "hash", "blocks": [{"id": "b1", "text": quote, "kind": "paragraph", "limitations": [],
                                                "segments": [{"start": 0, "end": len(quote), "body_index": 1}]}]}
        marker = SimpleNamespace(mark=lambda value: {**value, "blocks": [], "paragraph_selection": {"model": "synthetic", "marked": 0}})
        _, marked, blocks, _ = _ordinary_selection(report, report, marker, None, {}, original_scope_blocks(plan, [anchor]))
        self.assertEqual(marked["ids"], [])
        self.assertEqual([block["id"] for block in blocks], ["b1"])

    def test_adaptive_catalog_handoff_reserves_every_fragments_base_evidence_before_expansion(self):
        rows = [{"evidence_id": f"e{n}", "document_id": "doc", "document_version": "v1",
                 "path": "source.pdf", "text": f"原件第{n}项", "locator": {"location": {"position": f"第{n}页", "pages": [n]}}}
                for n in range(1, 16)]
        blocks = [{"id": "first", "initial_evidence_ids": [r["evidence_id"] for r in rows[:10]], "citations": {"evidence": rows[:10]}},
                  {"id": "later", "initial_evidence_ids": [r["evidence_id"] for r in rows[10:]], "citations": {"evidence": rows[10:]}}]
        plan = {"input_identity": {}, "association": {"candidate_catalog": [], "fragment_allocations": [], "initial_evidence_ids": []}}
        with patch("document_review.association.MAX_CATALOG", 10), \
                patch("document_review.claim_handoff.validate_association_binding"), \
                patch("document_review.claim_handoff.ordinary_guard", return_value=(set(), {"doc": set()})):
            initial = merge_claim_evidence(plan, blocks, {}, rows, None, {}, {}, {}, None, ordinary_base_limit=5)
        self.assertEqual([len(block["initial_evidence_ids"]) for block in blocks], [5, 5])
        self.assertEqual([block["initial_evidence_omitted"] for block in blocks], [5, 0])
        self.assertEqual({row["evidence_id"] for row in initial}, {row["evidence_id"] for row in rows[:5]+rows[10:]})

    def make_case(self, stage="first_instance"):
        case = d6.D6AssociationTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        one = "甲于5月1日实际转账100元，流水号为TX-01"
        two = "甲于5月2日实际转账200元，流水号为TX-02"
        title = {"first_instance": "民事起诉状", "second_instance": "民事上诉状", "final_award": "仲裁申请书"}[stage]
        specs = [d6.spec(one), d6.spec(two)]
        case.case(title, [one+"。"+two+"。"], [("回单甲.pdf", "a", one+"。"), ("回单乙.pdf", "b", two+"。")], specs,
                  stage=stage, material_scopes={"a": {"kind":"银行回单"}, "b": {"kind":"银行回单"}})
        _, index, scope, docs, _, authority, _ = case.info
        work = index.parent
        corpus = work / "materials"
        corpus.mkdir()
        put_json(work / "build.json", {"scope": scope, "corpus": str(corpus)})
        authority_path = work / "authority.json"
        put_json(authority_path, authority)
        upstream = context_input({"type":"民间借贷纠纷","side":"原告","materials":[
            {"id":"a","name":"回单甲.pdf","regions":[{"text":one}]}, {"id":"b","name":"回单乙.pdf","regions":[{"text":two}]}]},
            {"documentType":title}, {"documents":[{"document_id":"a"},{"document_id":"b"}]}, "source-key", stage)
        procedure = {"track":"arbitration" if stage=="final_award" else "litigation","stage":stage}
        associate(work, work / "draft.docx", Marker(specs), procedure, approved=authority_path, models={}, upstream=upstream,
                  decomposition_context={"confirmed_type":title,"model_transfer_allowed":True})
        associated = work / "associated"
        plan = get_json(associated / PLAN_FILE)
        draft = get_json(associated / "review-plan.json")
        candidates = get_json(associated / "upstream-candidates.json")
        catalog = get_json(associated / "case.catalog.json")
        checks = {row["statement"]:row for row in candidates["checks"] if row.get("claim") and row["statement"] in (one,two)}
        self.assertEqual(set(checks), {one,two})
        first, second = checks[one], checks[two]
        self.assertEqual(first["fragment_id"],second["fragment_id"])
        self.assertEqual(first["claim"]["binding"],claim_binding(plan,next(row for row in plan["checks"] if row["check_id"]==first["candidate_id"])))
        evidence = next(row["id"] for row in first["sources"] if row["materialId"]=="a")
        choice = {"approved":True,"anchors":first["anchors"],"claimBinding":first["claim"]["binding"],"issue":"交易核验",
                  "kinds":["银行回单"],"evidenceId":evidence}
        upstream = {**upstream,"confirmed":{"confirmed":True,"checks":{first["candidate_id"]:choice}}}
        profile = profile_for(upstream, authority["snapshot"], candidates, draft, catalog, online=False)
        self.assertEqual(set(profile["direction_review"]["checks"]),{first["candidate_id"]})
        return work, plan, draft, candidates, catalog, authority, first, second, upstream, profile

    def run_case(self, work, profile, name, *, stream=False, fixed_model=None, expected_search_starts=None, **options):
        if (work / "profile.json").is_file():
            self.assertEqual(get_json(work / "profile.json"), profile)
        else:
            put_json(work / "profile.json", profile)
        config = work / "policy.toml"
        template = (HARNESS / "config.example.toml").read_text(encoding="utf-8")
        config.write_text(template.replace('catalog = "case.catalog.json"', 'catalog = "associated/case.catalog.json"')
                          .replace('snapshot = "examples/case.snapshot.example.json"','snapshot = "associated/case.snapshot.json"')
                          .replace('# review_profile = "review-profile.json"','review_profile = "profile.json"')
                          .replace('allow_model_transfer = false','allow_model_transfer = true')
                          .replace('base_url = ""','base_url = "https://example.invalid"'), encoding="utf-8")
        model = fixed_model or Model()
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY":"fixed-test-token"}), patch("document_review.run_local.Qwen",return_value=model), \
                patch("document_review.run_local.search_server", side_effect=unused_search) as search:
            _, output, _ = verify(work,config,10,work/name,progress=(lambda _:None) if stream else None,**options)
        if expected_search_starts is not None:
            self.assertEqual(search.call_count, expected_search_starts)
        return get_json(output), model

    def test_first_instance_defense_requires_matching_complaint_after_supplement(self):
        statement = "请求驳回原告甲的货款诉讼请求"
        specs = [d6.spec(statement, "E-CLAIM", "AFFIRM", "REQUEST", ["DOCUMENT"])]
        for party, expected in ((None, "NEEDS_REVIEW"), ("丙", "NEEDS_REVIEW"), ("甲", "SUPPORTED")):
            with self.subTest(party=party):
                case = d6.D6AssociationTests()
                case.setUp()
                self.addCleanup(case.doCleanups)
                filings = [("list", "证据清单", "证据1：买卖合同\n证明目的：货款结算")]
                if party:
                    filings.append(("claim", "民事起诉状", f"原告：{party}\n被告：乙\n诉讼请求：判令被告乙支付货款100元。"))
                sources = [{"evidence_id": "procedure-" + key, "document_id": key, "document_version": "1",
                            "path": "procedure/" + key, "kind": kind, "text": kind + "\n" + body,
                            "locator": {"location": {"position": "专项文书片段1", "pages": []}}}
                           for key, kind, body in filings]
                case.case("民事答辩状", ["原告：甲", "被告：乙", "答辩请求", statement], [], specs, procedures=sources)
                _, index, scope, _, _, authority, _ = case.info
                work = index.parent
                corpus = work / "materials"
                corpus.mkdir()
                put_json(work / "build.json", {"scope": scope, "corpus": str(corpus)})
                put_json(work / "authority.json", authority)
                upstream = context_input({"type": "买卖合同纠纷", "side": "被告", "materials": []},
                                         {"documentType": "答辩状"}, {"documents": []}, "source-key", "first_instance")
                upstream.update(procedureSources=sources, confirmed={"materials": {}})
                associate(work, work / "draft.docx", Marker(specs), {"track": "litigation", "stage": "first_instance"},
                          upstream=upstream, approved=work / "authority.json", models={},
                          decomposition_context={"confirmed_type": "答辩状", "model_transfer_allowed": True})
                folder = work / "associated"
                draft = get_json(folder / "review-plan.json")
                catalog = get_json(folder / "case.catalog.json")
                self.assertFalse(catalog["initial_evidence"])
                candidate, = [row for row in draft["candidates"] if row["statement"] == statement and "claim" in row]
                choice = {"approved": True, "issue": "一审答辩", "matter": "货款", "anchors": candidate["anchors"],
                          "claimBinding": candidate["claim"]["binding"], "procedureSourceIds": [s["evidence_id"] for s in sources]}
                upstream["case"].update(plaintiff="甲", defendant="乙")
                upstream["confirmed"]["checks"] = {candidate["candidate_id"]: choice}
                profile = profile_for(upstream, authority["snapshot"], get_json(folder / "upstream-candidates.json"),
                                      draft, catalog, online=True)
                result, _ = self.run_case(work, profile, "out.json", bind_desktop_policy=True)
                claim, = [row for row in result["claim_review"]["checks"] if row["statement"] == statement]
                self.assertEqual(claim["status"], expected)
                source, = [row for row in claim["source_results"] if row["source_kind"] == "PROCEDURE_SOURCE"]
                self.assertEqual(source["status"], expected)
                self.assertEqual("procedure-claim" in source["reference_ids"], party == "甲")
                if party != "甲":
                    continue
                from desktop_backend.claim_operations import supplement_selection_scope
                from desktop_backend.review_history import ReviewHistory

                plan = get_json(folder / PLAN_FILE)
                document = {"id": "draft", "reviewContext": upstream["confirmed"]}
                task = {"id": "task", "documentId": "draft", "attachments": ["claim"], "anchors": claim["anchors"]}
                snapshot = {"materials": [{"id": "claim", "status": "ready", "regions": [{"text": sources[1]["text"]}]}]}
                prior = {"scope": scope, "document": {"sha256": plan["input_identity"]["document_version"]}}
                def select():
                    return supplement_selection_scope(plan, document, prior, snapshot, [task], ["task"],
                                                      [claim["fragment_id"]], {"documents": []})

                selection = select()
                self.assertEqual(selection["filing_supplements"], {"task": {"claim": ["procedure-claim"]}})
                record = {"document_id": "draft", "receipt": result, "reuse": {"claimSelection": selection}}
                self.assertEqual(ReviewHistory.checked_filing_materials(record, task), {"claim"})
                source["reference_ids"].remove("procedure-claim")
                self.assertFalse(ReviewHistory.checked_filing_materials(record, task))
                choice["procedureSourceIds"] = ["procedure-list"]
                with self.assertRaisesRegex(ValueError, "补充凭证"):
                    select()
                choice["procedureSourceIds"].append("procedure-claim")
                snapshot["materials"][0]["evidenceScope"] = "exclude"
                with self.assertRaisesRegex(ValueError, "补充凭证"):
                    select()

    def test_appeal_deadline_from_original_to_independent_review(self):
        from document_review.upstream import check_candidates

        number = "（2025）沪0101民初100号"
        lines = [f"原审案号：{number}", "上诉人：甲", "上诉期限：2025-06-03", "裁判类型：民事判决书", "送达日期：2025-05-16"]
        judgment = f"民事判决书\n案号：{number}\n裁判类型：民事判决书\n可上诉：是"
        receipt = f"送达回证\n案号：{number}\n受送达人：甲\n送达文书：民事判决书\n送达方式：直接送达\n签收状态：已签收\n送达日期：2025-05-16"
        materials = {"decision": {"kind": "民事判决书"}, "receipt": {"kind": "送达回证"}}
        case = d6.D6AssociationTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.case("民事上诉状", lines, [("裁判.docx", "decision", judgment), ("回证.docx", "receipt", receipt)],
                  stage="second_instance", material_scopes=materials)
        _, index, scope, _, _, authority, _ = case.info
        work = index.parent
        corpus = work / "materials"
        corpus.mkdir()
        put_json(work / "build.json", {"scope": scope, "corpus": str(corpus)})
        put_json(work / "authority.json", authority)
        associate(work, work / "draft.docx", Marker([]), {"track": "litigation", "stage": "second_instance"},
                  approved=work / "authority.json", models={}, decomposition_context={"confirmed_type": "上诉状"})
        folder = work / "associated"
        draft = get_json(folder / "review-plan.json")
        catalog = get_json(folder / "case.catalog.json")
        rows = check_candidates(draft, get_json(folder / "connections.json")["blocks"],
                                decomposition=get_json(folder / PLAN_FILE), initial=catalog["initial_evidence"])
        claims = {row["statement"]: row for row in rows if "claim" in row}
        ids = [claims[line]["candidate_id"] for line in lines]
        checks = {}
        for i, line in enumerate(lines):
            row = claims[line]
            material = "receipt" if i in (1, 4) else "decision"
            source = next(s for s in row["sources"] if s["materialId"] == material)
            checks[ids[i]] = {"approved": True, "issue": "上诉期限", "anchors": row["anchors"],
                              "claimBinding": row["claim"]["binding"], "evidenceId": source["id"],
                              "kinds": [materials[material]["kind"]]}
        checks[ids[0]]["facts"] = {"case_number": number}
        checks[ids[1]]["facts"] = {"subject": "甲"}
        rule = {"approved": True, "ordinaryDomestic": True, "sourceReviewed": True, "calendarReviewed": True,
                "ruleId": "fixture", "sourceUrl": "https://example.invalid/rule", "effectiveFrom": "2025-01-01",
                "effectiveUntil": "2025-12-31", "judgmentDays": 15, "rulingDays": 10, "calendarVersion": "fixture",
                "calendarFrom": "2025-05-31", "closedDates": ["2025-05-31", "2025-06-01", "2025-06-02"]}
        specialty = {"kind": "appeal_deadline", "requested": True, "approved": True, "checkId": ids[2],
                     "requiredCheckIds": [ids[i] for i in (0, 1, 3, 4)], "rule": rule,
                     "factRefs": {"case_number": {"checkId": ids[0], "field": "case_number"},
                                  "appellant": {"checkId": ids[1], "field": "subject"}}}
        upstream = {"case": {"document_type": "上诉状"}, "stage": "second_instance", "materials": [],
                    "confirmed": {"materials": materials, "checks": checks, "specialties": {"deadline": specialty},
                                  "caseDetails": {"originalNumber": number}}}
        candidates = {"checks": rows, "caseNumbers": [], "materials": []}
        for end, expected in [("2025-06-02", "INDETERMINATE"), ("2025-06-03", "SUPPORTED")]:
            rule["calendarUntil"] = end
            statuses = []
            profile = profile_for(upstream, authority["snapshot"], candidates,
                                  draft, catalog, online=True, specialty_status=statuses)
            self.assertEqual(statuses[0]["state"], "BOUND")
            (work / "profile.json").unlink(missing_ok=True)
            result, _ = self.run_case(work, profile, end + ".json", bind_desktop_policy=True)
            calculation, = result["case_review"]["calculations"]
            self.assertEqual(calculation["status"], expected)
            self.assertEqual(result["coverage"]["status"], "COMPLETE")
            by_id = {row["check_id"]: row for row in result["claim_review"]["checks"]}
            self.assertEqual(by_id[ids[2]]["status"], "SUPPORTED" if expected == "SUPPORTED" else "NEEDS_REVIEW")
            self.assertTrue(all(by_id[ids[i]]["status"] == "SUPPORTED" for i in (0, 1, 3, 4)))
            if expected == "SUPPORTED":
                self.assertEqual((calculation["calculated"], calculation["difference_days"]), ("2025-06-03", 0))
                self.assertEqual({ref["document_id"] for ref in calculation["references"]}, set(materials))
        rule["effectiveUntil"] = "2025-05-15"
        statuses = []
        profile_for(upstream, authority["snapshot"], candidates, draft, catalog,
                    online=True, specialty_status=statuses)
        self.assertEqual(statuses[0]["state"], "NEEDS_INPUT")

    def test_automatic_research_after_audit_without_any_manual_specialty(self):
        work, _, draft, candidates, catalog, authority, first, second, upstream, _ = self.make_case()
        upstream["confirmed"] = {
            "scope": "full", "modelTransfer": True, "checkCategories": ["legal", "facts"],
            "legal": {"statutes": True, "relatedCases": True, "automaticResearch": "public-topics-v1"},
            "claimApproval": {row["candidate_id"]: {"binding": row["claim"]["binding"], "decision": decision}
                              for row, decision in ((first, "approved"), (second, "deferred"))}}
        profile = profile_for(upstream, authority["snapshot"], candidates, draft, catalog, online=True)
        attempts = [{"provider": "test", "status": "LOCATED"}]
        sources = [{"name": "合成规则", "article": "第一条", "text": "举证示例中的交付"}]
        responses = [{"rows": [{"row": 0, "candidate": 0, "relation": "SUPPORT"}]},
                     {"topics": [{"terms": ["民间借贷", "交付"], "rows": [0]}]},
                     {"elements": [{"law": 0, "quote": "交付", "row": 0, "fact": "实际转账",
                                    "relation": "match", "reason": "核对交付记录"}]}]
        with patch.dict(os.environ, {"LAWVERIFY_DESKTOP_GATEWAY":"1", "LAWVERIFY_CLOUD_TOKEN":"synthetic-test"}), \
                patch("desktop_backend.gateway.gateway_origin", return_value="https://example.invalid"), \
                patch("document_review.automatic_research.model_json", side_effect=responses) as model, \
                patch("document_review.run_local.LegalMCP.search_statutes", return_value=(attempts, sources)), \
                patch("document_review.run_local.LegalMCP.search_cases", return_value=(attempts, [])) as cases:
            result, _ = self.run_case(work, profile, "research.json", bind_desktop_policy=True)
        self.assertEqual(len(model.call_args_list), 3)
        self.assertEqual(model.call_args_list[0].args[1]["rows"][0]["mode"], "evidence")
        verified = next(r for r in result["claim_review"]["checks"] if r["check_id"] == first["candidate_id"])
        self.assertEqual(verified["reason"], "CLAIM_SUPPLEMENT_REVIEW")
        self.assertTrue(verified["supplement"]["references"])
        self.assertFalse(any(t["action"] == "REVERIFY" and t["check_id"] == first["candidate_id"]
                             for t in result.get("recheck", {}).get("tasks", [])))
        self.assertEqual(cases.call_count, 2)
        self.assertNotIn("TX-02", str(model.call_args_list))
        topic, = result["case_review"]["automatic_research"]["topics"]
        self.assertEqual(topic["elements"][0]["check_id"], first["candidate_id"])
        self.assertNotIn("direction_review", profile)

    def test_closure_conflict_missing_allocation_and_budget_are_distinct(self):
        work, plan, _, _, _, authority, first, second, _, _ = self.make_case()
        receipt, _ = self.run_case(work, {}, "unmatched.json")
        cid = first["candidate_id"]
        binding = {cid: first["claim"]["binding"]}

        def audit(current, decision):
            def complete(tasks):
                self.assertEqual(list(tasks), [cid])
                self.assertEqual(tasks[cid]["mode"], "evidence")
                return {cid: decision}
            review = build_claim_review(current, receipt, None, work/"index.sqlite", authority, completion=(binding, complete))
            return next(row for row in review["checks"] if row["check_id"] == cid)

        opposed = audit(plan, {"relation": "OPPOSE", "candidate": 0})
        self.assertEqual(opposed["status"], "CONTRADICTED")
        self.assertEqual(opposed["supplement"]["references"][0]["relation"], "OPPOSE")
        insufficient = audit(plan, {"relation": "NONE", "candidate": None})
        self.assertEqual(insufficient["reason"], "CLAIM_SUPPLEMENT_GAP")
        self.assertFalse(insufficient["supplement"]["references"])
        stopped = audit(plan, {"blocked": "CASE_BUDGET_EXCEEDED"})
        self.assertEqual(stopped["reason"], "CASE_BUDGET_EXCEEDED")
        self.assertEqual(stopped["dispatch_state"], "NOT_EXECUTED")
        self.assertNotIn("supplement", stopped)
        changed = deepcopy(plan)
        mapping = next(m for m in changed["dispatch_mapping"] if m["check_id"] == cid)
        mapping["initial_evidence_ids"] = []
        evidence = next(s for s in changed["association"]["source_results"]
                        if s["check_id"] == cid and s["source_kind"] == "CASE_EVIDENCE")
        for state, reason in (("QUERY_FAILED", "CLAIM_CANDIDATE_PENDING"),
                              ("CANDIDATES", "CLAIM_CANDIDATE_PENDING"), ("NO_RESULTS", "CLAIM_NO_CANDIDATE")):
            evidence["state"] = state
            self.assertEqual(audit(changed, {})["reason"], reason)

    def test_dc23_three_procedures_real_http_approved_and_unapproved_same_fragment(self):
        for stage in ("first_instance","second_instance","final_award"):
            with self.subTest(stage=stage):
                work, plan, _, _, _, _, first, second, _, profile = self.make_case(stage)
                plain, model = self.run_case(work,profile,"plain.json")
                streamed, _ = self.run_case(work,profile,"stream.json",stream=True)
                self.assertIn("assess_requirements",model.calls)
                self.assertEqual(plain["claim_review"],streamed["claim_review"])
                rows = {r["check_id"]:r for r in plain["claim_review"]["checks"]}
                self.assertEqual(rows[first["candidate_id"]]["dispatch_state"],"APPROVED_EXECUTED")
                self.assertEqual(rows[first["candidate_id"]]["status"],"SUPPORTED")
                self.assertEqual(rows[second["candidate_id"]]["approval_state"],"NOT_APPROVED")
                self.assertEqual(rows[second["candidate_id"]]["dispatch_state"],"NOT_EXECUTED")
                executed = [check["check_id"] for item in plain["items"] for check in item["result"].get("review",{}).get("checks",[])]
                self.assertEqual(executed,[first["candidate_id"]])
                self.assertEqual(plain["claim_review"]["status"],"PARTIAL")

    def test_dc21_wrong_binding_does_not_compile_and_current_evidence_is_rechecked(self):
        work, plan, draft, candidates, catalog, authority, first, _, upstream, _ = self.make_case()
        stale = deepcopy(upstream)
        stale["confirmed"]["checks"][first["candidate_id"]]["claimBinding"] = "0"*64
        result = profile_for(stale,authority["snapshot"],candidates,draft,catalog,online=False)
        self.assertNotIn("direction_review",result)
        receipt, _ = self.run_case(work,result,"unapproved.json")
        self.assertFalse(any(item["result"].get("review",{}).get("checks") for item in receipt["items"]))

    def test_harness_discovery_reenters_d4_and_requires_independent_d5(self):
        from document_review.decomposition import build_decomposition, utf16_size
        from document_review.decomposition_claims import extract_decomposition
        from document_review.decomposition_review import review_decomposition
        from document_review.docx import read_document

        fixture=d6.D6AssociationTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        one,two="双方签订借款合同约定本金50万元","原告随后实际转账交付50万元"
        prior=fixture.case("民事起诉状",[one+"，"+two+"。"],[],[d6.spec(one)])
        _,index,scope,documents,_,authority,_=fixture.info
        source=next(row for row in prior["blocks"] if two in row["text"])
        start=source["snapshot_anchor"]["start"]+utf16_size(source["text"][:source["text"].index(two)])
        discovery={"origin":"WORKING_DOCUMENT","block_id":source["block_id"],"start":start,"end":start+utf16_size(two),"quote":two}
        forged={**discovery,"quote":"未经原文确认"}
        structure=build_decomposition(read_document(index.parent/"draft.docx",include_structure=True),scope,authority["snapshot"],
            {"track":"litigation","stage":"first_instance"},documents,context={"confirmed_type":"民事起诉状","model_transfer_allowed":True,
                                                                                 "harness_discoveries":[discovery,forged]})
        marker=d6.d5.FixedReview([d6.spec(one),d6.spec(two)],first=[d6.spec(one)])
        first=extract_decomposition(structure,marker)
        self.assertTrue(any(row["statement"]==two and "HARNESS_DISCOVERY" in row["methods"] for row in first["checks"]))
        self.assertFalse(any(row["statement"]==forged["quote"] for row in first["checks"]))
        final=review_decomposition(structure,first,marker)
        self.assertTrue(any(row["statement"]==two and row["state"]=="VERIFIED" for row in final["checks"]))
        failed=review_decomposition(structure,first,d6.d5.FixedReview([],failed_review=True,repair="TIMEOUT"))
        self.assertFalse(any(row["statement"]==two and row["state"]=="VERIFIED" for row in failed["checks"]))

    def test_dc19_dc20_ordinary_result_requires_exact_anchor_and_current_citation(self):
        work,plan,_,_,_,authority,first,second,_,profile=self.make_case()
        statement=second["statement"]
        class MixedModel(Model):
            def call(self, stage, payload, timeout):
                if stage!="batch_initial":
                    return super().call(stage,payload,timeout)
                self.calls.append(stage)
                rows=[]
                for item in payload["items"]:
                    text=item["fragment"]
                    claims=[]; excluded=[]
                    if statement in text:
                        start=text.index(statement)
                        source=next(span for evidence in item["evidence"] for span in evidence["spans"] if "TX-02" in span["text"])
                        claims=[{"start":start,"end":start+len(statement),"quote":statement,"statement":statement,
                                 "assessment":{"coverage":"FULL","missing":[],"reason":"固定同笔付款",
                                               "reviewed_evidence_ids":[e["evidence_id"] for e in item["evidence"]],
                                               "references":[{"span_id":source["span_id"],"relation":"SUPPORT","reason":"流水一致"}]}}]
                        if start:
                            excluded=[{"start":0,"end":start,"quote":text[:start],"reason":"已批准检查范围"}]
                    else:
                        excluded=[{"start":0,"end":len(text),"quote":text,"reason":"结构标题"}]
                    rows.append({"fragment_id":item["fragment_id"],"claims":claims,"excluded_spans":excluded,"overflow":False})
                return {"items":rows}
        receipt,_=self.run_case(work,profile,"mixed.json",fixed_model=MixedModel())
        rows={row["check_id"]:row for row in receipt["claim_review"]["checks"]}
        self.assertEqual(rows[second["candidate_id"]]["dispatch_state"],"ORDINARY_EXECUTED")
        self.assertEqual(rows[second["candidate_id"]]["status"],"SUPPORTED")
        self.assertEqual(rows[second["candidate_id"]]["approval_state"],"NOT_APPROVED")
        # 同一锚点的改写只能在绑定相同、独立引用校验通过后参与自动复核。
        changed = deepcopy(receipt)
        cid = second["candidate_id"]
        source = next(item["result"]["evidence"]["claims"][0] for item in changed["items"]
                      if item["fragment_id"] == second["fragment_id"])
        source["statement"] = statement + "。经流水核对"
        from unittest.mock import Mock
        compare = Mock(return_value={cid: {"candidate": 0, "relation": "PARTIAL"}})
        def completed(binding):
            review = build_claim_review(plan, changed, None, work/"index.sqlite", authority,
                                        completion=({cid: binding}, compare))
            return next(row for row in review["checks"] if row["check_id"] == cid)
        self.assertEqual(completed("old")["reason"], "CLAIM_RESULT_MISSING")
        compare.assert_not_called()
        partial = completed(rows[cid]["binding"])
        self.assertEqual(partial["status"], "NEEDS_REVIEW")
        self.assertEqual(partial["reason"], "CLAIM_PARTIAL_MATCH")
        self.assertTrue(partial["result_refs"])
        source["references"][0]["quote"] = "伪造证据"
        self.assertEqual(completed(rows[cid]["binding"])["dispatch_state"], "NOT_EXECUTED")
        compare.assert_called_once()
        forged=deepcopy(receipt)
        result=next(item["result"] for item in forged["items"] if item["fragment_id"]==second["fragment_id"])
        ordinary=next(row for row in result["evidence"]["claims"] if row["quote"]==statement)
        ordinary["references"][0]["quote"]="伪造证据"
        from harness.evidence_harness.runtime.skill_runtime import invoke_skill

        ledger = invoke_skill("F9", "ledger", plan, forged, None, work/"index.sqlite", authority)
        self.assertFalse(ledger["complete"])
        target = next(task for task in ledger["recheck"] if task["check_id"] == second["candidate_id"])
        self.assertEqual(target["action"], "REVERIFY")
        self.assertEqual(target["fragment_id"], second["fragment_id"])
        self.assertEqual(target["reason"], "REFERENCE_REVALIDATION_FAILED")
        audited = ledger["review"]
        self.assertEqual(audited, build_claim_review(plan,forged,None,work/"index.sqlite",authority))
        wrong_scope = {**forged, "scope": {**forged["scope"], "index_generation": "stale"}}
        with self.assertRaises(ValueError):
            invoke_skill("F9", "ledger", plan, wrong_scope, None, work/"index.sqlite", authority)
        actual=next(row for row in audited["checks"] if row["check_id"]==second["candidate_id"])
        self.assertEqual(actual["status"],"NEEDS_REVIEW")
        self.assertTrue(any(row["reason"]=="REFERENCE_REVALIDATION_FAILED" for row in actual["source_results"]))

    def make_scale_case(self, changed=()):
        case=d6.D6AssociationTests(); case.setUp(); self.addCleanup(case.doCleanups)
        facts=[f"2025年5月10日甲向乙转账{100+i+(1000 if i in changed else 0)}元，流水号为TX-{1000+i}" for i in range(50)]
        scopes={f"doc{i}":{"kind":"银行回单","matter":f"S{i}"} for i in range(50)}
        case.case("民事起诉状",[q+"。" for q in facts],[(f"回单-{i}.pdf",f"doc{i}",q+"。") for i,q in enumerate(facts)],
                  [d6.spec(q) for q in facts],material_scopes=scopes)
        _,index,scope,_,_,authority,_=case.info
        work=index.parent; corpus=work/"materials";corpus.mkdir()
        put_json(work/"build.json",{"scope":scope,"corpus":str(corpus)})
        put_json(work/"authority.json",authority)
        associate(work,work/"draft.docx",Marker([d6.spec(q) for q in facts]),{"track":"litigation","stage":"first_instance"},
                  approved=work/"authority.json",models={},decomposition_context={"confirmed_type":"民事起诉状","model_transfer_allowed":True})
        draft=get_json(work/"associated/review-plan.json")
        catalog=get_json(work/"associated/case.catalog.json")
        candidates={row["statement"]:row for row in draft["candidates"] if row.get("claim")}
        evidence={row["document_id"]:row["evidence_id"] for row in catalog["initial_evidence"]}
        direction={"approved":True,"snapshot":authority["snapshot"],"checks":{},"issues":{}}
        for i,fact in enumerate(facts):
            candidate=candidates[fact]; cid=candidate["candidate_id"]
            issue=f"S{i}"
            direction["issues"][issue]={"title":issue}
            direction["checks"][cid]={"issue_id":issue,"statement":fact,"anchors":candidate["anchors"],"requirements":[
                {"requirement_id":cid+".source","purpose":"核对交易","kinds":["银行回单"],"matter":issue,"evidence_id":evidence[f"doc{i}"]}]}
        return work,{"direction_review":direction}

    def test_d7_incremental_50_independent_approved_checks_three_changed(self):
        from evidence_harness.verification.case_review import fingerprint
        from test_incremental import without_run_ids

        old,old_profile=self.make_scale_case()
        history_receipt,old_model=self.run_case(old,old_profile,"old.json",dependency_output=old/"dependencies.json")
        previous={"run_id":"prior","receipt":history_receipt,"receipt_sha256":fingerprint(history_receipt),
                  "procedure":history_receipt["procedure"],"dependencies":get_json(old/"dependencies.json")}
        self.assertEqual(sum(r["eligible"] for r in previous["dependencies"]["fragments"].values()),50)
        current,profile=self.make_scale_case((0,17,48))
        incremental,model=self.run_case(current,profile,"incremental.json",previous=previous,dependency_output=current/"deps.json")
        full,full_model=self.run_case(current,profile,"full.json",force_full=True,dependency_output=current/"full-deps.json")
        self.assertEqual(len(incremental["reuse"]["reused_fragment_ids"]),47)
        self.assertLessEqual(len(model.calls),len(full_model.calls)*0.4)
        self.assertEqual(len(old_model.calls),len(full_model.calls))
        self.assertEqual(without_run_ids(incremental),without_run_ids(full))
