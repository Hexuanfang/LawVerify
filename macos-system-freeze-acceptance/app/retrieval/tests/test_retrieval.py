import json
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from doclingrag.evaluate import evaluate
from doclingrag.index import Evidence, add_evidence, initialize, open_index, search


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.index_path = (
            self.folder / "test ? #.sqlite"
            if sys.platform != "win32"
            else (self.folder / "test # 中文.sqlite")
        )
        with closing(sqlite3.connect(self.index_path)) as db, db:
            initialize(db)
            add_evidence(
                db,
                [
                    Evidence(
                        "证据/账单.pdf",
                        "第 2 页",
                        (2,),
                        "设备 ZX-052 合同金额 5,000 元",
                    ),
                    Evidence(
                        "历史/账单.pdf",
                        "第 1 页",
                        (1,),
                        "设备 ZX-053 合同金额 50,000 元",
                    ),
                    Evidence("附表.csv", "第 2 条记录", (), "初次验收未通过"),
                ],
            )
        self.db = self.enterContext(open_index(self.index_path))

    def test_excludes_similar_code_and_keeps_raw_text(self):
        result = search(self.db, "ZX-052 合同金额")
        self.assertEqual(len(result.matches), 1)
        self.assertEqual(result.matches[0].text, "设备 ZX-052 合同金额 5,000 元")
        self.assertEqual(result.matches[0].pages, (2,))
        self.assertEqual(
            [item.source for item in search(self.db, "5000 合同金额").matches],
            ["证据/账单.pdf"],
        )
        self.assertEqual(len(search(self.db, "账").matches), 0)
        self.assertEqual(len(search(self.db, "额").matches), 2)

    def test_strict_phrase_source_and_no_result(self):
        self.assertEqual(search(self.db, '"验收通过"').matches, [])
        self.assertEqual(search(self.db, "“验收未通过”").matches[0].source, "附表.csv")
        positives = search(self.db, "合同金额", source="历史/账单.pdf").matches
        self.assertEqual([item.source for item in positives], ["历史/账单.pdf"])
        self.assertEqual(search(self.db, "ZX-054 合同金额").matches, [])
        with self.assertRaises(ValueError):
            search(self.db, '"未闭合')
        with self.assertRaises(sqlite3.OperationalError):
            self.db.execute("DELETE FROM evidence")

    def test_ocr_decimal_in_one_pdf_table_cell_is_searchable(self):
        position = "第 16 页 · #/tables/1 · 表内第 {} 行"
        original = "买入建仓\t0. 875\t126000\t10. 24万"
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db)
            add_evidence(
                db,
                [
                    Evidence("成交.pdf", position.format(4), (16,), original),
                    Evidence("跨列.pdf", position.format(5), (16,), "买入建仓\t0.\t875\t126000"),
                    Evidence("成交.pdf", position.format(6), (16,), "卖出清仓\t0. 220\t126000"),
                    Evidence("成交.csv", "第 2 条记录", (), original),
                ],
            )

            found = search(db, "买入建仓 0.875 126000")
            self.assertEqual([item.position for item in found.candidates], [position.format(4)])
            self.assertEqual([(item.text, item.pages) for item in found.matches], [(original, (16,))])
            self.assertEqual(search(db, "0.876 126000").matches, [])
            self.assertEqual(search(db, "0.8750 126000").matches, [])
            self.assertEqual(search(db, '"0.875"').matches, [])
            self.assertEqual(search(db, '"0. 875"', source="成交.pdf").matches[0].text, original)

    def test_joint_table_entities_and_field_value(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db)
            add_evidence(
                db,
                [
                    Evidence(
                        "库存.csv",
                        "第 2 条记录",
                        (),
                        "AB-20\t东区库\t密封环\t8",
                        "物料编号 库区 物料 可用数量 隔离数量",
                        ("可用数量",),
                    ),
                    Evidence(
                        "库存.csv",
                        "第 3 条记录",
                        (),
                        "AB-21\t西区库\t密封环\t4\t2",
                        "物料编号 库区 物料 可用数量 隔离数量",
                        ("可用数量", "隔离数量"),
                    ),
                    Evidence(
                        "库存.csv",
                        "第 4 条记录",
                        (),
                        "AB-22\t东区库\t钢圈\t9\t1",
                        "物料编号 库区 物料 可用数量 隔离数量",
                        ("可用数量", "隔离数量"),
                    ),
                ],
            )
            self.assertEqual(
                [
                    item.position
                    for item in search(db, "东区库的密封环可用数量是多少").matches
                ],
                ["第 2 条记录"],
            )
            self.assertEqual(search(db, "东区库的密封环隔离数量是多少").matches, [])
            self.assertEqual(search(db, "AB-20 在西区库的可用数量是多少").matches, [])
            self.assertEqual(
                [
                    item.position
                    for item in search(db, "AB-21 在西区库的可用数量是多少").matches
                ],
                ["第 3 条记录"],
            )

    def test_rejects_same_document_without_requested_field(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db)
            add_evidence(
                db,
                [
                    Evidence("配送签收单.pdf", "第 1 页", (1,), "配送签收单"),
                    Evidence("配送签收单.pdf", "第 1 页", (1,), "签收时间：上午九点"),
                ],
            )
            self.assertEqual(search(db, "配送签收单里的车牌号是什么").matches, [])

    def test_requires_requested_payment_stage_even_if_no_candidate_has_it(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db)
            add_evidence(
                db,
                [
                    Evidence(
                        "款项.xlsx",
                        "工作表 付款 · 第 2 行",
                        (),
                        "WL-20\t验收款\t已支付",
                        "合同号 款项阶段 结算状态",
                        ("合同号", "款项阶段", "结算状态"),
                    ),
                    Evidence(
                        "款项.xlsx",
                        "工作表 付款 · 第 3 行",
                        (),
                        "WL-21\t质保金\t暂缓",
                        "合同号 款项阶段 结算状态",
                        ("合同号", "款项阶段", "结算状态"),
                    ),
                ],
            )
            self.assertEqual(search(db, "WL-20 的质保金结算状态是什么").matches, [])
            self.assertEqual(len(search(db, "WL-20 的验收款结算状态是什么").matches), 1)

    def test_distinguishes_action_from_person(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db)
            add_evidence(
                db,
                [
                    Evidence("巡查.pdf", "第 1 页", (1,), "现场处理：更换线缆。"),
                    Evidence("巡查.pdf", "第 1 页", (1,), "现场处理人：韩清。"),
                ],
            )
            self.assertEqual(
                [item.text for item in search(db, "现场作了什么处理").matches],
                ["现场处理：更换线缆。"],
            )

    def _dataset(self, cases):
        path = self.folder / "questions.jsonl"
        path.write_text(
            "\n".join(json.dumps(case, ensure_ascii=False) for case in cases),
            encoding="utf-8",
        )
        return path

    def test_evaluation_uses_real_returned_fragments_and_locations(self):
        positive = {
            "query": "ZX-052 合同金额",
            "relevant": [{"source": "证据/账单.pdf", "page": 2, "quote": "5,000 元"}],
        }
        wrong_page = {
            "query": positive["query"],
            "relevant": [{"source": "证据/账单.pdf", "page": 1, "quote": "5,000 元"}],
        }
        negative = {"query": "ZX-054", "relevant": []}
        result = evaluate(self.db, self._dataset([positive, negative]))
        self.assertTrue(result["passed"])
        self.assertEqual(result["candidate_recall_at_40"], 1)
        result = evaluate(
            self.db, self._dataset([positive] * 19 + [wrong_page, negative])
        )
        self.assertEqual(result["precision"], 0.95)
        self.assertEqual(result["positive_hit_rate"], 0.95)
        self.assertTrue(result["passed"])
        self.assertFalse(evaluate(self.db, self._dataset([positive]))["passed"])

    def test_negative_false_returns_fail_the_gate(self):
        cases = [
            {
                "query": "ZX-052",
                "relevant": [{"source": "证据/账单.pdf", "quote": "ZX-052"}],
            }
        ] * 100
        cases += [{"query": "ZX-053", "relevant": []}]
        result = evaluate(self.db, self._dataset(cases))
        self.assertGreater(result["precision"], 0.95)
        self.assertEqual(result["negative_false_return_rate"], 1)
        self.assertFalse(result["passed"])

    def test_one_false_return_fails_even_at_five_percent(self):
        positive = {
            "query": "ZX-052",
            "relevant": [{"source": "证据/账单.pdf", "quote": "ZX-052"}],
        }
        cases = [positive] * 25 + [{"query": "ZX-053", "relevant": []}]
        cases += [{"query": "ZX-054", "relevant": []}] * 19
        result = evaluate(self.db, self._dataset(cases))
        self.assertGreater(result["precision"], 0.95)
        self.assertEqual(result["positive_hit_rate"], 1)
        self.assertEqual(result["negative_false_return_rate"], 0.05)
        self.assertFalse(result["passed"])

    def test_named_fee_needs_same_fee_attribute_and_requested_scope(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db)
            start = "停车费从车辆驶入后满 30 分钟开始计算。"
            amount = "上门检测费为 1,260 元。"
            scoped = "保修期外，停车费自车辆驶入之时起计费。"
            lines = [
                "整机质保期为 15 个月，自联合验收合格之日起计算。",
                start,
                amount,
                scoped,
                "停车费另行结算，检测费为 160 元。",
                "停车费清单另附培训费为 400 元。",
                "访客停车费为 10 元。",
            ]
            add_evidence(
                db,
                [
                    Evidence("服务合同.pdf", f"第 {i} 页", (i,), line)
                    for i, line in enumerate(lines, 1)
                ],
            )

            def get(query):
                return [item.text for item in search(db, query).matches]

            self.assertEqual(get("保修期的停车费用什么时候开始计算？"), [])
            self.assertEqual(get("保修期外的停车费何时开始计费？"), [scoped])
            self.assertEqual(get("停车费用是多少？"), [])
            self.assertEqual(get("上门检测费何时开始计算？"), [])
            self.assertEqual(get("上门检测费用多少钱？"), [amount])
            self.assertIn(start, get("停车费用什么时候开始计算？"))
            self.assertEqual(get("保修期是从什么时候开始计算？"), [lines[0]])

    def test_evaluation_rejects_part_of_a_number(self):
        result = evaluate(
            self.db,
            self._dataset(
                [
                    {
                        "query": "ZX-053",
                        "relevant": [
                            {"source": "历史/账单.pdf", "page": 1, "quote": "0,000 元"}
                        ],
                    },
                    {"query": "ZX-054", "relevant": []},
                ]
            ),
        )
        self.assertEqual(result["correct_fragments"], 0)
        self.assertFalse(result["passed"])

    def test_cli_outputs_only_evidence_and_source(self):
        from doclingrag.neural import add_vectors, bundled_models

        with closing(sqlite3.connect(self.index_path)) as db, db:
            add_vectors(db, bundled_models()["encoder"])
        command = [
            sys.executable,
            "-B",
            str(Path(__file__).resolve().parents[1] / "run.py"),
            "query",
            "--index",
            str(self.index_path),
        ]
        result = subprocess.run(
            [*command, "ZX-052"], check=True, capture_output=True, encoding="utf-8"
        )
        self.assertEqual(
            result.stdout,
            "设备 ZX-052 合同金额 5,000 元\n出处　证据/账单.pdf · 第 2 页\n",
        )
        result = subprocess.run(
            [*command, "ZX-054"], check=True, capture_output=True, encoding="utf-8"
        )
        self.assertEqual(result.stdout, "")

    def test_cli_verifies_structured_evidence_after_recall(self):
        retrieval = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                str(retrieval / "run.py"),
                "query",
                "--index",
                str(retrieval / "example" / "demo.sqlite"),
                "--json",
            ],
            input=(
                "这笔勘测费究竟是谁汇给霁明中心的？\n"
                "闻颂退给霁明中心的保证金为多少？\n"
            ),
            check=True,
            capture_output=True,
            encoding="utf-8",
        )
        matched, missing = map(json.loads, result.stdout.splitlines())
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["source"], "沙洲勘测案/银行交易流水.xlsx")
        self.assertIn("勘测费\t霁明中心\t6400\t闻颂", matched[0]["text"])
        self.assertEqual(missing, [])
