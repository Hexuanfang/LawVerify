import sqlite3
import unittest
from contextlib import closing

from doclingrag.evidence_v2 import Record
from doclingrag.index import Evidence, add_evidence, initialize, search


class JudgmentFactTests(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.db.row_factory = sqlite3.Row
        initialize(self.db, version=2)

    def add(self, text, title="经审理查明"):
        source = "北川卷/民事判决书.docx"
        add_evidence(
            self.db,
            [(Evidence(source, title, (), text, title), Record(title, title))],
            structured=True,
        )

    def test_narrated_roles_and_receipt_source(self):
        text = "东桥公司向林某收取检测费八百元。"
        self.add(text)
        for q, want in [
            ("谁支付了八百元检测费？", [text]),
            ("谁向林某收取了检测费？", [text]),
            ("谁向周某收取了检测费？", []),
            ("按银行流水，谁支付了八百元检测费？", []),
            ("检测费实际到账的是谁？", []),
        ]:
            with self.subTest(q=q):
                self.assertEqual([x.text for x in search(self.db, q).matches], want)

    def test_intention_is_not_execution(self):
        self.add("东桥公司拟向林某支付检测费八百元。")
        self.assertEqual(search(self.db, "谁向林某支付了检测费？").matches, [])

    def test_aligned_transaction_roles(self):
        paid = "林某并支付了检测费三百元。"
        sent = "森海公司将押金600元汇至被告郑某的账户。"
        self.add(paid)
        self.add(sent)
        for q, want in [
            ("实际支付检测费的是谁？", [paid]),
            ("由谁支付了检测费？", [paid]),
            ("森海公司把600元押金转到了谁的账户？", [sent]),
            ("郑某把600元押金转到了谁的账户？", []),
            ("森海公司把900元押金转到了谁的账户？", []),
            ("森海公司把600元租金转到了谁的账户？", []),
            ("根据银行流水，森海公司把600元押金转到了谁的账户？", []),
        ]:
            with self.subTest(q=q):
                self.assertEqual([m.text for m in search(self.db, q).matches], want)

    def test_masked_amount_and_ambiguous_events(self):
        first = "王某将保证金交给周XX260万元。"
        self.add(first)
        q = "王某将260万元保证金交给谁？"
        self.assertIn(first, [m.text for m in search(self.db, q).candidates])
        self.assertEqual([m.text for m in search(self.db, q).matches], [first])
        self.add("王某将260万元保证金交给李某。")
        self.assertEqual(search(self.db, q).matches, [])

    def test_return_event_needs_its_own_evidence(self):
        self.add("被告人徐某收受货款三万元。")
        self.assertEqual(search(self.db, "被告人徐某是否退还收受的货款？").matches, [])

    def test_ownership_does_not_imply_payment(self):
        self.add("红枫公司将白石公司的检测费汇至郑某的账户。")
        self.assertEqual(
            search(self.db, "白石公司把检测费转到了谁的账户？").matches, []
        )

    def test_masked_amount_keeps_currency_and_identifier_boundaries(self):
        self.add("原告将货款交给郑XX260元。")
        for query in ["原告将260万元货款交给谁？", '原告将260元货款交给谁？ "未出现"']:
            with self.subTest(query=query):
                self.assertEqual(search(self.db, query).candidates, [])

    def test_component_and_aggregate(self):
        self.add("一部手机、一台电脑合计价值六千元。")
        self.assertEqual(search(self.db, "电脑价值多少？").matches, [])
        self.add("电脑价值三千元。")
        self.assertEqual(
            [m.text for m in search(self.db, "电脑价值多少？").matches],
            ["电脑价值三千元。"],
        )

    def test_claim_basis_does_not_create_a_second_insurer(self):
        q = "谁向青禾银行进行了理赔？"
        paid = "海松保险公司依据保证保险合同约定向青禾银行进行了理赔。"
        self.add(paid)
        self.assertEqual([m.text for m in search(self.db, q).matches], [paid])
        self.assertFalse(search(self.db, "谁向紫云银行进行了理赔？").matches)
        self.add("红杉保险公司根据保险合同条款向青禾银行进行了理赔。")
        self.assertFalse(search(self.db, q).matches)

    def test_compensation_amount_and_currency_belong_to_event(self):
        q = "谁代为赔偿被害人罗某的经济损失7500元？"
        text = "被告人林某的亲属代为赔偿被害人罗某的经济损失人民币7500元、被害人王某的经济损失人民币900元。"
        self.add(text)
        self.assertEqual([m.text for m in search(self.db, q).matches], [text])
        self.assertFalse(search(self.db, q.replace("7500", "900")).matches)
        self.assertFalse(search(self.db, q.replace("7500", "500")).matches)
        self.assertFalse(search(self.db, q.replace("罗某", "王某")).matches)
