import sqlite3
import unittest
from contextlib import closing

from doclingrag.evidence_v2 import Record
from doclingrag.index import Evidence, add_evidence, initialize, search


class TransactionFactsTests(unittest.TestCase):
    def run_query(self, question, paragraphs):
        source = "样本/民事判决书.docx"
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db, version=2)
            for i, text in enumerate(paragraphs):
                title = "经审理查明"
                item = Evidence(source, f"#/texts/{i}", (), text, title)
                add_evidence(db, [(item, Record(title, title))], structured=True)
            return [x.text for x in search(db, question).matches]

    def test_instruction_and_actual_transfer(self):
        q = "原告将款项划入何人的账户？"
        fact = "原告按李某的指示将现金8000元划入案外人郑某的账户。"
        self.assertEqual(self.run_query(q, [fact]), [fact])
        for text in [
            "原告指示李某将现金8000元划入案外人郑某的账户。",
            fact.replace("按李某", "拟按李某"),
            fact.replace("原告", "被告"),
            fact.replace("。", "，但实际未转账。"),
            "原告诉称：" + fact,
        ]:
            with self.subTest(text=text):
                self.assertEqual(self.run_query(q, [text]), [])
        self.assertEqual(self.run_query(q, [fact, fact.replace("郑某", "余某")]), [])

    def test_receipt_corroborates_split_loan(self):
        q = "原告借给被告的贷款转入了谁的账户？"
        fact = "被告向原告借款30000元，原告于当日向被告支付现金5000元，并委托案外人林某向被告指定的案外人陈某的账户转账25000元，被告向原告出具借条一份：今借到人民币叁万元整￥30000元。"
        self.assertEqual(self.run_query(q, [fact]), [fact])
        for text in [
            fact.split("，被告向原告出具")[0],
            fact.replace("25000", "29000"),
            fact.replace("￥30000", "￥20000"),
            fact.replace("并委托", "准备委托"),
            fact.replace("被告向原告出具", "但转账失败，被告向原告出具"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(self.run_query(q, [text]), [])

    def test_fee_subject_and_component(self):
        q = "谁支付了设备的维修费？"
        fact = "原告就设备前往服务站检修，共支付维修费1800元。"
        self.assertEqual(self.run_query(q, [fact]), [fact])
        for text in [
            fact.replace("设备", "车辆"),
            fact.replace("维修费", "运费"),
            fact.replace("共支付", "拟支付"),
            fact.replace("，", "。另一人随后提出报价，"),
            fact.replace("原告就", "原告要求被告就"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(self.run_query(q, [text]), [])

    def test_source_scoped_victim(self):
        q = "谁赔偿苏某的经济损失？"
        event = "案发后，被告人雷某向公安机关投案，其近亲属积极赔偿被害方的经济损失，取得了被害人的谅解。"
        self.assertEqual(self.run_query(q, ["被害人苏某在现场受伤。", event]), [event])
        for note in ["被害人林某在现场受伤。", "被害人苏某、林某在现场受伤。"]:
            self.assertEqual(self.run_query(q, [note, event]), [])

    def test_partial_payment_and_owner(self):
        q = "保证金中8万元汇至谁的账户？"
        fact = "关于20万元保证金中8万元汇至林某账户的时间，双方均认可银行回执。"
        self.assertEqual(self.run_query(q, [fact]), [fact])
        for text in [
            fact.replace("8万", "9万"),
            fact.replace("保证金", "货款"),
            fact.replace("汇至", "拟汇至"),
        ]:
            self.assertEqual(self.run_query(q, [text]), [])

    def test_recovered_property_must_cover_each_item(self):
        q = "追回的电脑及现金由公安局发还给了谁？"
        text = "追回的笔记本电脑及800元现金已由甲市公安局于2024年8月1日发还给星海银行。"
        self.assertEqual(self.run_query(q, [text]), [text])
        for wrong in [
            text.replace("800元现金", "支票"),
            text.replace("已由", "拟由"),
            text.replace("公安局", "法院"),
        ]:
            self.assertEqual(self.run_query(q, [wrong]), [])

    def test_separate_equal_loan_amounts_and_overlapping_dates(self):
        query = "被告人周某向谁发放12万元贷款？"
        first = "被告人周某于2020年3月2日至9日间，向郑某发放贷款共计12万元。"
        second = "被告人周某于2021年6月5日至20日间，向钱某发放贷款共计12万元。"
        self.assertCountEqual(self.run_query(query, [first, second]), [first, second])
        overlapping = second.replace("2021年6月5日至20日", "2020年3月5日至20日")
        self.assertEqual(self.run_query(query, [first, overlapping]), [])
        self.assertEqual(self.run_query(query, [first, second.replace("12万", "13万")]), [first])

    def test_credit_to_original_account_and_specific_funds(self):
        query = "贷款是发放在谁的账户？"
        funded = "当天，28万元贷款打入林某银行卡中，林某随后将28万元转入他人的账户。"
        self.assertEqual(self.run_query(query, [funded]), [funded])
        self.assertEqual(self.run_query(query, [funded.replace("打入", "拟打入")]), [])
        self.assertEqual(self.run_query(query, [funded.replace("贷款", "押金")]), [])

        query = "15万专项资金被转到何人账户上？"
        context = "领导决定将15万元专项资金转到私人账户再收回。"
        funded = "张某安排工作人员将15万元转到供应商经理周某2个人账户。"
        self.assertEqual(self.run_query(query, [context, funded]), [funded])
        self.assertEqual(self.run_query(query, [context, funded.replace("15万", "16万")]), [])
        self.assertEqual(self.run_query(query, [context.replace("专项资金", "货款"), funded]), [])
        self.assertEqual(self.run_query(query, [context, "另有一笔货款需要结算。" + funded]), [])
        self.assertEqual(self.run_query(query, [context, "会议记录归档。", funded]), [])

    def test_joint_advance_and_joint_receipt_are_single_events(self):
        query = "谁垫付了婚宴所花的费用？"
        advanced = "婚宴礼金扣除支出（周某、李某因婚宴垫付的部分，已经还清）后尚有余款。"
        self.assertEqual(self.run_query(query, [advanced]), [advanced])
        self.assertEqual(self.run_query(query, [advanced.replace("因婚宴", "因订婚")]), [])

        query = "唐某去世后由谁收取租金？"
        collected = "唐某亡故之前的租金，由其个人收取，唐某亡故之后的租金，由林某、梁某共同收取。"
        self.assertEqual(self.run_query(query, [collected]), [collected])
        self.assertEqual(self.run_query(query, [collected.replace("亡故之后", "亡故之前")]), [])
        self.assertEqual(self.run_query(query, [collected.replace("共同收取", "拟共同收取")]), [])
        self.assertEqual(self.run_query(query, [collected.replace("共同收取", "共同收取押金")]), [])

    def test_funding_compensation_and_distribution_keep_the_right_roles(self):
        cases = (
            (
                "游戏厅的出资人是谁？",
                "经审理查明，孙某出资，以马某名义租下房屋，购置设备，伙同毕某开设游戏厅。",
                "游戏厅", "商店",
            ),
            (
                "谁对被害人的损失进行了赔偿？",
                "经法院调解，刘某与受害人达成赔偿协议，刘某赔偿了吴某、陆某经济损失。",
                "刘某赔偿", "赵某赔偿",
            ),
            (
                "以报销工资的名义将保管费16.8万元中的13.5万分给了谁？",
                "以报销工资的名义将保管费16.8万元中的13.5万元集体私分给单位职工，其中刘某分得2万元。",
                "13.5万元", "13.6万元",
            ),
        )
        for query, fact, old, new in cases:
            with self.subTest(query=query):
                self.assertEqual(self.run_query(query, [fact]), [fact])
                self.assertEqual(self.run_query(query, [fact.replace(old, new)]), [])
                self.assertEqual(self.run_query(query, ["原告诉称：" + fact.removeprefix("经审理查明，")]), [])

    def test_registration_resolves_local_pronoun_and_quoted_company(self):
        query = "谁出资200万元为田某注册了由其任法定代表人的“桥远公司”？"
        fact = "被告人田某通过孙某办理手续，在交付代办费用后，由孙某出资200万元为其注册了由其任法定代表人的“桥远公司”。"
        self.assertEqual(self.run_query(query, [fact]), [fact])
        self.assertEqual(self.run_query(query, [fact.replace("田某", "秦某")]), [])
        other_company = fact.replace("桥远公司", "无关公司") + "桥远公司是另一家企业。"
        self.assertEqual(self.run_query(query, [other_company]), [])
