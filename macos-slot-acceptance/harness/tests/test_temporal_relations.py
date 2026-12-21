import unittest
from importlib import import_module
from evidence_harness.core.contracts import Document, Evidence

rules = import_module('evidence_harness.skills.harness-verify-evidence.scripts.evidence_rules')
slot = import_module('evidence_harness.skills.harness-verify-evidence.scripts.single_slot_relations')


def ref(source, quote, relation):
    start = source.text.index(quote)
    return {**source.public(), 'quote': quote, 'start': start, 'end': start + len(quote),
            'relation': relation, 'reason': '固定模型回包'}


class TemporalRelationTests(unittest.TestCase):
    def check(self, statement, text, quote=None, coverage='PARTIAL'):
        source = Evidence('e', Document('doc', 'v1', 'doc.txt'), {}, text)
        return rules.check_cited_support({'statement': statement}, [ref(source, quote or text, 'SUPPORT')],
                                         coverage, ['核对原始日期'], '固定模型回包', {'e': source})

    def test_same_event_with_only_month_precision_retains_partial(self):
        statement = '林女士于2024年6月17日签署借款合同'
        quote = '林女士于2024年6月签署借款合同，双方约定年利率为5%。'
        for coverage in ('PARTIAL', 'FULL'):
            with self.subTest(coverage=coverage):
                refs, actual, missing, _ = self.check(statement, quote, coverage=coverage)
                self.assertEqual(actual, 'PARTIAL')
                self.assertEqual(refs[0]['relation'], 'SUPPORT')
                self.assertEqual(refs[0]['quote'], quote)
                self.assertTrue(missing)

    def test_month_precision_does_not_establish_mismatches_or_attributed_facts(self):
        statement = '林女士于2024年6月17日签署借款合同'
        for text, quote in (
            ('林女士于2024年7月签署借款合同。', None),
            ('林女士于2024年6月18日签署借款合同。', None),
            ('吴女士于2024年6月签署借款合同。', None),
            ('林女士于2024年6月签署租赁合同。', None),
            ('林女士于2024年6月拟签署借款合同。', None),
            ('原告称林女士于2024年6月签署借款合同。', '林女士于2024年6月签署借款合同。'),
            ('林女士于2024年6月签署借款合同的主张没有证据。', None),
            ('林女士于2024年6月签署借款合同，但实际上并未签署。', None),
            ('林女士于2024年6月签署借款合同，实际签署日是2024年7月4日。', None),
        ):
            with self.subTest(text=text):
                refs, coverage, _, _ = self.check(statement, text, quote)
                self.assertNotEqual(coverage, 'FULL')
                self.assertNotEqual(refs[0]['relation'], 'SUPPORT')

    def test_completed_agreement_must_be_bound_to_actual_obligation(self):
        statement = '甲公司在调解协议履行完毕后仍未支付拖欠货款'
        confirmation = '目前，已全部履行完毕。'
        agreement = '双方达成调解协议：甲公司分三期支付拖欠货款。'
        source = Evidence('e', Document('doc', 'v1', 'doc.txt'), {}, agreement + confirmation)
        completion = ref(source, confirmation, 'OPPOSE')
        result, = rules.check_cited_opposition({'statement': statement}, [completion], 'NONE', [], '固定模型回包', {'e': source})[:1]
        self.assertEqual(result[0]['relation'], 'OPPOSE')
        self.assertEqual(result[0]['quote'], agreement+confirmation)
        other = Evidence('different', Document('other', 'v1', 'other.txt'), {}, confirmation)
        background = Evidence('background', Document('background', 'v1', 'background.txt'), {}, agreement)
        refs = [ref(other, confirmation, 'OPPOSE'), ref(background, agreement, 'CONTEXT')]
        result, coverage, _, _ = rules.check_cited_opposition({'statement': statement}, refs, 'NONE', [], '固定模型回包', {'different': other, 'background': background})
        self.assertEqual(coverage, 'UNCERTAIN')
        self.assertTrue(all(item['relation'] == 'CONTEXT' for item in result))

    def test_first_refund_hints_select_named_obligation(self):
        statement = '甲公司于2024年6月17日支付首期退款'
        anchors = {name: {'quote': quote} for name, quote in (
            ('order', '法院判决甲公司返还乙公司全部货款10000元。'),
            ('receipt', '首笔款项汇入乙公司账户。'),
            ('other', '法院判决丙公司返还乙公司全部货款10000元。'),
            ('assertion', '原告称法院判决甲公司返还乙公司货款。'),
            ('plan', '甲公司表示希望退还货款。'),
        )}
        hints = slot.candidate_semantic_hints(statement, anchors)
        self.assertEqual(hints['first_refund_obligation_candidates'], ['order'])
        self.assertEqual(slot.candidate_semantic_hints('甲公司已经全部退款', anchors), {})
