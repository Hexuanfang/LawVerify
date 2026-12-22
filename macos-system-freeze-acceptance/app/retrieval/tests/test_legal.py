import sqlite3
import unittest
from contextlib import closing

from doclingrag.evidence_v2 import Cell, Record
from doclingrag.index import Evidence, add_evidence, initialize, search


class LegalEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.db.row_factory = sqlite3.Row
        initialize(self.db, version=2)

    def add(self, source, section, text, *, cells=()):
        kind = "table" if cells else "prose"
        item = Evidence(source, section, (1,), text, section)
        add_evidence(
            self.db, [(item, Record(section, section, kind, cells))], structured=True
        )

    def hits(self, question, source=None):
        return [
            item.source for item in search(self.db, question, source=source).matches
        ]

    def test_claim_and_disposition_and_proceeding(self):
        claim = "松浦卷/民事起诉状.pdf"
        order = "松浦卷/一审判决书.pdf"
        self.add(claim, "诉请", "原告东林公司请求判令被告西川公司支付工程款四万元。")
        self.add(order, "判决主文", "一、西川公司向东林公司支付工程款二万元。")
        self.add(order, "诉称", "一、西川公司向东林公司支付工程款四万元。")
        q = "法院一审判西川公司给东林公司多少工程款？"
        self.assertEqual(self.hits(q), [order])
        self.assertEqual(self.hits(q, claim), [])
        self.assertEqual(self.hits(q.replace("一审", "二审")), [])
        self.assertEqual(self.hits(q + ' "四万元"'), [])
        self.assertEqual(self.hits("东林公司诉请西川公司支付多少工程款？"), [claim])
        self.add(
            "另一卷/一审判决书.pdf",
            "判决主文",
            "一、西川公司向东林公司支付工程款六万元。",
        )
        self.assertEqual(self.hits(q), [])
        self.assertEqual(self.hits("松浦卷中" + q), [order])

    def test_transfer_validates_cells_and_direction(self):
        parts = ["西川公司", "东林公司", "900", "押金"]
        text = "\t".join(parts)
        start = 0
        cells = []
        for n, (field, part) in enumerate(
            zip(("付款户名", "收款户名", "金额（元）", "用途"), parts)
        ):
            cells.append(Cell(n, field, start, start + len(part)))
            start += len(part) + 1
        source = "银行流水.xlsx"
        self.add(source, "行二", text, cells=tuple(cells))
        self.assertEqual(self.hits("西川公司转给东林公司的押金有多少？"), [source])
        self.assertEqual(self.hits("东林公司转给西川公司的押金有多少？"), [])
        self.assertEqual(self.hits("西川公司退给东林公司的押金有多少？"), [])

    def test_origin_and_speaker(self):
        entry = "证据二：《装运单》。证明目的：货物交接日期。"
        self.add("证据目录.pdf", "目录", entry)
        self.add("庭审笔录.pdf", "笔录", "东林公司对证据二《装运单》的真实性有异议。")
        self.assertEqual(
            self.hits("证据二《装运单》的证明目的是什么？"), ["证据目录.pdf"]
        )
        self.assertEqual(self.hits("法院是否采信了证据二《装运单》的真实性？"), [])
        self.add("民事判决书.pdf", "认证", "本院对证据二《装运单》的真实性予以采信。")
        self.assertEqual(
            self.hits("法院是否采信了证据二《装运单》的真实性？"), ["民事判决书.pdf"]
        )
        self.assertEqual(self.hits("法院是否采信了证据一《装运单》的真实性？"), [])
        self.assertEqual(self.hits("《装运单》原件上经办人是谁？"), [])
        self.add("装运单原件.pdf", "交接", "经办人：郑云。")
        self.assertEqual(self.hits("《装运单》原件上经办人是谁？"), ["装运单原件.pdf"])

    def test_colloquial_roles_with_both_directions_in_one_file(self):
        for position, (payer, payee, value) in enumerate(
            [("青舟", "林岚", "三百元"), ("林岚", "白浦", "四百元")]
        ):
            self.add(
                "银行回单.pdf",
                str(position),
                f"付款人：{payer}。收款人：{payee}。转账金额：{value}。用途：退还押金。",
            )
        cases = [
            ("林岚收到的押金是谁退的？", "0"),
            ("林岚把押金退到了谁的账户？", "1"),
            ("押金是由谁退给林岚的？", "0"),
            ("林岚退的这笔押金，谁收到了？", "1"),
            ("林岚从谁那里收到押金？", "0"),
            ("白浦给林岚退了多少押金？", None),
            ("林岚收到的租金是哪一方汇的？", None),
            ("林岚上周退给谁押金？", None),
        ]
        for q, pos in cases:
            with self.subTest(q=q):
                self.assertEqual(
                    [i.position for i in search(self.db, q).matches],
                    [pos] if pos else [],
                )

    def test_verbal_court_and_witness_relations(self):
        self.add("二审判决书.pdf", "判决主文", "一、白浦向青舟支付租金四千元。")
        self.add("庭审笔录.pdf", "质证意见", "白浦对证据五《交割单》的真实性无异议。")
        self.assertEqual(
            self.hits("按二审的裁判结果，白浦最终要付给青舟多少租金？"),
            ["二审判决书.pdf"],
        )
        self.assertEqual(
            self.hits("按一审的裁判结果，白浦最终要付给青舟多少租金？"), []
        )
        self.assertEqual(self.hits("白浦对《交割单》有异议的是哪方面？"), [])
        self.assertEqual(self.hits("白浦怎么看《交割单》的真实性？"), ["庭审笔录.pdf"])

    def test_role_projection_and_ambiguous_transactions(self):
        from doclingrag.legal_flow import flow_request

        fields = ("陆舟", "石田", "保证金", "退还保证金")
        for q, role in [
            ("保证金由哪一方退给石田", "payer"),
            ("陆舟退还的保证金由谁收到", "recipient"),
            ("石田从陆舟收到多少保证金", "amount"),
        ]:
            with self.subTest(q=q):
                self.assertEqual(flow_request(q, *fields).target, role)
        for recipient in ("石田", "许桥"):
            self.add(
                "银行回单.pdf",
                recipient,
                f"付款人：陆舟。收款人：{recipient}。金额：七千元。附言：退还保证金。",
            )
        self.assertEqual(self.hits("陆舟退还的保证金由谁收到？"), [])
        self.assertEqual(self.hits("石田从谁那里收到保证金？"), ["银行回单.pdf"])

    def test_routing_uses_the_same_role_vocabulary_as_verification(self):
        self.add(
            "银行回单.pdf",
            "交易",
            "付款人：河东社。收款人：方宁。金额：三百元。附言：展位费。",
        )
        self.add("一审判决书.pdf", "判决主文", "一、河东社向方宁支付展位费五百元。")
        for query, expected in [
            ("河东社给方宁的展位费有多少钱？", ["银行回单.pdf"]),
            ("河东社转给方宁的展位费为多少元？", ["银行回单.pdf"]),
            ("方宁从河东社收到的展位费总额是多少？", ["银行回单.pdf"]),
            ("方宁给河东社打了多少展位费？", []),
            ("河东社把展位费打到了哪一位的账户？", ["银行回单.pdf"]),
            ("河东社把展位费打到了哪个单位的账户？", []),
        ]:
            with self.subTest(query=query):
                self.assertEqual(self.hits(query), expected)
