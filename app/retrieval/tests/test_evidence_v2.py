import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from doclingrag.evidence_v2 import Cell, Record
from doclingrag.index import Evidence, add_evidence, initialize, open_index, search


class EvidenceV2Tests(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.db.row_factory = sqlite3.Row
        initialize(self.db, version=2)
        self.positions = 0

    def add(self, source, title, key, *texts):
        for text in texts:
            self.positions += 1
            evidence = Evidence(
                source, f"第 1 页 · #/texts/{self.positions}", (1,), text, title
            )
            add_evidence(self.db, [(evidence, Record(key, title))], structured=True)

    def hits(self, question, source=None):
        return [
            match.text for match in search(self.db, question, source=source).matches
        ]

    def test_review_uses_device_in_assertion_and_keeps_exact_quotes(self):
        right = "复核结果：北侧水泵运行稳定。"
        self.add("巡检.pdf", "设备巡检", "巡检", right, "复核结果：南侧水泵需检查。")
        self.assertEqual(self.hits("北侧水泵复查后结果怎么样？"), [right])
        self.assertEqual(self.hits("北侧水泵的复核结果如何？“需检查”"), [])
        self.assertEqual(self.hits("冷却水泵的复核结果如何？"), [])

    def test_causal_participant_does_not_override_asserted_owner(self):
        cause = "故障原因：甲舱受乙舱抛落的碎片撞击后破损。"
        self.add("乙舱故障.pdf", "乙舱故障", "维修", cause)
        self.assertEqual(self.hits("甲舱为什么出故障？"), [cause])
        self.assertEqual(self.hits("乙舱的故障原因是什么？"), [])

    def test_observation_joins_only_unique_assertion_in_same_record(self):
        source = "维保记录.pdf"
        symptom = "故障现象：冷凝架间歇晃动。"
        cause = "故障原因：螺丝松脱。"
        self.add(source, "维保记录", "甲", symptom)
        self.add(source, "维保记录", "乙", cause)
        query = "冷凝架晃动的故障原因是什么？"
        self.assertEqual(self.hits(query), [])
        self.add(source, "维保记录", "甲", cause)
        self.assertEqual(self.hits(query), [cause])
        self.add(source, "维保记录", "甲", "故障原因：紧固片缺失。")
        self.assertEqual(self.hits(query), [])

    def test_hop_uses_unique_current_record_and_respects_source_and_phrase(self):
        declaration = "协议编号：QA-796-R。"
        place = "施工地点：试制车间东侧。"
        self.add("交接报告.pdf", "二期交接记录", "甲", declaration, place)
        self.add("交接报告.pdf", "二期交接记录", "乙", "施工地点：车间西侧。")
        self.add(
            "交接附录.pdf", "二期交接附录", "甲", declaration, "施工地点：备料区。"
        )
        query = "QA-796-R 这份协议的施工地点在何处？"
        result = search(self.db, query)
        self.assertEqual([item.text for item in result.matches], [place])
        self.assertIn(result.matches[0], result.candidates)
        self.assertEqual(self.hits(query, source="交接附录.pdf"), [])
        self.assertEqual(self.hits(query + ' "车间西侧"'), [])
        self.add("其他工程.pdf", "工程", "乙", declaration, "施工地点：三号库。")
        self.assertEqual(self.hits(query, source="交接报告.pdf"), [])

    def test_members_of_same_record_must_give_concordant_currency_and_limits(self):
        self.add(
            "参数.pdf",
            "设备参数",
            "甲",
            "欧元兑人民币的汇率待确认。美元兑人民币的汇率为 7.25。",
            "库房湿度下限为 29%。库房湿度上限为 60%。",
        )
        self.assertEqual(self.hits("欧元兑人民币的汇率具体是多少？"), [])
        self.assertEqual(len(self.hits("美元换算成人民币汇率是什么？")), 1)
        self.assertEqual(len(self.hits("库房的湿度最高可以是多少？")), 1)
        self.add("参数.pdf", "设备参数", "乙", "库房湿度上限为 66%。")
        self.assertEqual(self.hits("库房的湿度上限是多少？"), [])

    def test_payment_uses_real_column_offsets_not_other_values_or_remarks(self):
        def row(position, fragments):
            text = "\t".join(value for _, value in fragments)
            offset = 0
            cells = []
            for index, (label, value) in enumerate(fragments):
                cells.append(Cell(index, label, offset, offset + len(value)))
                offset += len(value) + 1
            add_evidence(
                self.db,
                [
                    (
                        Evidence("结算.csv", position, (), text),
                        Record(position, kind="table", cells=tuple(cells)),
                    )
                ],
                structured=True,
            )
            return text

        row(
            "第 2 条记录",
            [("项目编号", "QA-201"), ("款项阶段", "尾款"), ("备注", "已支付")],
        )
        right = row(
            "第 3 条记录",
            [
                ("项目编号", "QA-202"),
                ("款项阶段", "尾款"),
                ("支付状态", "待支付"),
                ("备注", "原项目 QA-201 已支付"),
            ],
        )
        self.assertEqual(self.hits("项目 QA-201 的尾款付了没有？"), [])
        self.assertEqual(self.hits("项目 QA-202 的尾款付了没有？"), [right])

    def test_action_can_use_a_unique_named_event_record(self):
        action = "现场处理：清洁盖板并固定卡扣。"
        self.add("复验报告.pdf", "设备复验报告", "甲", action)
        self.assertEqual(self.hits("复验时的现场处理是什么？"), [action])
        self.assertEqual(self.hits("设备检修员的现场处理是什么？"), [])

    def test_email_stays_with_its_labeled_owner(self):
        address = "联络组的联系邮箱：inbox@example.net。"
        self.add("处理记录.pdf", "设备处理记录", "甲", address, "现场复验人：元行舟。")
        self.assertEqual(self.hits("联络组要用哪个邮箱？"), [address])
        self.assertEqual(self.hits("处理记录的复验人邮箱是什么？"), [])

    def test_project_number_is_an_explicit_record_key(self):
        text = "项目编号：KD-612-P。交货地点：西侧装配库。"
        self.add("工序记录.pdf", "工序记录", "甲", text)
        self.assertEqual(self.hits("KD-612-P 的交货地点在哪里？"), [text])
        self.assertEqual(self.hits("KD-613-P 的交货地点在哪里？"), [])

    def test_record_alias_and_requested_event_keep_their_scope(self):
        source = "分料机维修和复核单.pdf"
        cause = "故障原因：扣件松开。"
        restarted = "复核结果：启动后出料均匀。"
        self.add(source, "分料机维修回执", "甲", cause)
        self.add(
            source, "分料机复核记录", "乙", restarted, "复核结果：停机前仍有抖动。"
        )
        self.assertEqual(self.hits("分料机维修记录中的故障原因是什么？"), [cause])
        self.assertEqual(self.hits("分料机启动后复核结果是什么？"), [restarted])
        self.assertEqual(self.hits("分料机停机后复核结果是什么？"), [])

    def test_reader_accepts_v1_and_v2_files(self):
        with TemporaryDirectory() as directory:
            for version in (1, 2):
                path = Path(directory) / f"v{version}.sqlite"
                with closing(sqlite3.connect(path)) as writer:
                    initialize(writer, version=version)
                    evidence = Evidence(
                        "资料.pdf", "#/texts/0", (), "原文：回水阀编号 QR-700。"
                    )
                    entries = (
                        [evidence] if version == 1 else [(evidence, Record("文档"))]
                    )
                    add_evidence(writer, entries, structured=version == 2)
                    writer.commit()
                with open_index(path) as db:
                    self.assertEqual(search(db, '"QR-700"').matches, [evidence])
