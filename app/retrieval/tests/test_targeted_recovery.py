import sqlite3
import unittest
from contextlib import closing

from doclingrag.index import Evidence, add_evidence, initialize, search


class TargetedRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.db.row_factory = sqlite3.Row
        initialize(self.db)

    def add_document(self, filename, *paragraphs):
        add_evidence(
            self.db,
            [
                Evidence(filename, f"第 1 页 · #/texts/{i}", (1,), text)
                for i, text in enumerate(paragraphs)
            ],
        )

    def hits(self, query, source=None):
        return [item.text for item in search(self.db, query, source=source).matches]

    def test_contact_requires_requested_channel_and_role_in_same_clause(self):
        phone = "护理站值班手机：139 0000 0000。"
        email = "护理站联系邮箱：shift@example.org。"
        self.add_document(
            "联络说明.pdf",
            phone,
            email,
            "护理站值班人：丁女士，化验室手机号：138 0000 0000。",
            "护理站传真：010-55551111。",
        )
        self.assertEqual(self.hits("护理站值班的手机号是多少？"), [phone])
        self.assertEqual(self.hits("护理站的联系邮箱是什么？"), [email])
        self.assertEqual(self.hits("护理站的办公电话是什么？"), [])

    def test_contact_accepts_adjacent_unqualified_number_on_labeled_role_record(self):
        right = "供电值班联系人：沈耘，联系电话：139 0000 4900。"
        self.add_document(
            "值班轮值单.pdf",
            right,
            "供电值班联系人：沈耘，制冷值班联系人：方荷，手机号：139 0000 4901。",
            "供电值班联系人：沈耘。手机号：139 0000 4902。",
        )
        self.assertEqual(self.hits("供电值班联系人的手机号码是多少？"), [right])

    def test_report_fields_require_device_or_report_scope(self):
        right = "复核结果：预净化器持续运转正常。"
        name = "现场复验人：赵启乐。"
        self.add_document("装载站抽查复核记录.pdf", right, name)
        self.add_document(
            "接线箱售后扫描回执.pdf",
            "复核结果：接线箱已恢复正常。",
            "现场复验人：蔡佳佳。",
        )
        self.assertEqual(self.hits("预净化器的复核结果是什么？"), [right])
        self.assertEqual(self.hits("预净化器滤网的复核结果是什么？"), [])
        self.assertEqual(self.hits("这份抽查复核记录的复验人姓名是什么？"), [name])
        self.assertEqual(
            self.hits("接线箱售后回执的复验人是哪位？"), ["现场复验人：蔡佳佳。"]
        )

    def test_fault_symptom_can_anchor_one_cause_on_same_page(self):
        right = "故障原因：液压回路泄漏。"
        self.add_document("设备维护报告.pdf", "故障现象：模架间歇抖动。", right)
        query = "模架抖动的故障原因是什么？"
        self.assertEqual(self.hits(query), [right])
        self.add_document("设备维护报告.pdf", "故障原因：连杆松动。")
        self.assertEqual(self.hits(query), [])

    def test_limit_rejects_observation_opposite_limit_and_other_subject(self):
        right = "冷藏室的温度不得超过 4 °C。"
        self.add_document(
            "冷链说明.pdf",
            "冷藏室记录温度 3 °C。",
            "冷藏室的温度最低为 1 °C。",
            "冷藏室只记录温度，冰柜温度上限为 -10 °C。",
            right,
        )
        self.assertEqual(self.hits("冷藏室的温度最高允许多少？"), [right])

    def test_exchange_requires_requested_direction_and_rate_value(self):
        right = "英镑兑人民币的汇率为 9.15。"
        self.add_document(
            "财务说明.pdf",
            "人民币兑英镑的汇率为 0.109。",
            "英镑兑人民币的汇率待确认，服务费 30 元。",
            right,
        )
        self.assertEqual(self.hits("英镑换算成人民币的汇率是多少？"), [right])
        self.assertEqual(self.hits("美元兑英镑的汇率是多少？"), [])

    def test_operating_condition_requires_action_and_explicit_condition(self):
        right = "The feed pump starts only after the tank is full."
        self.add_document(
            "controls.pdf",
            "The feed pump starts the rinse cycle.",
            "The drain pump starts only after the tank is full.",
            "The feed pump stays off when power is disconnected.",
            right,
        )
        self.assertEqual(self.hits("When does the feed pump start?"), [right])

    def test_fee_start_and_amount_are_distinct_properties(self):
        right = "夜间保管费 21:30 起计费。"
        self.add_document("仓库收费.pdf", "夜间保管费为 45 元。", right)
        self.assertEqual(self.hits("夜间保管费几点起算？"), [right])

    def test_item_and_warehouse_remain_separate_table_anchors(self):
        right = "止回阀\t东山备件库\t12"
        headings = ("品名", "仓库", "可用数量")
        add_evidence(
            self.db,
            [
                Evidence("仓库.csv", "第 2 条记录", (), right, "", headings),
                Evidence(
                    "仓库.csv",
                    "第 3 条记录",
                    (),
                    "止回阀\t西山备件库\t23",
                    "",
                    headings,
                ),
                Evidence(
                    "仓库.csv",
                    "第 4 条记录",
                    (),
                    "电动阀\t东山备件库\t34",
                    "",
                    headings,
                ),
            ],
        )
        self.assertEqual(self.hits("止回阀在东山备件库的可用数量是多少？"), [right])

    def test_location_requires_unique_primary_contract(self):
        question = "合同编号 GX-128-A 的施工地点在哪里？"
        self.add_document(
            "文件甲.pdf", "二期合同", "合同编号：GX-128-A。", "施工地点为东库。"
        )
        self.add_document(
            "文件乙.pdf", "二期补充通知", "原合同编号：GX-128-A。", "施工地点为西库。"
        )
        self.assertEqual(self.hits(question), ["施工地点为东库。"])
        self.assertEqual(self.hits(question, source="文件乙.pdf"), [])
        self.assertEqual(self.hits("GX-128-B 的施工地点在哪里？"), [])
        self.assertEqual(self.hits("GX-128-A 的施工地点和签字日期在哪里？"), [])
        self.add_document(
            "文件丙.pdf", "三期合同", "合同编号：GX-128-A。", "施工地点为三号库。"
        )
        self.assertEqual(self.hits(question), [])

    def test_location_does_not_treat_attachment_reference_as_address(self):
        self.add_document(
            "合同.pdf", "二期合同", "合同编号：GX-128-A。", "施工地点：见附件。"
        )
        self.assertEqual(self.hits("GX-128-A 的施工地点在哪里？"), [])

    def test_location_uses_unique_declared_number_even_with_noncontract_title(self):
        query = "PN-531-V 的施工地点是哪里？"
        place = "施工地点：预制车间二期。"
        self.add_document(
            "交接纪要.pdf", "试制设备交接纪要", "协议号：PN-531-V。", place
        )
        self.add_document(
            "毗邻项目附件.pdf", "合同附件", "合同编号：PN-531-V。", "施工地点：四区。"
        )
        self.assertEqual(self.hits(query), [place])
        self.add_document("交接纪要.pdf", "合同编号：PN-532-V。")
        self.assertEqual(self.hits(query), [])

    def test_warranty_requires_start_condition_and_abstains_if_ambiguous(self):
        query = "保修期是从什么时候开始计算？"
        self.add_document(
            "维修.pdf", "维修回执", "维修响应时限为 4 小时。", "保修期为 18 个月。"
        )
        self.assertEqual(self.hits(query), [])
        self.add_document(
            "合同.pdf", "设备采购合同", "保修期为 24 个月，自签收完成之日起计算。"
        )
        self.assertEqual(self.hits(query), ["保修期为 24 个月，自签收完成之日起计算。"])
        self.add_document("合同乙.pdf", "设备租赁合同", "保修期自调试完成之日起计算。")
        self.assertEqual(self.hits(query), [])

    def test_schedule_dates_must_belong_to_one_project_and_one_revision(self):
        query = "联调原来哪天，现在改到哪天了？"
        self.add_document(
            "合同.pdf", "松溪设备合同", "联调日期原定为 2027 年 3 月 1 日。"
        )
        self.add_document(
            "外部通知.pdf", "石梁设备补充通知", "联调日期改为 2027 年 3 月 4 日。"
        )
        self.assertEqual(self.hits(query), [])
        self.add_document(
            "松溪通知.pdf", "松溪设备补充通知", "联调日期调整为 2027 年 3 月 6 日。"
        )
        self.assertEqual(self.hits(query), [])

    def test_schedule_returns_verified_pair_and_rejects_second_revision(self):
        query = "联调原来哪天，现在改到哪天了？"
        old = "联调日期原定为 2027 年 3 月 1 日。"
        new = "联调日期调整为 2027 年 3 月 6 日。"
        self.add_document("合同.pdf", "松溪设备合同", old)
        self.add_document("通知一.pdf", "松溪设备补充通知", new)
        self.assertEqual(self.hits(query), [old, new])
        self.assertEqual(self.hits(query, source="通知一.pdf"), [])
        self.add_document(
            "通知二.pdf", "松溪设备变更单", "联调日期改为 2027 年 3 月 9 日。"
        )
        self.assertEqual(self.hits(query), [])

    def test_material_uses_column_position_and_requires_nonempty_name(self):
        source = "物料.csv"
        fields = ("备注", "物料名称", "物料编号")
        header = "\t".join(fields)
        text = "替代号 GX-701\t止回阀\tGX-702"
        add_evidence(
            self.db,
            [
                Evidence(source, "第 1 条记录", (), header, header, ()),
                Evidence(source, "第 2 条记录", (), text, header, fields),
                Evidence(
                    source,
                    "第 3 条记录",
                    (),
                    "待补充\t\tGX-703",
                    header,
                    ("备注", "物料编号"),
                ),
            ],
        )
        self.assertEqual(self.hits("GX-702 对应的物料名称是什么？"), [text])
        self.assertEqual(self.hits("GX-701 对应的物料名称是什么？"), [])
        self.assertEqual(self.hits("GX-703 是什么物料？"), [])
        add_evidence(
            self.db,
            [
                Evidence(
                    source, "第 4 条记录", (), "已更新\t电动阀\tGX-702", header, fields
                )
            ],
        )
        self.assertEqual(self.hits("GX-702 对应的物料名称是什么？"), [])
