import unittest
from importlib import import_module
from evidence_harness.core.contracts import Document, Evidence

guard = import_module('evidence_harness.skills.harness-verify-evidence.scripts.single_slot_relations')


def reference(quote, relation):
    return {'quote': quote, 'relation': relation, 'reason': '模型关系', 'start': 0, 'end': len(quote)}


class SingleSlotRelationTests(unittest.TestCase):
    def test_refund_obligation_is_context_for_actual_refund(self):
        statement = '甲公司已经实际向乙方退还合同款10万元'
        original = reference('最终判决：甲公司向乙方退还合同款10万元。', 'OPPOSE')
        checked, = guard.check_single_slot_relations(statement, [original])
        self.assertEqual(checked['relation'], 'CONTEXT')
        self.assertEqual(checked['quote'], original['quote'])
        self.assertEqual(checked['start'], original['start'])
        self.assertEqual(checked['end'], original['end'])
        self.assertEqual(original['relation'], 'OPPOSE')

    def test_refund_record_must_cover_target_payment_date(self):
        statement = '甲公司已于2025年6月25日实际返还乙方货款500元'
        earlier = reference('2025年5月10日，乙方向甲公司催讨，甲公司一直拖延退款。', 'OPPOSE')
        self.assertEqual(guard.check_single_slot_relations(statement, [earlier])[0]['relation'], 'CONTEXT')
        for text in (
            '截至2025年6月25日，甲公司尚未退款。',
            '2025年6月25日，甲公司拖延退款。',
            '2025年5月10日申请退款，直至2025年6月30日，甲公司均未退款。',
            '2025年5月10日申请退款，至今尚未退款。',
        ):
            with self.subTest(text=text):
                row = reference(text, 'OPPOSE')
                self.assertEqual(guard.check_single_slot_relations(statement, [row]), [row])

    def test_court_result_and_actual_nonperformance_keep_direction(self):
        for statement, quote in (
            ('法院判令甲公司返还500元', '最终判决：驳回乙方退款请求。'),
            ('甲公司实际返还500元', '法院认定甲公司尚未实际退款。'),
            ('甲公司实际返还500元', '法院查明甲公司已实际退还500元。'),
        ):
            row = reference(quote, 'OPPOSE')
            with self.subTest(statement=statement, quote=quote):
                self.assertEqual(guard.check_single_slot_relations(statement, [row]), [row])

    def test_matching_opposition_and_conflicting_support_count(self):
        statement = '李某支付服务费100元共计3笔'
        opposite = reference('李某通过银行分2次支付服务费100元。', 'OPPOSE')
        support = reference('李某支付服务费100元，共计2笔。', 'SUPPORT')
        rows = guard.check_single_slot_relations(statement, [opposite, support])
        self.assertEqual([row['relation'] for row in rows], ['OPPOSE', 'CONTEXT'])
        self.assertEqual(rows[1]['quote'], support['quote'])

    def test_different_transaction_or_true_support_remain_separate(self):
        statement = '李某支付服务费100元共计3笔'
        opposite = reference('李某通过银行分2次支付服务费100元。', 'OPPOSE')
        for quote in ('李某支付服务费100元，共计3笔。', '张某支付服务费100元，共计2笔。',
                      '李某支付服务费90元，共计2笔。', '李某支付服务费100元。',
                      '李某支付住宿费100元，共计2笔。'):
            support = reference(quote, 'SUPPORT')
            with self.subTest(quote=quote):
                self.assertEqual(guard.check_single_slot_relations(statement, [opposite, support]), [opposite, support])
        unsupported = reference('李某支付服务费100元，共计2笔。', 'SUPPORT')
        self.assertEqual(guard.check_single_slot_relations(statement, [unsupported]), [unsupported])

    def test_partial_refund_hint_requires_named_payer_beneficiary_and_payment_context(self):
        statement = '甲公司于2025年6月25日向客户退还部分预付费用'
        anchors = {key: {'quote': value} for key, value in (
            ('event','该公司退还部分客户预付费用后暂停退款。'),
            ('match','客户在甲公司经营的健身房签订会员协议并预付费用。'),
            ('unrelated','甲公司停止经营该健身房。'),
            ('other','客户向乙公司预付费用。'),
            ('assertion','原告称客户向甲公司预付费用。'),
        )}
        self.assertEqual(guard.candidate_semantic_hints(statement, anchors),
                         {'refund_identity_context_candidates':['match']})

    def test_before_settlement_hints_do_not_establish_continuous_coverage(self):
        anchors = {'debt':{'quote':'甲公司未按赔偿协议履行付款义务。'},
                   'settlement':{'quote':'双方经多轮协商达成一揽子和解协议。'},
                   'later':{'quote':'之后法院向甲公司释明拒不履行赔偿义务的后果。'}}
        hints = guard.candidate_semantic_hints('甲公司在达成和解协议前未履行付款义务', anchors)
        self.assertEqual(hints['earlier_nonperformance_candidates'], ['debt'])
        self.assertEqual(hints['settlement_formation_candidates'], ['settlement'])
        self.assertEqual(hints['chronology_bridge_candidates'], ['settlement','later'])
        self.assertEqual(guard.candidate_semantic_hints('甲公司在和解前一直未履行付款义务', anchors), {})

    def award_data(self, statement, quote, reasoning=None, prefix=''):
        def ref(key, text, relation, start=0):
            return {'evidence_id':key, 'quote':text, 'relation':relation, 'reason':'模型关系',
                    'start':start, 'end':start+len(text)}
        sources={'a':Evidence('a',Document('a','v1','a.txt'),{},prefix+quote)}
        refs=[ref('a',quote,'CONTEXT',len(prefix))]
        if reasoning:
            sources['b']=Evidence('b',Document('b','v1','b.txt'),{},reasoning)
            refs.append(ref('b',reasoning,'CONTEXT'))
        claim={'statement':statement,'quote':statement,'references':[]}
        row={'coverage':'NONE','missing':['缺正式裁判'],'reason':'模型待核','reviewed_evidence_ids':list(sources)}
        return claim,row,refs,sources

    def test_exact_court_disposition_restores_full_support_with_real_context(self):
        statement='法院判令被告返还原告预付费用800元'
        quote='依据有关法律规定，判令被告返还原告预付费用800元。'
        reasoning='本案中，原告实际支付800元，被告应将该款项退还原告。'
        inputs=self.award_data(statement,quote,reasoning)
        result=guard.exact_disposition_assessment(*inputs)
        self.assertEqual(result['coverage'],'FULL')
        self.assertEqual(result['missing'],[])
        self.assertEqual(result['references'][0]['quote'],quote)
        self.assertEqual([r['relation'] for r in result['references']],['SUPPORT','CONTEXT'])

    def test_disposition_cannot_upgrade_ambiguous_request_or_wrong_amount(self):
        statement='法院判令被告返还原告预付费用800元'
        reasoning='本案中，原告实际支付800元，被告应将该款项退还原告。'
        quote='依据有关法律规定，判令被告返还原告预付费用800元。'
        for source, context, prefix in (
            (quote,None,''),
            (quote,reasoning,'原告请求：'),
            ('原告请求'+quote,reasoning,''),
            ('法院判令被告返还原告预付费用900元。',reasoning,''),
            (quote,'原告主张被告应退还其800元。',''),
            ('法院认为被告应退还原告800元。',reasoning,''),
            (quote,'本案中，原告支付900元，被告应将该款项退还原告。',''),
        ):
            with self.subTest(source=source,context=context,prefix=prefix):
                self.assertIsNone(guard.exact_disposition_assessment(*self.award_data(statement,source,context,prefix)))

    def test_disposition_cannot_override_existing_opposition_or_extra_claim_limit(self):
        claim,row,refs,by_alias=self.award_data('法院判令被告返还原告800元','法院判令被告返还原告800元。')
        self.assertIsNotNone(guard.exact_disposition_assessment(claim,row,refs,by_alias))
        claim['references']=[{'relation':'OPPOSE'}]
        self.assertIsNone(guard.exact_disposition_assessment(claim,row,refs,by_alias))
        claim['references']=[]
        claim['quote']+='并支付利息'
        self.assertIsNone(guard.exact_disposition_assessment(claim,row,refs,by_alias))


if __name__ == '__main__':
    unittest.main()
