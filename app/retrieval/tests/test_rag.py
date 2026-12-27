import json
import sqlite3
import unittest
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from doclingrag import rag
from doclingrag.build import build_index
from doclingrag.evidence_v2 import Record
from doclingrag.http_search import search_document_index
from doclingrag.index import STRUCTURED_INDEX_VERSION, Evidence, add_evidence, initialize, open_index, search, search_document
from doclingrag.neural import add_vectors, bundled_models
from doclingrag.rag_allocation import support_swaps
from doclingrag.rag_rank import allocate, prepare_views, score_pairs
from doclingrag.rag_support import SupportCorpus, query_facts


class FixtureEncoder:
    fingerprint = "rag-test-encoder"

    def encode(self, texts, *, query=False):
        return np.tile(np.array([1, 0, 0, 0], dtype="<f4"), (len(texts), 1))


class DocumentRagTests(unittest.TestCase):
    def test_default_query_encoder_threads_adapt_to_cpu_and_keep_explicit_budget(self):
        for cpus, expected in ((32, 6), (8, 4), (4, 2), (None, 2)):
            with self.subTest(cpus=cpus), patch("doclingrag.neural.os.cpu_count", return_value=cpus):
                models = bundled_models()
                self.assertEqual(models["encoder"].threads, expected)
                self.assertEqual(models["reranker"].threads, 2)
                configured = bundled_models(threads=3, rerank_workers=2)
                self.assertEqual(configured["encoder"].threads, 3)
                self.assertEqual(configured["reranker"].threads, 3)
                self.assertEqual(configured["reranker"].batch_workers, 2)

    def test_actual_settlement_completion_candidate_requires_related_agreement(self):
        from doclingrag.rag_counter_priority import counter_topics, allocate_counter_topics

        query = "甲工程公司在调解协议履行完毕后仍未支付拖欠货款"
        texts = ["双方达成调解协议：甲工程公司分五期支付拖欠货款。",
                 "甲工程公司希望分期支付货款。", "甲工程公司原先欠款。", "双方确认欠款。", "合同还款安排。",
                 "目前，已全部履行完毕。", "目前，尚未全部履行完毕。", "预计将全部履行完毕。", "另一协议已全部履行完毕。"]
        order = list(range(len(texts)))
        signals = counter_topics(query,texts,order[:5],[""]*len(texts))
        self.assertTrue(signals[5])
        self.assertFalse(any(signals[i] for i in (0,6,7,8)))
        self.assertFalse(any(counter_topics(query.replace("甲工程公司","乙工程公司"),texts,order[:5],[""]*len(texts))))
        self.assertFalse(any(counter_topics("甲工程公司签订调解协议",texts,order[:5],[""]*len(texts))))
        joint = np.ones((len(texts),1))
        chosen = allocate_counter_topics(query,order,np.linspace(1,0,len(texts)),joint,joint,np.array([False]),np.ones(1),texts)
        self.assertIn(5,chosen[:5])
        self.assertEqual(chosen[:2],[0,1])

    def ranked_fixture(self, query, texts):
        keys = list(range(1, len(texts)+1))
        facts = query_facts(query)
        corpus = SupportCorpus({"rows": {str(key): {"context": text} for key, text in zip(keys, texts, strict=True)}})
        raw, locations = corpus.matrix(facts, keys)
        spans = [[corpus.passage(key)[n][0] for n in selected] for key, selected in zip(keys, locations, strict=True)]
        features = np.tile(np.linspace(.98, .70, len(keys))[:, None], (1, 6))
        return allocate(keys, features, facts, raw, raw, raw, corpus.weights(facts), spans, texts,
                        [False]*len(keys), query=query)

    def test_extended_budget_recovers_dated_direct_sale_without_replacing_top_five(self):
        query = "原告于2025年5月21日自行卖出全部股票。双方最终结算合伙财产。原告要求支付10000元。"
        texts = [f"证明目的：原告于2025年5月21日卖出股票，双方结算10000元。材料第{n}项。"
                 for n in range(1, 11)]
        texts += ["5月21日上午8:02\n我把股票卖了\n把钱给我。",
                  "2024年5月21日\n我把股票卖了\n把钱给我。",
                  "5月22日\n我已经把股票卖了你把钱给我。"]
        sources = ["说明材料"]*10+["当日聊天", "其他年度聊天", "事后聊天"]
        # 固定高相关候选及局部事实分值，隔离扩展位置事件线索的实际影响。
        keys = list(range(1, len(texts)+1))
        facts = query_facts(query)
        raw = np.zeros((len(keys), len(facts)))
        features = np.tile(np.asarray([.96-.01*i for i in range(10)]+[.35,.34,.33])[:, None], (1, 6))
        args = (keys, features, facts, raw, raw, raw, np.ones(len(facts)),
                [[text]*len(facts) for text in texts], texts, [False]*len(texts))
        before = allocate(*args, query=query)
        after = allocate(*args, query=query, sources=sources)
        self.assertNotIn(11, before[:10])
        self.assertEqual(after[:5], before[:5])
        self.assertIn(11, after[:10])
        self.assertEqual(sorted(after), list(range(1, 14)))

    def test_event_signals_separate_sale_date_report_and_other_identifier(self):
        from doclingrag.rag_event_priority import event_signals

        query = "订单编号DD-1001，2025年5月21日自行卖出全部股票，双方最终结算。"
        texts = ["订单号DD-1001\n5月21日上午8:02\n我把股票卖了，把钱给我。",
                 "订单号DD-1001\n2024年5月21日\n我把股票卖了，把钱给我。",
                 "订单号DD-1002\n2025年5月21日\n我把股票卖了，把钱给我。",
                 "订单号DD-1001\n5月27日\n我已经把股票卖了，把钱给我。",
                 "订单号DD-1001\n5月21日\n5月27日\n我把股票卖了，把钱给我。"]
        values = event_signals(query, texts, ["当日", "错年", "其他订单", "事后", "错日"], np.ones(len(texts)))
        np.testing.assert_allclose(values["completed_sale_date"], [.5, 0., 0., 0., 0.])
        self.assertEqual({key for key in values if isinstance(key, tuple)}, {("sale_demand", "当日"), ("sale_demand", "事后")})
        self.assertNotIn("completed_sale", event_signals("双方选择不卖出股票，继续持仓。", texts, ["同一材料"]*5, np.ones(5)))
        self.assertEqual(event_signals("2025年5月21日原告没有卖出股票，双方尚未结算。", texts, ["同一材料"]*5, np.ones(5)), {})
        self.assertEqual(event_signals("该案中原告于2025年5月21日卖出股票，法院判决结算。", texts, ["同一材料"]*5, np.ones(5)), {})

    def test_event_signals_limit_duplicate_payment_demands_to_two_sources(self):
        from doclingrag.rag_event_priority import event_signals

        query = "原告于2025年5月21日卖出全部股票，双方最终结算。"
        text = "5月21日上午10:00\n我已经把股票卖了，把钱给我。"
        values = event_signals(query, [text]*3, ["来源一", "来源二", "来源三"], np.array([.7, .8, .5]))
        self.assertEqual({key for key in values if isinstance(key, tuple)},
                         {("sale_demand", "来源一"), ("sale_demand", "来源二")})

    def test_threshold_comparison_prefers_payment_linked_to_exceeding_loss(self):
        from doclingrag.rag_event_priority import event_signals

        query = "对方声称存在6000元止损线，历史交易记录能够核对。"
        texts = ["亏损6400\n每人6400/2=3200\n亏损1000\n每人500\n3200+500=3700\n¥3700.00 已被接收",
                 "亏损6400\n每人6400/2=3200\n亏损1000\n¥500.00 已被接收",
                 "亏损5900\n每人5900/2=2950\n¥2950.00 已被接收"]
        values = event_signals(query, texts, ["同一材料"]*3, np.ones(3))["historical_threshold_comparison"]
        self.assertGreater(values[0], values[1])
        self.assertGreater(values[1], 0.)
        self.assertEqual(values[2], 0.)

    def test_holding_reason_and_approximate_profit_use_local_original_text(self):
        from doclingrag.rag_event_priority import event_signals

        query = "双方建议继续持仓，理由涉及房地产政策预期。"
        texts = ["这个票还要继续拿着吗？\n我看着呢，没事。月底降息，房地产有望改善。",
                 "证明目的：继续持仓，房地产政策。",
                 "继续拿着？\n拿着吧。"]
        values = event_signals(query, texts, ["材料"]*3, np.ones(3))
        self.assertGreater(values[("holding_reason", "政策")][0], 0.)
        self.assertEqual(values[("holding_reason", "政策")][1], 0.)
        self.assertEqual(values[("holding_reason", "政策")][2], 0.)
        profit = "其历史盈利分得约8000余元。"
        rows = ["累计盈利每人 6500+1600=8100", "转账8100元", "累计盈利每人 3000+1500=4500"]
        values = event_signals(profit, rows, ["材料"]*3, np.ones(3))["approximate_profit_record"]
        self.assertGreater(values[0], 0.)
        self.assertEqual(values[1:].tolist(), [0., 0.])

    def test_actual_ledger_and_market_event_require_concrete_original_content(self):
        from doclingrag.rag_event_priority import event_signals

        query = "涉案股票的巨额亏损与市场风险及公司自身经营危机相关。"
        texts = ["交易明细\n成交价 成交量 成交额\n卖出清仓\n实现盈亏10000元",
                 "资讯：上市公司担保票据违约未公告，存在暴雷风险。",
                 "证明目的：交易明细显示亏损，公告显示公司风险。"]
        values = event_signals(query, texts, ["交易明细", "资讯", "说明材料"], np.ones(3))
        self.assertGreater(values["actual_transaction_ledger"][0], 0.)
        self.assertEqual(values["actual_transaction_ledger"][1:].tolist(), [0., 0.])
        self.assertGreater(values["market_event_original"][1], 0.)
        self.assertEqual(values["market_event_original"][[0, 2]].tolist(), [0., 0.])

    def test_top_five_preserves_distinct_money_facts_and_potential_difference(self):
        query = "双方约定合同总价为10000元。已支付5000元，另支付3000元。"
        texts = ["合同总价为10000元。签署记录。", "双方约定合同总价为10000元。",
                 "合同总价为10000元，签约。", "约定合同总价10000元。",
                 "合同总价10000元，双方签字。", "付款凭证显示已经支付5000元。",
                 "第二笔付款记录显示另支付3000元。", "补充协议记载合同总价为10050元。"]
        result = self.ranked_fixture(query, texts)
        self.assertEqual(result[:2], [1, 2])
        self.assertEqual(set(result[:5]), {1, 2, 6, 7, 8})
        self.assertEqual(sorted(result), list(range(1, 9)))

    def test_top_five_keeps_existing_pleading_and_equal_share_original(self):
        query = "原告主张双方按五五比例分担亏损，请求承担全部款项。"
        texts = ["原告主张盈亏五五分担。", "证据目录：双方五五分担亏损。",
                 "原告被告五五分担。", "证明目的：双方亏损各半。",
                 "民事起诉状\n诉讼请求\n请判令承担相关款项。",
                 "双方讨论，如果亏了，一人承担一半，如果盈利也是一人一半。",
                 "其他材料记载诉讼过程。"]
        result = self.ranked_fixture(query, texts)
        self.assertIn(5, result[:5])
        self.assertIn(6, result[:5])

    def test_potential_difference_requires_comparable_amount_or_concrete_settlement_condition(self):
        from doclingrag.rag_priority import potential_counter_score

        query = "合同编号HT-1001，合同总价10000.25元。"
        self.assertGreater(potential_counter_score(query, "合同号HT-1001，合同总价10050元。"), 0)
        for text in ("合同号HT-1001，合同总价10000.250元。", "合同号HT-1001，合同总价10000元。",
                     "合同号HT-1002，合同总价10050元。", "合同号HT-1001，已支付10050元。"):
            with self.subTest(text=text):
                self.assertEqual(potential_counter_score(query, text), 0)
        settlement = "双方合同关系已于2025年5月1日终止，并最终结算合同价款。"
        self.assertGreater(potential_counter_score(settlement, "如果验收完毕就结清五万块钱；如果未验收，则年底结清5万。"), 0)
        self.assertEqual(potential_counter_score(settlement, "如果下雨则另约时间，材料中列示5万元。"), 0)
        self.assertEqual(potential_counter_score(settlement, "证明目的：若验收完毕则年底结清5万元。"), 0)

    def test_distinct_guarantee_exclusions_and_other_disposition_are_reserved(self):
        query = "保证人对律师费及保全保险费均承担保证责任。"
        texts = ["保证人对受让价款承担保证责任。", "律师费及保全保险费列入申请人的请求。",
                 "申请人缴纳律师费及保全保险费。", "合同约定保证责任范围。", "保证人参加了庭审。",
                 "保全保险费不属于约定的保证责任范围。",
                 "律师费损失不属约定的保证责任范围，保证人不承担保证责任。"]
        result = self.ranked_fixture(query, texts)
        self.assertTrue({6, 7} <= set(result[:5]))
        self.assertEqual(sorted(result), list(range(1, 8)))

        query = "仲裁庭最终判令返还全部90000元损失。"
        texts = ["申请人请求返还90000元损失。", "一、被申请人向申请人返还货款20000元；",
                 "被申请人拒付合同价款。", "申请人提出损失及证据清单。",
                 "双方对损失数额存在争议。", "二、驳回申请人的其他仲裁请求。"]
        result = self.ranked_fixture(query, texts)
        self.assertTrue({1, 2, 6} <= set(result[:5]))
        self.assertEqual(sorted(result), list(range(1, 7)))
        # 泛化约束：未主张全部请求获支持时，不能因裁决有其他驳回项便挤占相关原文。
        query = "裁决要求受让人支付利息至实际清偿之日。"
        texts = ["申请人请求支付投资利息。", "一、被申请人向申请人支付股份转让价款。",
                 "利息已经计算至约定日期。", "利息计算期间及约定利率。", "支付日期和逾期利息。",
                 "二、驳回申请人的其他仲裁请求。"]
        result = self.ranked_fixture(query, texts)
        self.assertNotIn(6, result[:5])

    def test_rerank_budget_preserves_whole_views_and_full_recall_pool(self):
        order = list(range(1, 61))
        candidate = {"parent": order, "parts": [{
            "views": [{"text": "完整子段"}, {"text": "第一句"}, {"text": "第二句"}],
            "view_rrf": [order, order[::-1], order],
        }]}
        rows = {str(key): {"context": f"证据{key}"} for key in order}
        pairs = {}
        views = prepare_views(candidate, rows, pairs)["views"]
        self.assertEqual([len(view["entries"]) for view in views], [40, 20, 20])
        self.assertEqual([entry["candidate"] for entry in views[1]["entries"]], order[::-1][:20])
        self.assertEqual(len(pairs), 80)
        self.assertEqual(candidate["parent"], list(range(1, 61)))

    def test_parallel_rerank_preserves_exact_batch_scores(self):
        from doclingrag.neural import Reranker, MODEL_DIR

        pairs = [(f"交易记录{i}号", f"项目{i}付款金额为{i * 10}元。") for i in range(200)]
        serial, parallel = dict.fromkeys(pairs), dict.fromkeys(pairs)
        model = Reranker(MODEL_DIR / "rerank", threads=2, batch_workers=2)
        score_pairs(model, serial)
        with patch("doclingrag.neural.Reranker", side_effect=AssertionError("重复初始化排序会话")):
            score_pairs(model, parallel, parallel=True)
        self.assertEqual(serial, parallel)

    def test_rerank_resumes_completed_batches_with_exact_inputs(self):
        from document_review.rerank_cache import RerankBatchCache

        class Ranker:
            fingerprint = "model-1"
            max_tokens = 384
            threads = 2

            def __init__(self, cache=None, interrupt=False):
                self.batch_cache = cache
                self.interrupt = interrupt
                self.calls = []

            def run(self, batch):
                self.calls.append(batch)
                if self.interrupt and len(self.calls) == 3:
                    raise RuntimeError("interrupted")
                # 批次中的其他输入也影响结果，验证恢复保持完全相同的批次。
                return np.array([int(pair[0]) + sum(int(row[0]) for row in batch) / 100 for pair in batch]), None

        root = Path(self.enterContext(TemporaryDirectory()))
        pairs = dict.fromkeys((str(i).zfill(2), "evidence") for i in range(25))
        expected = pairs.copy()
        score_pairs(Ranker(), expected)
        interrupted = Ranker(RerankBatchCache(root), interrupt=True)
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            score_pairs(interrupted, pairs.copy())

        resumed = Ranker(RerankBatchCache(root))
        progress = []
        score_pairs(resumed, pairs, lambda *event: progress.append(event))
        self.assertEqual(resumed.calls, interrupted.calls[2:] + [[("24", "evidence")]])
        self.assertEqual(progress[0], ("rerank_pairs", 16, 25))
        self.assertEqual(progress[-1], ("rerank_pairs", 25, 25))
        self.assertEqual(pairs, expected)

        changed = Ranker(RerankBatchCache(root))
        changed.fingerprint = "model-2"
        score_pairs(changed, pairs.copy())
        self.assertEqual(len(changed.calls), 4)

        # 文本长度保持一致，仅包含变化输入的批次需要重算。
        changed_input = dict.fromkeys((query, "new-text" if query == "01" else text) for query, text in pairs)
        changed = Ranker(RerankBatchCache(root))
        score_pairs(changed, changed_input)
        self.assertEqual(len(changed.calls), 1)

        key = resumed.batch_cache.key(resumed, interrupted.calls[0])
        (root / f"{key}.json").write_text("invalid checkpoint", encoding="utf-8")
        recovered = Ranker(RerankBatchCache(root))
        score_pairs(recovered, pairs)
        self.assertEqual(recovered.calls, interrupted.calls[:1])
        self.assertEqual(pairs, expected)

    def test_new_build_uses_projection_and_preserves_native_citations(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        corpus = root / "corpus"
        corpus.mkdir()
        source = corpus / "交易.pdf"
        source.write_bytes(b"fixture projection")
        manifest = root / "manifest.json"
        manifest.write_text(json.dumps({"case_id": "case", "snapshot_id": "snapshot", "documents": [
            {"path": source.name, "document_id": "doc", "document_version": "1", "sha256": sha256(source.read_bytes()).hexdigest()}
        ]}), encoding="utf8")
        native = [
            (Evidence(source.name, "第 1 页 · #/texts/0", (1,), "项目乙的原始交易说明。"), Record("record-a", "")),
            (Evidence(source.name, "第 1 页 · #/tables/0 · 表内第 1 行", (1,), "买入价格\t0.875"), Record("table/0", "", "table")),
            (Evidence(source.name, "第 1 页 · #/tables/0 · 表内第 2 行", (1,), "卖出价格\t0.220"), Record("table/1", "", "table")),
            (Evidence(source.name, "第 2 页 · #/texts/1", (2,), "另一页无关文字。"), Record("record-b", "")),
            (Evidence(source.name, "第 3 页 · #/texts/2", (3,), "原文" * 90 + "。"), Record("record-c", "")),
        ]
        output = root / "index.sqlite"
        encoder = FixtureEncoder()
        with patch("doclingrag.neural.Encoder", return_value=encoder):
            self.assertEqual(build_index(corpus, output, 4, version=STRUCTURED_INDEX_VERSION,
                                         manifest=manifest, projected_sources={source.name: native}), (1, 5))
        with open_index(output) as db:
            self.assertTrue(rag.available(db))
            self.assertEqual(db.execute("SELECT count(*) FROM evidence").fetchone()[0], 5)
            projected = db.execute("SELECT body,quote,pages FROM rag_fragment ORDER BY id").fetchall()
            self.assertTrue(all(len(row["body"]) <= 180 for row in projected))
            self.assertTrue(all(len(row["quote"]) <= 360 for row in projected))
            self.assertTrue(all("另一页" not in row["quote"] for row in projected if row["pages"] == "[1]"))
            candidate = rag.candidate_ids(db, "项目乙买入价格0.875，卖出价格0.220。", encoder, source.name)
            self.assertGreater(len(candidate["parent"]), len(candidate["dedup"]))
        result = search_document_index(output, "项目乙买入价格0.875，卖出价格0.220。", 5, {"encoder": encoder})
        quote = next(r for r in result["results"] if "0.875" in r["text"] and "0.220" in r["text"])
        self.assertEqual(quote["location"]["pages"], [1])
        self.assertIn("#/tables/0", quote["location"]["position"])
        self.assertEqual(quote["text"], "\n".join(row.text for row, _ in native[:3]))
        with open_index(output) as db:
            rows = list(rag.citation_rows(db, source.name, quote["location"]["position"]))
            self.assertIn(quote["text"], [row["body"] for row in rows])
        self.assertEqual(search_document_index(output, "。！？", 5, {"encoder": encoder})["results"], [])

    def test_adaptive_budget_is_based_on_union(self):
        self.assertEqual(rag._budget(list(range(120)), list(range(48, 168))), 80)
        self.assertEqual(rag._budget(list(range(120)), list(range(20, 140))), 40)
        self.assertEqual(rag._distinct([1, 2, 3], {1: "same", 2: "same", 3: "different"}), [1, 3])

    def test_legacy_index_accepts_unmodified_long_document_query(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db)
            evidence = Evidence("材料.pdf", "第 1 页", (1,), "原告曾支付设备货款5000元。")
            add_evidence(db, [evidence])
            query = '被告否认“设备货款5000元”已支付。' + "原文内容。" * 120
            self.assertGreater(len(query), 512)
            result = search_document(db, query)
            self.assertEqual(result.matches, [evidence])

    def test_transaction_queries_exclude_unrelated_procedure_sources(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db)
            agency = Evidence("委托代理合同.docx", "第 1 段", (), "本案合伙投资纠纷，代理费为5000元。")
            notice = Evidence("民事诉讼风险提示书.pdf", "第 1 页", (1,), "合伙投资损失请求赔偿有诉讼风险。")
            receipt = Evidence("证券交易流水.pdf", "第 1 页", (1,), "股票投资亏损5000元。实际交易发生后卖出。")
            add_evidence(db, [agency, notice, receipt])
            query = "股票投资亏损5000元。"
            for retrieve in (search_document, search):
                result = retrieve(db, query, 5)
                self.assertIn(receipt, result.matches)
                self.assertNotIn(agency, result.candidates)
                self.assertNotIn(notice, result.candidates)
            self.assertIn(agency, search_document(db, "本案投资纠纷的律师代理费5000元。").matches)
            self.assertIn(notice, search_document(db, "投资损失请求赔偿的诉讼风险提示。").matches)
            self.assertIn(agency, search_document(db, query, source=agency.source).matches)

    def test_batch_neural_ranking_only_reorders_frozen_candidates(self):
        models = bundled_models()
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db, version=STRUCTURED_INDEX_VERSION)
            evidence = [
                (Evidence("材料.pdf", f"第 {n} 页 · #/texts/{n}", (n,), f"项目{n}的设备付款金额为{n * 1000}元。"),
                 Record(f"record-{n}", ""))
                for n in range(1, 13)
            ]
            add_evidence(db, evidence, structured=True)
            add_vectors(db, models["encoder"])
            rag.build_projection(db, models["encoder"])
            queries = ["项目12的付款金额为12000元。", "项目3的付款金额为3000元。", "。！？"]
            results = rag.search_documents(db, queries, 5, None, **models)
            for query in queries[:2]:
                pool = rag.candidate_ids(db, query, models["encoder"])
                rows = {row["id"]: row["quote"] for row in db.execute("SELECT id,quote FROM rag_fragment")}
                self.assertEqual({item.text for item in results[query].candidates}, {rows[k] for k in pool["dedup"]})
                self.assertEqual(len(results[query].matches), 5)
                self.assertEqual(len(results[query].candidates), len(pool["dedup"]))
                self.assertEqual(results[query].matches, results[query].candidates[:5])
            self.assertEqual(results[queries[-1]].matches, [])

    def test_fact_swap_keeps_protected_positions_and_existing_support(self):
        matrix = np.zeros((11, 2))
        matrix[0, 0] = 1.
        matrix[10, 1] = 1.
        initial = list(range(10))
        selected = support_swaps(matrix, np.ones(2), initial, np.ones(11), protected=8)
        self.assertEqual(selected[:8], initial[:8])
        self.assertIn(10, selected)
        self.assertEqual(len(set(selected)), 10)
        np.testing.assert_array_equal(matrix[selected].max(axis=0), [1., 1.])


if __name__ == "__main__":
    unittest.main()
