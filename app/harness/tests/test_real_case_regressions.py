import unittest
from importlib import import_module
from types import SimpleNamespace
from time import monotonic

from evidence_harness.core.contracts import Document, Evidence, HarnessError
from test_harness import assessment, span, cite

facts = import_module("evidence_harness.skills.harness-verify-evidence.scripts.facts")
amounts = import_module("evidence_harness.skills.harness-recalculate-amount.scripts.loss_share")
batch = import_module("evidence_harness.skills.harness-verify-evidence.scripts.batch_evidence")
rules = import_module("evidence_harness.skills.harness-verify-evidence.scripts.evidence_rules")
search = import_module("evidence_harness.skills.harness-verify-evidence.scripts.supplement_search")
law = import_module("evidence_harness.legal.legal_mcp")


class RealCaseRegressionTests(unittest.TestCase):
    def test_gateway_waits_for_slow_reply_without_extending_batch_deadline(self):
        from unittest.mock import patch
        from evidence_harness.runtime.model_execution import RunContext

        for gateway, key, configured, expected in (
            ("1", "LAWVERIFY_CLOUD_TOKEN", 75, 75), ("1", "LAWVERIFY_CLOUD_TOKEN", 10, 10),
            ("0", "LAWVERIFY_CLOUD_TOKEN", 75, 30), ("1", "OTHER_KEY", 75, 30),
        ):
            with self.subTest(gateway=gateway, key=key, configured=configured), patch.dict(
                "os.environ", LAWVERIFY_DESKTOP_GATEWAY=gateway
            ):
                now = [0]
                calls = []

                def respond(stage, payload, timeout):
                    calls.append(timeout)
                    now[0] += min(timeout - 1, 42)
                    return {"ok": True}

                endpoint = SimpleNamespace(timeout=configured, key_env=key)
                settings = SimpleNamespace(timeout=90, allow_model_transfer=True, model=endpoint)
                run = RunContext(SimpleNamespace(settings=settings, model=SimpleNamespace(call=respond),
                                                 retrieval=None, clock=lambda: now[0]), None)
                self.assertEqual(run.model_call("batch_initial", {}), {"ok": True})
                now[0] = 83
                run.model_call("batch_reassess", {})
                self.assertEqual(calls, [expected, 7])

    def test_local_search_handles_adjacent_quotes_and_clipped_phrases(self):
        from evidence_harness.adapters.retrieval import LocalSearch

        sent = []

        def transport(endpoint, payload, timeout, local):
            sent.append(payload["query"])
            return {"results": []}

        searcher = LocalSearch(SimpleNamespace(retrieval=None, catalog=None), transport)
        for query in ('“合同”“收据”', '单边“引号', '有效“短语”'):
            searcher.search(query, 1)
        self.assertEqual([s.split() for s in sent], [["合同", "收据"], ["单边", "引号"], ["有效“短语”"]])

    def test_sequence_and_conjunction_exclude_only_non_facts(self):
        text = "第一，原告签约，并交付货物，期间盈利三百元。"
        verifier = SimpleNamespace(settings=SimpleNamespace(timeout=90), model=None, retrieval=None, clock=monotonic)
        run = facts._Run(verifier, None, {"track": "litigation", "stage": "first_instance"})
        run.initialize_claims(text, {"claims": [{"quote": s, "statement": s} for s in ("原告签约", "交付货物")],
                                     "excluded_spans": [], "overflow": False})
        run.recover_unprocessed()
        self.assertEqual([s["quote"] for s in run.excluded], ["第一，", "，并"])
        self.assertEqual(run.claims[-1]["quote"], "，期间盈利三百元。")
        self.assertFalse(run.claims[-1]["assessment_complete"])
        self.assertFalse(run.unprocessed)
        for s in run.claims:
            self.assertEqual(text[s["start"]:s["end"]], s["quote"])

    def test_actual_payment_with_only_date_unconfirmed_retains_partial_support(self):
        claim = {"statement": "王某于2019年4月5日实际支付全部房款及配套费"}
        positive = "2019年4月2日，王某与甲公司签订购房合同，合同签订后，王某支付了全部房款及配套费，甲公司出具收据。"
        for text, verdict in (
            (positive, "PARTIAL"),
            ("2019年4月2日，甲公司要求王某支付全部房款及配套费。", "INDETERMINATE"),
            ("2019年4月2日，李某支付了全部房款及配套费。", "INDETERMINATE"),
            ("王某尚未支付全部房款及配套费。", "INDETERMINATE"),
        ):
            with self.subTest(text=text):
                item = Evidence("paid", Document("a", "v1", "record.pdf"), {}, text)
                row = assessment("c1", ["paid"], "PARTIAL", [cite(item)])
                result = facts.read_assessment(row, {"paid": item}, [], claim=claim)
                self.assertEqual(result["verdict"], verdict)
                duplicate = {"statement": claim["statement"] + "\n" + claim["statement"]}
                self.assertEqual(facts.read_assessment(row, {"paid": item}, [], claim=duplicate)["verdict"], verdict)

    def test_past_unsuccessful_refund_request_is_not_ongoing_nonpayment(self):
        claim = {"statement": "甲公司实际向王某退还全部服务费10万元"}
        for text, verdict in (
            ("王某当日要求办理退费，但未果。", "INDETERMINATE"),
            ("王某曾提出退款申请未果。", "INDETERMINATE"),
            ("截至2025年5月1日甲公司仍未向王某退还服务费。", "CONTRADICTED"),
            ("王某要求办理退费，但甲公司至今仍未退款。", "CONTRADICTED"),
        ):
            with self.subTest(text=text):
                item = Evidence("ref", Document("a", "v1", "record.pdf"), {}, text)
                row = assessment("c1", ["ref"], "NONE", [cite(item, relation="OPPOSE")])
                self.assertEqual(facts.read_assessment(row, {"ref": item}, [], claim=claim)["verdict"], verdict)
        item = Evidence("ref", Document("a", "v1", "record.pdf"), {}, "王某当日要求办理退费，但未果。")
        row = assessment("c1", ["ref"], "NONE", [cite(item, relation="OPPOSE")])
        scoped = {"statement": "甲公司当日实际向王某退还全部服务费10万元"}
        self.assertEqual(facts.read_assessment(row, {"ref": item}, [], claim=scoped)["verdict"], "CONTRADICTED")

    def test_award_reference_restores_only_an_explicit_contiguous_result_prefix(self):
        claim = {"statement": "法院判决甲公司向王某退还全部费用并赔偿利息损失"}
        core = "甲公司向王某退还全部费用并赔偿相应的利息损失"
        for prefix, verdict in (("最终判决：", "SUPPORTED"), ("法院依法判令：", "SUPPORTED"), ("判决：", "SUPPORTED"),
                                ("王某请求法院判决：", "INDETERMINATE"), ("法院判决如下。", "INDETERMINATE")):
            with self.subTest(prefix=prefix):
                item = Evidence("award", Document("a", "v1", "record.pdf"), {}, prefix + core + "。")
                reference = {"evidence_id": "award", "start": len(prefix), "end": len(prefix+core),
                             "quote": core, "relation": "SUPPORT", "reason": "核对裁判结果。"}
                row = assessment("c1", ["award"], "FULL", [reference])
                result = facts.read_assessment(row, {"award": item}, [], claim=claim)
                self.assertEqual(result["verdict"], verdict)
                if verdict == "SUPPORTED":
                    self.assertEqual(result["references"][0]["quote"], prefix + core)
        original = "王某请求法院判决：" + core + "。"
        item = Evidence("award", Document("a", "v1", "record.pdf"), {}, original)
        start = original.index("判决：")
        reference = {"evidence_id": "award", "start": start, "end": len(original),
                     "quote": original[start:], "relation": "SUPPORT", "reason": "不完整引证。"}
        result = facts.read_assessment(assessment("c1", ["award"], "FULL", [reference]), {"award": item}, [], claim=claim)
        self.assertEqual(result["verdict"], "INDETERMINATE")

    def test_prior_unpaid_balance_or_other_payment_object_is_context(self):
        for statement, quote, verdict in (
            ("甲公司实际支付货款100万元", "2020年3月1日，乙公司发函，载明甲公司尚欠货款100万元。", "INDETERMINATE"),
            ("甲公司于2020年3月1日实际支付货款100万元", "2020年3月1日，乙公司发函，载明甲公司尚欠货款100万元。", "CONTRADICTED"),
            ("甲公司实际支付货款100万元", "截至2025年5月1日，甲公司始终未支付货款100万元。", "CONTRADICTED"),
            ("甲公司实际支付了80万元违约金", "甲公司未按照协议约定支付剩余款项。", "INDETERMINATE"),
            ("甲公司实际支付了80万元违约金", "甲公司仍未向乙公司支付80万元违约金。", "CONTRADICTED"),
        ):
            with self.subTest(statement=statement, quote=quote):
                item = Evidence("ref", Document("a", "v1", "record.pdf"), {}, quote)
                row = assessment("c1", ["ref"], "NONE", [cite(item, relation="OPPOSE")])
                self.assertEqual(facts.read_assessment(row, {"ref": item}, [], claim={"statement": statement})["verdict"], verdict)

    def test_explicit_award_result_is_distinct_from_a_request_and_actual_payment(self):
        claim = {"statement": "法院判令甲公司返还乙公司服务费3.5万元"}
        actual = {"statement": "甲公司实际向乙公司返还服务费3.5万元"}
        for quote, verdict in (
            ("判决确认合同解除，甲公司返还乙公司服务费3.5万元。", "SUPPORTED"),
            ("依据有关法律规定，判令甲公司返还乙公司服务费3.5万元。", "SUPPORTED"),
            ("乙公司请求法院判令甲公司返还乙公司服务费3.5万元。", "INDETERMINATE"),
        ):
            with self.subTest(quote=quote):
                item = Evidence("ref", Document("a", "v1", "record.pdf"), {}, quote)
                row = assessment("c1", ["ref"], "FULL", [cite(item)])
                self.assertEqual(facts.read_assessment(row, {"ref": item}, [], claim=claim)["verdict"], verdict)
                self.assertEqual(facts.read_assessment(row, {"ref": item}, [], claim=actual)["verdict"], "INDETERMINATE")

    def test_court_name_date_case_number_and_first_numbered_award_stay_linked(self):
        claim = {"statement": "法院判决甲公司向乙公司支付货款8万元及利息"}
        prefix = "北京市某人民法院于2021年1月26日作出（2020）京0109民初1877号民事判决：1."
        core = "甲公司于判决生效之日起七日内向乙公司支付货款8万元及利息"
        item = Evidence("award", Document("a", "v1", "record.pdf"), {}, prefix + core + "；2.驳回其他诉讼请求。")
        ref = {"evidence_id": "award", "start": len(prefix), "end": len(prefix+core), "quote": core,
               "relation": "SUPPORT", "reason": "记录裁判结果。"}
        row = assessment("c1", ["award"], "FULL", [ref])
        result = facts.read_assessment(row, {"award": item}, [], claim=claim)
        self.assertEqual(result["verdict"], "SUPPORTED")
        self.assertEqual(result["references"][0]["quote"], prefix + core)
    def test_approximate_wages_and_actual_payment_are_partial_when_date_missing(self):
        claim={"statement":"甲水务公司于2025年6月1日支付全部农民工工资422万余元"}
        paid=Evidence("paid",Document("a","v1","record.pdf"),{},"调解协议签订后，甲水务公司按期履行，422万余元农民工工资全部发放到位。")
        row=assessment("c1",["paid"],"PARTIAL",[cite(paid)])
        self.assertEqual(facts.read_assessment(row,{"paid":paid},[],claim=claim)["verdict"],"PARTIAL")
        self.assertEqual(rules.quantitative_coverage(claim["statement"],[paid.text]),(1,2))
        self.assertEqual(rules.quantitative_coverage("工资422万余元",["工资422万元"]),(0,1))
        self.assertEqual(rules.quantitative_coverage("工资422万元",["工资422万余元"]),(0,1))
        self.assertEqual(rules.quantitative_coverage("工资422元",["工资422余元"]),(0,1))
        plan=Evidence("paid",paid.document,{},"双方约定由甲水务公司支付全部农民工工资422万余元。")
        row=assessment("c1",["paid"],"PARTIAL",[cite(plan)])
        self.assertEqual(facts.read_assessment(row,{"paid":plan},[],claim=claim)["verdict"],"INDETERMINATE")

    def test_payment_channel_is_not_implied_by_paid_amount(self):
        claim={"statement":"王某通过银行转账向甲公司支付房款共计2193799元"}
        item=Evidence("paid",Document("a","v1","record.pdf"),{},"王某分两次向甲公司支付房款共计2193799元。")
        row=assessment("c1",["paid"],"FULL",[cite(item)])
        self.assertEqual(facts.read_assessment(row,{"paid":item},[],claim=claim)["verdict"],"PARTIAL")
        actual=Evidence("paid",item.document,{},"王某通过银行转账向甲公司支付房款共计2193799元。")
        row=assessment("c1",["paid"],"FULL",[cite(actual)])
        self.assertEqual(facts.read_assessment(row,{"paid":actual},[],claim=claim)["verdict"],"SUPPORTED")

    def test_passive_wage_result_does_not_need_unclaimed_payer(self):
        claim={"statement":"调解协议签订后422万余元农民工工资全部发放到位"}
        item=Evidence("paid",Document("a","v1","record.pdf"),{},"调解协议签订后，甲水务公司按期履行，422万余元农民工工资全部发放到位。")
        row=assessment("c1",["paid"],"PARTIAL",[cite(item)])
        self.assertEqual(facts.read_assessment(row,{"paid":item},[],claim=claim)["verdict"],"SUPPORTED")
        future=Evidence("paid",item.document,{},"调解协议签订后，预计422万余元农民工工资全部发放到位。")
        row=assessment("c1",["paid"],"PARTIAL",[cite(future)])
        self.assertNotEqual(facts.read_assessment(row,{"paid":future},[],claim=claim)["verdict"],"SUPPORTED")
        different=Evidence("paid",item.document,{},"调解协议签订后，甲水务公司按期履行，400万余元农民工工资全部发放到位。")
        row=assessment("c1",["paid"],"PARTIAL",[cite(different)])
        self.assertNotEqual(facts.read_assessment(row,{"paid":different},[],claim=claim)["verdict"],"SUPPORTED")

    def test_single_omitted_reference_recovers_full_unique_original_sentence(self):
        text="原告在庭审结束后前往被告处要求办理交房手续时，因被告要求支付物业费，故未完成交房手续。"
        original=Evidence("record",Document("a","v1","record.pdf"),{},text)
        shortened="原告在庭审结束后前往被告处要求办理交房手续时...故未完成交房手续"
        reference={"evidence_id":"record","start":0,"end":10,"quote":shortened,"relation":"OPPOSE","reason":"核对交房手续。"}
        claim={"statement":"原告与被告已经完成交房手续"}
        result=facts.read_assessment(assessment("c1",["record"],"NONE",[reference]),{"record":original},[],claim=claim)
        self.assertEqual(result["verdict"],"CONTRADICTED")
        self.assertEqual(result["references"][0]["quote"],text.rstrip("。"))
        for altered in (text+text, text.replace("因被告要求支付物业费，","因被告要求支付物业费。")):
            with self.assertRaisesRegex(HarnessError,"INVALID_EVIDENCE_REFERENCE"):
                facts.locate(altered,reference,"INVALID_EVIDENCE_REFERENCE")
        with self.assertRaisesRegex(HarnessError,"INVALID_SPLIT"):
            facts.locate(text,reference,"INVALID_SPLIT")

    def test_direct_date_lead_restores_only_same_claim_in_same_original_sentence(self):
        statement="甲公司与乙公司于2024年2月签订供货合同"
        event="甲公司与乙公司签订供货合同"
        text="时间回溯至2024年2月，"+event+"，合同约定按月结算。"
        item=Evidence("record",Document("a","v1","record.pdf"),{},text)
        short=span(event,text,evidence_id="record",relation="SUPPORT",reason="合同订立。")
        row=assessment("c1",["record"],"FULL",[short])
        result=facts.read_assessment(row,{"record":item},[],claim={"statement":statement})
        self.assertEqual(result["verdict"],"SUPPORTED")
        self.assertEqual(result["references"][0]["quote"],"时间回溯至2024年2月，"+event)
        for text in ("2024年3月，"+event+"。","2024年2月，甲公司收到付款。"+event+"。"):
            other=Evidence("record",item.document,{},text)
            short=span(event,text,evidence_id="record",relation="SUPPORT",reason="合同。")
            row=assessment("c1",["record"],"FULL",[short])
            self.assertNotEqual(facts.read_assessment(row,{"record":other},[],claim={"statement":statement})["verdict"],"SUPPORTED")
        short=span(event,item.text,evidence_id="record",relation="SUPPORT",reason="合同。")
        row=assessment("c1",["record"],"FULL",[short])
        self.assertNotEqual(facts.read_assessment(row,{"record":item},[],claim={"statement":statement.replace("2月","2月1日")})["verdict"],"SUPPORTED")

    def test_single_historical_refusal_does_not_prove_no_later_actual_refund(self):
        claim={"statement":"甲客栈已经实际向王某支付退款1000元"}
        refusal=Evidence("record",Document("a","v1","record.pdf"),{},"甲客栈以预订超过限时为由拒绝退款。")
        row=assessment("c1",["record"],"NONE",[cite(refusal,"OPPOSE")])
        result=facts.read_assessment(row,{"record":refusal},[],claim=claim)
        self.assertEqual(result["verdict"],"INDETERMINATE")
        self.assertEqual(result["references"][0]["relation"],"CONTEXT")
        continuous=Evidence("record",refusal.document,{},"甲客栈至今仍拒绝退款。")
        row=assessment("c1",["record"],"NONE",[cite(continuous,"OPPOSE")])
        self.assertEqual(facts.read_assessment(row,{"record":continuous},[],claim=claim)["verdict"],"CONTRADICTED")
        dated={"statement":"甲客栈于2024年5月1日实际向王某支付退款1000元"}
        contemporaneous=Evidence("record",refusal.document,{},"2024年5月1日，甲客栈拒绝退款。")
        row=assessment("c1",["record"],"NONE",[cite(contemporaneous,"OPPOSE")])
        self.assertEqual(facts.read_assessment(row,{"record":contemporaneous},[],claim=dated)["verdict"],"CONTRADICTED")

    def test_entity_name_does_not_create_a_sales_event(self):
        self.assertEqual(rules.missing_event_terms("甲销售公司在2020年初停止营业",["2020年初，该游泳馆已经闭店。"]),[])
        self.assertIn("卖出",rules.missing_event_terms("甲销售公司实际销售货物",["甲销售公司已停业。"]))

    def test_complete_refund_liability_decision_is_not_downgraded_by_generic_explanation(self):
        claim={"statement":"法院判决王某某对剩余预付款返还承担连带责任"}
        decision=Evidence("decision",Document("a","v1","judgment.pdf"),{},
                          "该法院依法判决，甲销售公司向消费者返还剩余预付款，王某某对上述预付款的返还承担连带责任。")
        context=Evidence("context",Document("b","v1","explanation.pdf"),{},
                         "经营者负有将预付款中尚未消费的部分应当予以返还，并依法认定股东对返还剩余预付款的债务承担连带责任。")
        sources={"decision":decision,"context":context}
        row=assessment("c1",list(sources),"FULL",[cite(decision),cite(context)])
        result=facts.read_assessment(row,sources,[],claim=claim)
        self.assertEqual(result["verdict"],"SUPPORTED")
        self.assertEqual([r["relation"] for r in result["references"]],["SUPPORT","CONTEXT"])
        for quote in (decision.text.replace("王某某","李某某"),decision.text.replace("剩余预付款","部分预付款"),
                      decision.text.replace("承担连带责任","不承担连带责任")):
            self.assertFalse(rules.complete_named_refund_liability(claim["statement"],quote))
        opposite=Evidence("opposite",Document("c","v1","opposite.pdf"),{},"法院判决王某某不承担连带责任。")
        sources["opposite"]=opposite
        row=assessment("c1",list(sources),"FULL",[cite(decision),cite(context),cite(opposite,"OPPOSE")])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"CONFLICT")

    def test_execution_wage_discovery_before_settlement_is_not_later_nonpayment(self):
        claim={"statement":"执行和解后30余名工人的工资仍未支付"}
        discovery=Evidence("discovery",Document("a","v1","record.pdf"),{},
                           "法院受理了以甲公司为被执行人的系列执行案件，经核查，新发现该公司存在严重欠薪问题，涉及30余名工人。")
        paid=Evidence("paid",Document("b","v1","payment.pdf"),{},"执行和解后，30余名工人工资全部发放完毕。")
        sources={"discovery":discovery,"paid":paid}
        row=assessment("c1",list(sources),"PARTIAL",[cite(discovery),cite(paid,"OPPOSE")])
        result=facts.read_assessment(row,sources,[],claim=claim)
        self.assertEqual(result["verdict"],"CONTRADICTED")
        self.assertEqual([ref["relation"] for ref in result["references"]],["CONTEXT","OPPOSE"])
        later=Evidence("discovery",discovery.document,{},"执行和解后，法院受理新的执行案件并发现甲公司仍拖欠30余名工人的工资。")
        sources["discovery"]=later
        row=assessment("c1",list(sources),"PARTIAL",[cite(later),cite(paid,"OPPOSE")])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"CONFLICT")

    def test_refund_order_amount_is_not_evidence_of_actual_refund(self):
        claim={"statement":"甲健身公司于2024年6月1日实际退还王某1600元"}
        order=Evidence("order",Document("a","v1","judgment.pdf"),{},"审理法院遂判决甲健身公司退还王某会员卡剩余费用1600元。")
        row=assessment("c1",["order"],"PARTIAL",[cite(order)])
        result=facts.read_assessment(row,{"order":order},[],claim=claim)
        self.assertEqual(result["verdict"],"INDETERMINATE")
        self.assertEqual(result["references"][0]["relation"],"CONTEXT")
        actual=Evidence("order",order.document,{},"法院查明甲健身公司于2024年6月1日已经退还王某1600元。")
        row=assessment("c1",["order"],"FULL",[cite(actual)])
        self.assertEqual(facts.read_assessment(row,{"order":actual},[],claim=claim)["verdict"],"SUPPORTED")

    def test_earlier_partial_refund_survives_a_later_cessation_with_bound_actor(self):
        claim={"statement":"甲销售公司于2020年3月5日向家长退还了部分未使用费用"}
        context=Evidence("context",Document("a","v1","context.pdf"),{},"众多家长到甲销售公司经营的游泳馆办卡消费并支付费用。")
        history=Evidence("refund",Document("b","v1","history.pdf"),{},"该公司在退还部分家长未使用费用后便不再进行退款。")
        sources={"context":context,"refund":history}
        row=assessment("c1",list(sources),"PARTIAL",[cite(context,"CONTEXT"),cite(history)])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"PARTIAL")
        combined=Evidence("refund",history.document,{},context.text+"该游泳馆已经闭店。"+history.text)
        short=span(history.text,combined.text,evidence_id="refund",relation="SUPPORT",reason="历史退款。")
        actual=facts.read_assessment(assessment("c1",["refund"],"PARTIAL",[short]),{"refund":combined},[],claim=claim)
        self.assertEqual(actual["verdict"],"PARTIAL")
        self.assertIn(context.text,[ref["quote"] for ref in actual["references"] if ref["relation"]=="CONTEXT"])
        aliased={**short,"evidence_id":"b1e1"}
        actual=facts.read_assessment(assessment("c1",["b1e1"],"PARTIAL",[aliased]),{"b1e1":combined},[],claim=claim)
        self.assertEqual(actual["verdict"],"PARTIAL")
        self.assertTrue(all(ref["evidence_id"]=="refund" for ref in actual["references"]))
        other=Evidence("context",context.document,{},"众多家长到乙销售公司经营的游泳馆办卡消费并支付费用。")
        sources={"context":other,"refund":history}
        row=assessment("c1",list(sources),"PARTIAL",[cite(other,"CONTEXT"),cite(history)])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"INDETERMINATE")
        denial=Evidence("refund",history.document,{},"甲销售公司从未退还家长未使用费用。")
        sources={"context":context,"refund":denial}
        row=assessment("c1",list(sources),"PARTIAL",[cite(context,"CONTEXT"),cite(denial)])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"INDETERMINATE")

    def test_completed_settlement_counter_requires_actual_bound_fulfillment(self):
        claim={"statement":"甲工程公司在调解协议履行完毕后仍未支付拖欠货款"}
        agreement="双方达成调解协议：甲工程公司分五期支付拖欠货款；乙公司解除保全措施。"
        original=Evidence("record",Document("a","v1","record.pdf"),{},agreement+"目前，已全部履行完毕。")
        completion="目前，已全部履行完毕。"
        short=span(completion,original.text,evidence_id="record",relation="OPPOSE",reason="实际履行。")
        result=facts.read_assessment(assessment("c1",["record"],"NONE",[short]),{"record":original},[],claim=claim)
        self.assertEqual(result["verdict"],"CONTRADICTED")
        self.assertEqual(result["references"][0]["quote"],original.text)
        plan=Evidence("record",original.document,{},agreement)
        self.assertEqual(facts.read_assessment(assessment("c1",["record"],"NONE",[cite(plan,"OPPOSE")]),{"record":plan},[],claim=claim)["verdict"],"INDETERMINATE")
        anonymous=Evidence("other",Document("b","v1","other.pdf"),{},completion)
        sources={"record":plan,"other":anonymous}
        row=assessment("c1",list(sources),"NONE",[cite(plan,"CONTEXT"),cite(anonymous,"OPPOSE")])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"INDETERMINATE")
        unrelated=Evidence("record",original.document,{},agreement+"乙公司另行履行采购合同。"+completion)
        self.assertEqual(facts.read_assessment(assessment("c1",["record"],"NONE",[cite(unrelated,"OPPOSE")]),{"record":unrelated},[],claim=claim)["verdict"],"INDETERMINATE")

    def test_batch_completion_uses_actual_evidence_id_and_reassesses_expanded_reference(self):
        text="甲工程公司在调解协议履行完毕后仍未支付拖欠货款"
        completion="目前，已全部履行完毕。"
        original=Evidence("record",Document("a","v1","record.pdf"),{},
                          "双方达成调解协议：甲工程公司分五期支付拖欠货款；乙公司解除保全措施。"+completion)
        verifier=SimpleNamespace(settings=SimpleNamespace(timeout=90),model=None,retrieval=None,clock=monotonic)
        state=facts._Run(verifier,None,{"track":"litigation","stage":"first_instance"})
        state.fragment=text
        claim={"claim_id":"c1","statement":text,"quote":text,"start":0,"end":len(text),"references":[],"missing":[],
               "reason":"","verdict":"INDETERMINATE","coverage":None,"assessment_complete":False}
        state.claims.append(claim)
        item=batch.BatchItem("case","b1",state,text,[original],reassess_claims=[claim])
        payload=item.model_input(False)
        span_id=next(row["span_id"] for row in payload["evidence"][0]["spans"] if row["text"]==completion)
        def response(selected):
            return {"assessments":[assessment("c1",["b1e1"],"NONE",[{"span_id":selected,"relation":"OPPOSE","reason":"实际履行。"}])]}
        item.apply_assessments(response(span_id),"reassess",claims=[claim])
        self.assertEqual(claim["verdict"],"CONTRADICTED")
        self.assertEqual(claim["references"][0]["quote"],original.text)
        self.assertEqual(claim["references"][0]["evidence_id"],"record")
        next_payload=item.model_input(False)
        retained=next_payload["prior_references"]["c1"][0]["span_id"]
        retained_text=next(row["text"] for row in next_payload["evidence"][0]["spans"] if row["span_id"]==retained)
        self.assertEqual(retained_text,original.text)
        item.apply_assessments(response(retained),"reassess",claims=[claim])
        self.assertEqual(claim["verdict"],"CONTRADICTED")
        self.assertEqual(claim["references"][0]["quote"],original.text)
        self.assertEqual(state.issues,[])

    def test_payment_amount_requires_same_named_parties_and_same_day_full_payment(self):
        claim={"statement":"王某已经支付全部入会费用2000元"}
        contract=Evidence("contract",Document("a","v1","contract.pdf"),{},
                          "2024年1月1日，王某与甲健身公司签订会员服务合同，约定入会费2000元。")
        paid=Evidence("paid",Document("b","v1","receipt.pdf"),{},"当日，王某向甲健身公司支付全部费用。")
        sources={"contract":contract,"paid":paid}
        row=assessment("c1",list(sources),"FULL",[cite(contract,"CONTEXT"),cite(paid)])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"SUPPORTED")
        start=contract.text.index("入会费2000元")
        short={**cite(contract,"CONTEXT"),"start":start,"end":start+8,"quote":"入会费2000元"}
        row=assessment("c1",list(sources),"FULL",[short,cite(paid)])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"SUPPORTED")
        for text in ("当日，王某向乙健身公司支付全部费用。","当日，王某向甲健身公司支付部分费用。","次月，王某向甲健身公司支付全部费用。",
                     "当日，王某向甲健身公司支付全部培训费用。"):
            other=Evidence("paid",paid.document,{},text)
            sources={"contract":contract,"paid":other}
            row=assessment("c1",list(sources),"FULL",[cite(contract,"CONTEXT"),cite(other)])
            self.assertNotEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"SUPPORTED")
        wrong_contract=Evidence("contract",contract.document,{},"2024年1月1日，王某与甲健身公司签订会员服务合同，约定入会费3000元。")
        sources={"contract":wrong_contract,"paid":paid}
        row=assessment("c1",list(sources),"FULL",[cite(wrong_contract,"CONTEXT"),cite(paid)])
        self.assertNotEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"SUPPORTED")
        another=Evidence("another",contract.document,{},"2024年1月1日，王某与甲健身公司签订培训合同，约定培训费3000元。")
        sources={"contract":contract,"paid":paid,"another":another}
        row=assessment("c1",list(sources),"FULL",[cite(contract,"CONTEXT"),cite(paid),cite(another,"CONTEXT")])
        self.assertNotEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"SUPPORTED")

    def test_delivery_result_and_acceptance_dispute_are_separate(self):
        delivery=Evidence("delivery",Document("a","v1","delivery.pdf"),{},"甲公司制造并交付4台机床。")
        acceptance=Evidence("acceptance",Document("b","v1","acceptance.pdf"),{},"乙公司认为机床未调试好，法院记载4台机床未验收。")
        sources={"delivery":delivery,"acceptance":acceptance}
        claim={"statement":"甲公司制造并交付4台机床"}
        row=assessment("c1",list(sources),"FULL",[cite(delivery),cite(acceptance,"OPPOSE")])
        result=facts.read_assessment(row,sources,[],claim=claim)
        self.assertEqual(result["verdict"],"SUPPORTED")
        self.assertEqual([r["relation"] for r in result["references"]],["SUPPORT","CONTEXT"])
        qualified=Evidence("delivery",delivery.document,{},"甲公司按约制造并交付完4台机床后，双方发生验收争议。")
        sources={"delivery":qualified,"acceptance":acceptance}
        row=assessment("c1",list(sources),"PARTIAL",[cite(qualified),cite(acceptance,"OPPOSE")])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"SUPPORTED")
        wrong_count=Evidence("delivery",delivery.document,{},"甲公司制造并交付3台机床。")
        sources={"delivery":wrong_count,"acceptance":acceptance}
        row=assessment("c1",list(sources),"PARTIAL",[cite(wrong_count),cite(acceptance,"OPPOSE")])
        self.assertNotEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"SUPPORTED")
        missing=Evidence("acceptance",acceptance.document,{},"甲公司根本未交付4台机床。")
        sources={"delivery":delivery,"acceptance":missing}
        row=assessment("c1",list(sources),"FULL",[cite(delivery),cite(missing,"OPPOSE")])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"CONFLICT")
        fewer=Evidence("acceptance",acceptance.document,{},"甲公司实际仅交付3台机床，且均未验收。")
        sources={"delivery":delivery,"acceptance":fewer}
        row=assessment("c1",list(sources),"FULL",[cite(delivery),cite(fewer,"OPPOSE")])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"CONFLICT")

    def test_recovery_event_keeps_partial_only_for_same_actor(self):
        claim={"statement":"甲设备公司于2025年6月5日恢复生产经营"}
        source=Evidence("e1",Document("a","v1","record.pdf"),{},"甲设备公司已恢复生产经营。")
        row=assessment("c1",["e1"],"FULL",[cite(source)])
        self.assertEqual(facts.read_assessment(row,{"e1":source},[],claim=claim)["verdict"],"PARTIAL")
        other=Evidence("e1",source.document,{},"乙设备公司已恢复生产经营。")
        row=assessment("c1",["e1"],"PARTIAL",[cite(other)])
        self.assertEqual(facts.read_assessment(row,{"e1":other},[],claim=claim)["verdict"],"INDETERMINATE")

    def test_recovery_in_execution_keeps_partial_only_with_matching_debtor_and_court(self):
        claim={"statement":"甲材料公司于2025年6月5日恢复生产经营"}
        context=Evidence("case",Document("a","v1","context.pdf"),{},"某市东城区人民法院受理了以甲材料公司为被执行人的执行案件，涉及工人工资。")
        source=Evidence("recovery",Document("b","v1","recovery.pdf"),{},"执行过程中，东城区法院帮助兑付工人工资，该公司成功恢复生产经营。")
        sources={"case":context,"recovery":source}
        row=assessment("c1",list(sources),"PARTIAL",[cite(context,"CONTEXT"),cite(source)])
        result=facts.read_assessment(row,sources,[],claim=claim)
        self.assertEqual(result["verdict"],"PARTIAL")
        context_quote="甲材料公司"
        recovery_quote="该公司成功恢复生产经营"
        a=context.text.index(context_quote)
        b=source.text.index(recovery_quote)
        short_context={**cite(context,"CONTEXT"),"start":a,"end":a+len(context_quote),"quote":context_quote}
        short_recovery={**cite(source),"start":b,"end":b+len(recovery_quote),"quote":recovery_quote}
        row=assessment("c1",list(sources),"PARTIAL",[short_context,short_recovery])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"PARTIAL")
        for text in ("执行过程中，西城区法院帮助兑付工人工资，该公司恢复生产经营。","执行过程中，东城区法院帮助兑付工人工资，该公司尚未恢复生产经营。"):
            other=Evidence("recovery",source.document,{},text)
            sources={"case":context,"recovery":other}
            row=assessment("c1",list(sources),"PARTIAL",[cite(context,"CONTEXT"),cite(other)])
            self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"INDETERMINATE")

    def test_work_place_does_not_refute_labor_contract_signature(self):
        claim={"statement":"王某与甲物流公司订立劳动合同"}
        contract=Evidence("contract",Document("a","v1","contract.pdf"),{},"王某实际与甲物流公司订立劳动合同。")
        workplace=Evidence("workplace",Document("b","v1","workplace.pdf"),{},"王某在乙公司门店工作并由乙公司直接管理。")
        sources={"contract":contract,"workplace":workplace}
        row=assessment("c1",list(sources),"FULL",[cite(contract),cite(workplace,"OPPOSE")])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"SUPPORTED")
        denial=Evidence("workplace",workplace.document,{},"王某未与甲物流公司订立劳动合同。")
        sources={"contract":contract,"workplace":denial}
        row=assessment("c1",list(sources),"FULL",[cite(contract),cite(denial,"OPPOSE")])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"CONFLICT")

    def test_different_consumption_count_cannot_also_support_claim(self):
        claim={"statement":"张某消费38次"}
        item=Evidence("count",Document("a","v1","record.pdf"),{},"张某在该公司消费12次。")
        evidence={"count":item}
        result=facts.read_assessment(assessment("c1",["count"],"PARTIAL",[cite(item),cite(item,"OPPOSE")]),evidence,[],claim=claim)
        self.assertEqual(result["verdict"],"CONTRADICTED")
        result=facts.read_assessment(assessment("c1",["count"],"FULL",[cite(item)]),evidence,[],claim=claim)
        self.assertEqual(result["verdict"],"INDETERMINATE")

    def test_eventual_payment_does_not_refute_earlier_nonpayment(self):
        claim={"statement":"甲公司在达成一揽子和解前未按协议履行付款义务"}
        old=Evidence("old",Document("a","v1","a.pdf"),{},"甲公司未按协议履行付款义务。")
        later=Evidence("later",Document("b","v1","b.pdf"),{},"甲公司依约及时履行了全部付款义务，法院解除了保全措施。")
        sources={"old":old,"later":later}
        row=assessment("c1",list(sources),"PARTIAL",[cite(old),cite(later,"OPPOSE")])
        result=facts.read_assessment(row,sources,[],claim=claim)
        self.assertEqual(result["verdict"],"PARTIAL")
        self.assertEqual(result["references"][1]["relation"],"CONTEXT")
        same_period=Evidence("later",later.document,{},"在达成和解协议前，甲公司已经付清全部款项。")
        sources={"old":old,"later":same_period}
        row=assessment("c1",list(sources),"PARTIAL",[cite(old),cite(same_period,"OPPOSE")])
        self.assertEqual(facts.read_assessment(row,sources,[],claim=claim)["verdict"],"CONFLICT")

    def test_production_failure_causation_argument_is_context_not_opposition(self):
        claim = {"statement": "甲设备公司未能生产出合格产品"}
        actual = Evidence("actual", Document("a", "v1", "a.pdf"), {}, "甲设备公司实际未能生产出合格产品。")
        cause = Evidence("cause", Document("b", "v1", "b.pdf"), {}, "甲设备公司辩称模具存在问题，导致设备无法正常运行。")
        evidence = {item.evidence_id:item for item in (actual, cause)}
        row = assessment("c1", list(evidence), "FULL", [cite(actual), cite(cause, "OPPOSE")])
        result = facts.read_assessment(row, evidence, [], claim=claim)
        self.assertEqual(result["verdict"], "SUPPORTED")
        self.assertEqual([ref["relation"] for ref in result["references"]], ["SUPPORT", "CONTEXT"])
        opposite = Evidence("opposite", Document("c", "v1", "c.pdf"), {}, "甲设备公司已经生产出合格产品。")
        evidence = {item.evidence_id:item for item in (actual, opposite)}
        row = assessment("c1", list(evidence), "FULL", [cite(actual), cite(opposite, "OPPOSE")])
        self.assertEqual(facts.read_assessment(row, evidence, [], claim=claim)["verdict"], "CONFLICT")

    def test_linked_first_refund_with_missing_date_keeps_partial_support(self):
        claim = {"statement": "甲装备公司于2025年7月20日支付首期退款"}
        order = Evidence("order", Document("order", "v1", "order.pdf"), {},
                         "法院判决解除买卖合同，甲装备公司限期返还乙机械公司全部货款。")
        refund = Evidence("refund", Document("refund", "v1", "refund.pdf"), {},
                          "双方遵照协议履行，拿到退款的乙机械公司恢复生产。")
        receipt = Evidence("receipt", Document("receipt", "v1", "receipt.pdf"), {},
                           "首笔款项顺利汇入乙机械公司账户。")
        evidence = {item.evidence_id:item for item in (order, refund, receipt)}
        row = assessment("c1", list(evidence), "PARTIAL", [cite(order, "CONTEXT"), cite(refund), cite(receipt)])
        result = facts.read_assessment(row, evidence, [], claim=claim)
        self.assertEqual(result["verdict"], "PARTIAL")
        self.assertEqual([ref["relation"] for ref in result["references"]], ["CONTEXT", "SUPPORT", "SUPPORT"])
        self.assertTrue(result["missing"])
        for text in ("首笔款项顺利汇入丙机械公司账户。", "首笔款项尚未汇入乙机械公司账户。"):
            with self.subTest(text=text):
                other = Evidence("receipt", receipt.document, {}, text)
                wrong = {**evidence, "receipt":other}
                row = assessment("c1", list(wrong), "PARTIAL", [cite(order, "CONTEXT"), cite(refund), cite(other)])
                self.assertEqual(facts.read_assessment(row, wrong, [], claim=claim)["verdict"], "INDETERMINATE")
        row = assessment("c1", list(evidence), "FULL", [cite(order, "CONTEXT"), cite(refund), cite(receipt)])
        self.assertEqual(facts.read_assessment(row, evidence, [], claim=claim)["verdict"], "INDETERMINATE")
        no_order = Evidence("order", order.document, {}, "法院认定甲装备公司无需返还乙机械公司货款。")
        wrong = {**evidence,"order":no_order}
        row = assessment("c1", list(wrong), "PARTIAL", [cite(no_order, "CONTEXT"), cite(refund), cite(receipt)])
        self.assertEqual(facts.read_assessment(row, wrong, [], claim=claim)["verdict"], "INDETERMINATE")
        quantified = Evidence("order", order.document, {}, "法院判决解除合同，甲装备公司限期返还乙机械公司全部货款80万元。")
        sources = {"order":quantified, "receipt":receipt}
        row = assessment("c1", list(sources), "PARTIAL", [cite(quantified, "CONTEXT"), cite(receipt)])
        result = facts.read_assessment(row, sources, [], claim=claim)
        self.assertEqual(result["verdict"], "PARTIAL")
        self.assertTrue(any("交易流水" in value for value in result["missing"]))
        short = {"evidence_id":"order","start":0,"end":2,"quote":"法院","relation":"CONTEXT","reason":"裁判背景"}
        row = assessment("c1", list(sources), "PARTIAL", [short, cite(receipt)])
        result = facts.read_assessment(row, sources, [], claim=claim)
        self.assertEqual(result["verdict"], "PARTIAL")
        self.assertEqual(result["references"][0]["quote"], quantified.text)
        separated = Evidence("order", order.document, {}, "法院认为合同有效。甲装备公司限期返还乙机械公司全部货款80万元。")
        sources = {"order":separated, "receipt":receipt}
        row = assessment("c1", list(sources), "PARTIAL", [short, cite(receipt)])
        self.assertEqual(facts.read_assessment(row, sources, [], claim=claim)["verdict"], "INDETERMINATE")
        unrelated = Evidence("receipt", receipt.document, {}, "另一笔首期款项顺利汇入乙机械公司账户。")
        sources = {"order":quantified, "receipt":unrelated}
        row = assessment("c1", list(sources), "PARTIAL", [cite(quantified, "CONTEXT"), cite(unrelated)])
        self.assertEqual(facts.read_assessment(row, sources, [], claim=claim)["verdict"], "INDETERMINATE")

    def test_payment_after_settlement_rejects_support_from_earlier_agreement(self):
        claim = {"statement": "达成和解协议后，甲运输公司仍未履行付款义务"}
        earlier = Evidence("e1", Document("before", "v1", "before.pdf"), {},
                           "双方达成赔偿协议，甲运输公司未按该协议履行付款义务。")
        later = Evidence("e2", Document("after", "v1", "after.pdf"), {},
                         "达成和解协议后，甲运输公司依约履行了全部付款义务。")
        row = assessment("c1", ["e1", "e2"], "FULL", [cite(earlier), cite(later, "OPPOSE")])
        result = facts.read_assessment(row, {"e1": earlier, "e2": later}, [], claim=claim)
        self.assertEqual(result["verdict"], "CONTRADICTED")
        self.assertEqual([ref["relation"] for ref in result["references"]], ["CONTEXT", "OPPOSE"])
        agreement = Evidence("e3", Document("agreement", "v1", "agreement.pdf"), {},
                             "双方就款项支付及争议解决方式达成和解协议。")
        row = assessment("c1", ["e1", "e2", "e3"], "PARTIAL", [cite(earlier), cite(agreement), cite(later, "OPPOSE")])
        result = facts.read_assessment(row, {"e1":earlier,"e2":later,"e3":agreement}, [], claim=claim)
        self.assertEqual(result["verdict"], "CONTRADICTED")
        self.assertEqual([ref["relation"] for ref in result["references"]], ["CONTEXT", "CONTEXT", "OPPOSE"])
        agreement = Evidence("e3", agreement.document, {}, "双方达成和解协议。")
        row = assessment("c1", ["e1", "e2", "e3"], "PARTIAL", [cite(earlier), cite(agreement), cite(later, "OPPOSE")])
        result = facts.read_assessment(row, {"e1":earlier,"e2":later,"e3":agreement}, [], claim=claim)
        self.assertEqual(result["verdict"], "CONTRADICTED")

    def test_cited_explicit_court_result_and_sales_synonyms(self):
        for statement, text in (
            ("法院判令甲公司支付货款8万元", "最终判决甲公司给付货款8万元。"),
            ("甲公司出售货物", "甲公司销售货物。"),
        ):
            with self.subTest(statement=statement):
                evidence = Evidence("e1", Document("source", "v1", "source.pdf"), {}, text)
                row = assessment("c1", ["e1"], "FULL", [cite(evidence)])
                self.assertEqual(facts.read_assessment(row, {"e1": evidence}, [], claim={"statement": statement})["verdict"], "SUPPORTED")

    def test_full_award_survives_removal_of_redundant_context(self):
        claim = {"statement": "法院判令甲公司支付货款8万元及利息"}
        actual = Evidence("e1", Document("source", "v1", "source.pdf"), {},
                          "最终判决甲公司给付货款8万元及利息。")
        background = Evidence("e2", Document("source2", "v1", "source2.pdf"), {}, "判令甲公司支付相应利息")
        row = assessment("c1", ["e1", "e2"], "FULL", [cite(actual), cite(background)])
        result = facts.read_assessment(row, {"e1": actual, "e2": background}, [], claim=claim)
        self.assertEqual(result["verdict"], "SUPPORTED")
        self.assertEqual([ref["relation"] for ref in result["references"]], ["SUPPORT", "CONTEXT"])

    def test_partial_event_retains_only_matching_actual_event(self):
        claim = {"statement": "张某于2025年5月1日停止直播"}
        for text, verdict in (("张某停播。", "PARTIAL"), ("李某停播。", "INDETERMINATE"),
                              ("张某没有停播。", "INDETERMINATE")):
            with self.subTest(text=text):
                evidence = Evidence("e1", Document("source", "v1", "source.pdf"), {}, text)
                row = assessment("c1", ["e1"], "PARTIAL", [cite(evidence)])
                self.assertEqual(facts.read_assessment(row, {"e1": evidence}, [], claim=claim)["verdict"], verdict)
        claim = {"statement": "甲设备公司最终支付20万元"}
        for text in ("甲设备公司未能支付。", "甲设备公司未付清。"):
            with self.subTest(text=text):
                evidence = Evidence("e1", Document("source", "v1", "source.pdf"), {}, text)
                row = assessment("c1", ["e1"], "PARTIAL", [cite(evidence)])
                self.assertEqual(facts.read_assessment(row, {"e1": evidence}, [], claim=claim)["verdict"], "INDETERMINATE")

    def test_heading_and_missing_contract_scope_recovered_without_resplitting_prior_claim(self):
        text = "（一）双方约定盈亏五五分担。该约定覆盖合伙期间产生的全部盈亏。"
        verifier = SimpleNamespace(settings=SimpleNamespace(timeout=90), model=None, retrieval=None, clock=monotonic)
        run = facts._Run(verifier, None, {"track": "litigation", "stage": "first_instance"})
        run.initialize_claims(text, {"claims": [{"quote": "双方约定盈亏五五分担。", "statement": "双方约定分担盈亏。"}],
                                     "excluded_spans": [], "overflow": False})
        previous = run.claims[0].copy()
        run.recover_unprocessed()
        self.assertEqual(run.claims[0], previous)
        self.assertEqual(run.claims[1]["quote"], "该约定覆盖合伙期间产生的全部盈亏。")
        self.assertFalse(run.claims[1]["assessment_complete"])
        self.assertEqual(run.unprocessed, [])
        self.assertEqual(run.issues, [])
        self.assertEqual(run.excluded[0]["quote"], "（一）")

    def test_defined_transaction_period_and_participant_contribution_cannot_be_excluded(self):
        self.assertTrue(rules.factual_exclusion("自2024年1月至2024年5月期间，双方频繁进行股票交易"))
        self.assertTrue(rules.factual_exclusion("被答辩人提供资金，答辩人提供选股建议"))

    def test_exact_discourse_cue_does_not_create_standalone_fact(self):
        text = "答辩人认为，双方应当严格按照约定的五五比例分担。"
        split = {"claims": [{"quote": "双方", "statement": "双方"},
                            {"quote": "约定的五五比例分担。", "statement": "约定五五分担"}],
                 "excluded_spans": [], "overflow": False}
        _, _, excluded, unprocessed, _ = facts.split_fragment(text, split)
        self.assertEqual([x["quote"] for x in excluded], ["答辩人认为，", "应当严格按照"])
        self.assertEqual(unprocessed, [])
        self.assertNotIn("双方未支付款项", facts.DISCOURSE_CUES)

    def test_recovered_holding_gap_has_focused_recall_and_keeps_exact_quote(self):
        text = "在持仓期间（2024年5月27日至2026年5月21日，共466天），公司发布公告。"
        verifier = SimpleNamespace(settings=SimpleNamespace(timeout=90), model=None, retrieval=None, clock=monotonic)
        run = facts._Run(verifier, None, {"track": "litigation", "stage": "first_instance"})
        run.initialize_claims(text, {"claims": [{"quote": "公司发布公告。", "statement": "公司发布公告。"}],
                                     "excluded_spans": [], "overflow": False})
        run.recover_unprocessed()
        self.assertIn("466天 持仓", dict((claim["claim_id"], queries) for claim, queries in run.supplement_plan(0))["c2"])
        self.assertEqual(text[run.claims[1]["start"]:run.claims[1]["end"]], run.claims[1]["quote"])

    def test_distribution_qualifier_recovers_original_context_without_replacing_claims(self):
        text = "双方合作。期间经历了甲股票（盈利840元）、乙股票（盈利2800元）的盈利分配，随后发生争议。"
        verifier = SimpleNamespace(settings=SimpleNamespace(timeout=90), model=None, retrieval=None, clock=monotonic)
        run = facts._Run(verifier, None, {"track": "litigation", "stage": "first_instance"})
        run.initialize_claims(text, {"claims": [{"quote": "期间经历了甲股票（盈利840元）、乙股票（盈利2800元）", "statement": "交易盈利"}],
                                     "excluded_spans": [{"quote": "双方合作。", "reason": "背景"},
                                                        {"quote": "随后发生争议。", "reason": "背景"}], "overflow": False})
        run.recover_unprocessed()
        self.assertIn("期间经历了甲股票（盈利840元）、乙股票（盈利2800元）的盈利分配", run.claims[1]["quote"])
        self.assertEqual(run.unprocessed, [])

    def test_authoritative_whole_article_requires_explicit_paragraph_boundary(self):
        self.assertEqual(law._paragraph_address("第三十三条第二款"), ("第三十三条", 2))
        self.assertEqual(law._paragraph_text("第三十三条 第一款完整原文。\n第二款完整原文。", "第三十三条", 2), "第二款完整原文。")
        self.assertIsNone(law._paragraph_text("第三十三条 第一款完整原文。第二款完整原文。", "第三十三条", 2))
        self.assertIsNone(law._paragraph_address("第三十三条第二款第一项"))

    def test_invalid_claim_anchor_does_not_discard_other_exact_fact(self):
        text = "账户持有股票。交易亏损78509.27元。"
        claims, indices, _, unprocessed, _ = facts.split_fragment(text, {
            "claims": [{"quote": "账户持有股票。", "statement": "账户持有股票。"},
                       {"quote": "亏了很多", "statement": "亏损78509.27元。"}],
            "excluded_spans": [], "overflow": False})
        self.assertEqual(indices, [0])
        self.assertEqual(claims[0]["quote"], "账户持有股票。")
        self.assertEqual(unprocessed[0]["quote"], "交易亏损78509.27元。")

    def test_unrelated_exact_quote_cannot_support_holding_dates(self):
        fragment = "在持仓期间（2024年5月27日至2026年5月21日，共466天），"
        source = Evidence("e1", Document("material", "v1", "source.pdf"), {}, "力反对呈请。")
        claim = {"claim_id": "c1", **span(fragment, fragment, statement="持仓期间为2024年5月27日至2026年5月21日，共466天。"), "references": []}
        row = assessment("c1", [source.evidence_id], "FULL", [cite(source)])
        result = facts.read_assessment(row, {source.evidence_id: source}, [], claim=claim)
        self.assertEqual(result["verdict"], "INDETERMINATE")
        self.assertEqual(result["references"][0]["relation"], "CONTEXT")

    def test_partial_without_support_is_uncertain(self):
        source = Evidence("e1", Document("material", "v1", "source.pdf"), {}, "证券记录：78,509.27元。")
        row = assessment("c1", [source.evidence_id], "PARTIAL", [cite(source, "CONTEXT")])
        result = facts.read_assessment(row, {source.evidence_id: source}, [])
        self.assertEqual(result["verdict"], "INDETERMINATE")

    def test_exclusion_overlaps_exact_claim(self):
        text = "实际支付50元，依法驳回。"
        result = {"claims": [{"quote": "实际支付50元", "statement": "实际支付50元"}],
                  "excluded_spans": [{"quote": text, "reason": "法律请求"}], "overflow": False}
        claims, _, excluded, unprocessed, _ = facts.split_fragment(text, result)
        self.assertEqual(claims[0]["quote"], "实际支付50元")
        self.assertEqual(excluded[0]["quote"], "，依法驳回。")
        self.assertEqual(unprocessed, [])

    def test_multiple_actual_quotes_cover_distinct_dates_and_days(self):
        text = "持仓从2024年5月27日至2026年5月21日，共466天。"
        first = Evidence("e1", Document("source", "v1", "source.pdf"), {}, "买入：2024-05-27")
        second = Evidence("e2", first.document, {}, "卖出：2026年5月21日，持有466天。")
        claim = {"statement": text}
        items = {item.evidence_id: item for item in (first, second)}
        row = assessment("c1", list(items), "FULL", [cite(first), cite(second)])
        self.assertEqual(facts.read_assessment(row, items, [], claim=claim)["verdict"], "SUPPORTED")
        row["references"] = [cite(second)]
        self.assertEqual(facts.read_assessment(row, items, [], claim=claim)["verdict"], "PARTIAL")

    def test_no_shared_fact_cannot_support_non_numeric_claim(self):
        evidence = Evidence("e1", Document("source", "v1", "source.pdf"), {}, "法院确认已送达诉讼材料。")
        row = assessment("c1", ["e1"], "FULL", [cite(evidence)])
        claim = {"statement": "双方签署委托理财协议。"}
        self.assertEqual(facts.read_assessment(row, {"e1": evidence}, [], claim=claim)["verdict"], "INDETERMINATE")

    def test_explicit_opposite_fact_cannot_be_used_as_support(self):
        pairs = (
            ("双方已经签署买卖协议。", "买方未能与卖方签订买卖协议。"),
            ("保险人没有明确说明免责条款。", "保险人已经就免责条款进行了明确说明。"),
            ("涉案工程尚未竣工验收。", "该工程已竣工验收合格。"),
            ("保证人对律师费承担保证责任。", "律师费不属于保证责任范围，保证人不承担保证责任。"),
            ("这两笔银行付款均属本合同价款。", "这两笔付款与本合同无关联性。"),
            ("投资利息应计至实际清偿之日。", "利息自2020年3月1日起至2021年3月1日止计算。"),
            ("甲不需满足任何条件即可无条件退费。", "只有在未开始服务时才退费。"),
            ("法院最终支持全额退款5000元。", "法院认定合同价款5000元，应退款3000元，超过部分不予支持。"),
            ("工程款已经支付完毕。", "法院判令被告向原告给付剩余工程款。"),
            ("甲承担全部责任，乙无责。", "乙承担事故的全部责任，甲无责。"),
            ("对方驾驶人承担全部责任。", "被保险货车驾驶人承担全部责任，对方驾驶人无责。"),
            ("被保险货车驾驶人无责。", "被保险货车驾驶人承担全部责任，对方驾驶人无责。"),
            ("保险人没有明确说明。", "保险人已对免责条款进行明确说明。"),
            ("承包人已提交全额发票。", "承包人仅开具了部分发票，其余发票未提交。"),
            ("最终裁决认定未要求原股东支付任何欠款。", "裁决确认三股东对本案欠款承担给付责任。"),
        )
        for statement, quote in pairs:
            with self.subTest(statement=statement):
                source = Evidence("e1", Document("material", "v1", "source.pdf"), {}, quote)
                row = assessment("c1", ["e1"], "FULL", [cite(source)])
                result = facts.read_assessment(row, {"e1": source}, [], claim={"statement": statement})
                self.assertNotIn(result["verdict"], {"SUPPORTED", "PARTIAL"})
                self.assertEqual(result["references"][0]["relation"], "CONTEXT")

    def test_matching_negative_and_positive_facts_can_still_be_supported(self):
        pairs = (
            ("双方未签署买卖协议。", "双方一直未签订买卖协议。"),
            ("涉案工程已经竣工验收。", "该工程已竣工验收合格。"),
            ("保证人不承担律师费的保证责任。", "保证人不承担律师费的保证责任。"),
            ("甲承担全部责任，乙无责。", "交通事故认定：甲承担事故的全部责任，乙无责。"),
            ("法院最终支持退款5000元。", "法院判令被告退还5000元。"),
            ("法院最终支持退款5000元。", "本院判决如下：一、被告退还原告5000元。"),
            ("法院最终支持退款5000元。", "一、被告退还原告5000元。"),
            ("工程款未支付完毕。", "尚欠工程款，应向承包人给付工程款。"),
            ("甲承担全部责任。", "甲承担事故的全部责任，乙无责。"),
            ("承包人已提交全额发票。", "承包人已提交全额发票。"),
        )
        for statement, quote in pairs:
            with self.subTest(statement=statement):
                source = Evidence("e1", Document("material", "v1", "source.pdf"), {}, quote)
                row = assessment("c1", ["e1"], "FULL", [cite(source)])
                result = facts.read_assessment(row, {"e1": source}, [], claim={"statement": statement})
                self.assertEqual(result["verdict"], "SUPPORTED")

        statement = "承包人于2024年3月1日支付2000元投标保证金，工程尚未竣工验收。"
        source = Evidence("e1", Document("material", "v1", "source.pdf"), {},
                          "承包人于2024年3月1日支付2000元投标保证金。工程已经竣工验收合格。")
        row = assessment("c1", ["e1"], "FULL", [cite(source), cite(source, "OPPOSE")])
        result = facts.read_assessment(row, {"e1": source}, [], claim={"statement": statement})
        self.assertEqual((result["verdict"], result["coverage"]), ("CONFLICT", "PARTIAL"))

    def test_wrapped_announcement_keeps_event_and_date_in_same_original_span(self):
        original = "公司公告显示，债权人\n于2025年2月4日向香港特别行政区高等\n法院提出了对公司的清盘呈请。"
        item = Evidence("e1", Document("source", "v1", "source.pdf"), {}, original)
        claim = {"statement": "2025年2月4日债权人向香港高等法院提出清盘呈请。"}
        short = span("于2025年2月4日向香港特别行政区高等\n", original, evidence_id="e1", relation="SUPPORT", reason="核对公告")
        row = assessment("c1", ["e1"], "FULL", [short])
        self.assertEqual(facts.read_assessment(row, {"e1": item}, [], claim=claim)["verdict"], "PARTIAL")
        anchors = batch.BatchItem("case", "b1", None, "", [item]).anchors({"b1e1": item})
        self.assertEqual(anchors["b1e1"]["b1e1s1"]["quote"], original)
        row["references"] = [cite(item)]
        self.assertEqual(facts.read_assessment(row, {"e1": item}, [], claim=claim)["verdict"], "SUPPORTED")

    def test_split_restores_unique_original_whitespace_and_retains_ambiguity_check(self):
        fragment = "实际支付 50 元。"
        value = facts.locate(fragment, {"quote": "实际支付50元"}, "INVALID_SPLIT")
        self.assertEqual(value["quote"], "实际支付 50 元")
        self.assertEqual(fragment[value["start"]:value["end"]], value["quote"])
        with self.assertRaisesRegex(HarnessError, "INVALID_SPLIT"):
            facts.locate(fragment + fragment, {"quote": "实际支付50元"}, "INVALID_SPLIT")

    def test_repeated_punctuation_exclusions_do_not_invalidate_real_claims(self):
        fragment = "甲付款，乙收款，丙签收。"
        split = {"claims": [{"quote": claim, "statement": claim} for claim in ("甲付款", "乙收款", "丙签收")],
                 "excluded_spans": [{"quote": "，", "reason": "标点"}, {"quote": "。", "reason": "标点"}], "overflow": False}
        claims, _, excluded, unprocessed, _ = facts.split_fragment(fragment, split)
        self.assertEqual(len(claims), 3)
        self.assertEqual(excluded, [])
        self.assertEqual(unprocessed, [])

    def test_abbreviated_exclusion_preserves_valid_claim_and_unprocessed_original(self):
        fragment = "实际支付50元。如果法院认可该约定，则应当依法处理。"
        split = {"claims": [{"quote": "实际支付50元", "statement": "实际支付50元"}],
                 "excluded_spans": [{"quote": "如果法院认可…依法处理。", "reason": "法律论述"}], "overflow": False}
        claims, _, excluded, unprocessed, _ = facts.split_fragment(fragment, split)
        self.assertEqual(len(claims), 1)
        self.assertEqual(excluded, [])
        self.assertEqual(unprocessed[0]["quote"], "。如果法院认可该约定，则应当依法处理。")

    def test_single_structural_particle_between_anchored_claims(self):
        fragment = "总亏损100元中剩余50元。"
        split = {"claims": [{"quote": "总亏损100元", "statement": "总亏损100元"},
                            {"quote": "剩余50元", "statement": "剩余50元"}], "excluded_spans": [], "overflow": False}
        _, _, excluded, unprocessed, _ = facts.split_fragment(fragment, split)
        self.assertEqual([row["quote"] for row in excluded], ["中"])
        self.assertEqual(unprocessed, [])

    def test_source_intro_and_conjunction_require_adjacent_claims(self):
        fragment = "聊天记录显示，已付首款；且已退尾款。"
        split = {"claims": [{"quote": value, "statement": value} for value in ("已付首款", "已退尾款")],
                 "excluded_spans": [], "overflow": False}
        _, _, excluded, unprocessed, _ = facts.split_fragment(fragment, split)
        self.assertEqual([row["quote"] for row in excluded], ["聊天记录显示，", "；且"])
        self.assertEqual(unprocessed, [])
        split["claims"].pop()
        self.assertTrue(facts.split_fragment(fragment, split)[3])

    def test_current_case_header_only_uses_confirmed_local_number(self):
        from evidence_harness.legal.legal_references import plan_reference, references_in

        number = "(2025)京0101民初8号"
        context = SimpleNamespace(profile={"current_case_number": number})
        for fragment in ("案号：" + number, "本案案号：" + number,
                         f"案号：{number}    案由：买卖合同纠纷",
                         f"答辩人因买卖合同纠纷一案【案号：{number}】，现提出答辩意见如下："):
            reference, = references_in(fragment)
            result = plan_reference(reference, context, None, self.fail, fragment, {})
            self.assertEqual(result["source_status"], "REVIEW_PROFILE_LOCATED")
            self.assertEqual(result["source_type"], "CURRENT_CASE_METADATA")

    def test_local_case_header_rejects_citations_and_unconfirmed_numbers(self):
        from evidence_harness.legal.legal_references import current_case_header

        number = "(2025)京0101民初8号"
        for text, confirmed in [(f"案号：{number} 案由：合同纠纷", None),
                                (f"案号：{number} 案由：合同纠纷", "(2025)京0101民初9号"),
                                (f"参见【案号：{number}】，现提出答辩意见如下：", number),
                                (f"案号：{number} 案由：合同纠纷。法院认为", number)]:
            start = text.index(number)
            self.assertIsNone(current_case_header(text, start, start + len(number), confirmed))

    def test_ocr_formatted_original_numeric_anchors_remain_real_evidence(self):
        text = "2024/05/ 27- 2 026/ 05/ 21\n累计盈亏○ 盈亏率 清仓次数 持仓天数\n- 78, 50 9. 27\n- 76. 53% 1次 466天"
        claim = "2024年5月27日至2026年5月21日持仓466天，亏损78,509.27元。"
        self.assertEqual(rules.quantitative_coverage(claim, [text]), (4, 4))
        self.assertEqual(rules.missing_event_terms(claim, [text]), [])
        source = Evidence("e1", Document("source", "v1", "source.pdf"), {}, text)
        result = facts.read_assessment(assessment("c1", ["e1"], "FULL", [cite(source)]), {"e1": source}, [], claim={"statement": claim})
        self.assertEqual(result["verdict"], "SUPPORTED")
        self.assertEqual(result["references"][0]["quote"], text)
        self.assertEqual(rules.quantitative_coverage("持仓1466天", ["1 466天"]), (0, 1))

    def test_supplement_search_keeps_specific_dates_and_amounts(self):
        quote = "在持仓期间（2024年5月27日至2026年5月21日，共466天）"
        self.assertEqual(search.queries_for(quote, quote, 1), ("2024年5月27日 2026年5月21日 466天 持仓",))
        self.assertEqual(search.queries_for(quote, quote, 2), ("466天 持仓",))

    def test_quantified_holding_period_cannot_disappear_as_background(self):
        text = "在持仓期间（2024年5月27日至2026年5月21日，共466天），发生争议。"
        result = {"claims": [], "excluded_spans": [{"quote": text, "reason": "背景"}], "overflow": False}
        _, _, excluded, unprocessed, _ = facts.split_fragment(text, result)
        self.assertEqual(excluded, [])
        self.assertEqual(unprocessed[0]["quote"], text)

    def test_case_identifier_and_decision_are_separate_from_context(self):
        claim = "本案案由为合伙合同纠纷，案号为（2026）冀1082民初****号。"
        self.assertEqual(rules.quantitative_coverage(claim, ["案由：合伙合同纠纷"]), (0, 1))
        self.assertEqual(rules.quantitative_coverage(claim, ["案号：（2026）冀1082民初****号"]), (1, 1))
        text = "被答辩人在466天的时间里选择不卖出该股票。"
        self.assertIn("当事人作出继续持仓的明确决定", rules.missing_event_terms(text, ["历史交易明细：持仓天数466天"]))
        self.assertNotIn("当事人作出继续持仓的明确决定", rules.missing_event_terms(text, ["我决定继续持有。", "持仓天数466天"]))

    def test_final_loss_does_not_refute_historical_profit(self):
        source = Evidence("e1", Document("source", "v1", "source.pdf"), {}, "交易明细：累计盈亏 -78509.27元。")
        row = assessment("c1", ["e1"], "NONE", [cite(source, "OPPOSE")])
        claim = {"statement": "当事人在持仓期间曾获得过盈利。"}
        result = facts.read_assessment(row, {"e1": source}, [], claim=claim)
        self.assertEqual(result["verdict"], "INDETERMINATE")
        self.assertEqual(result["references"][0]["relation"], "CONTEXT")

    def test_loss_share_and_excess_are_recalculated_without_asserting_basis(self):
        text = "全部亏损78,509.27元应按五五分担的合伙约定处理，即被告应承担39,254.64元。原告诉请被告承担76,009元，其超出部分36,754.36元。"
        results = amounts.loss_share_checks(text)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(row["verdict"] == "INDETERMINATE" and not row["references"] for row in results))
        self.assertIn("39254.64 元", results[0]["reason"])
        self.assertIn("36754.36 元", results[1]["reason"])
        self.assertEqual([row["verdict"] for row in amounts.loss_share_checks(text.replace("36,754.36", "36,750.36"))],
                         ["INDETERMINATE", "CONTRADICTED"])

    def test_tiered_hypothetical_does_not_use_threshold_as_total_loss(self):
        text = "其次，如果按照被答辩人的逻辑，亏损5000元以内的按五五分（答辩人承担2500元），则总亏损78,509.27元中剩余的73,509.27元同样应当按照五五比例分担，即答辩人另行承担36,754.64元，合计答辩人应承担39,254.64元。"
        results = amounts.loss_share_checks(text)
        self.assertEqual(len(results), 4)
        self.assertTrue(all(row["verdict"] == "INDETERMINATE" and "算术一致" in row["reason"] for row in results))
        self.assertIn("2500.00 + 36754.64 = 39254.64", results[-1]["reason"])
        self.assertEqual(amounts.loss_share_checks(text.replace("另行承担36,754.64", "另行承担36,754.00"))[2]["verdict"], "CONTRADICTED")
