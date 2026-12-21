import json
import unittest
from importlib import import_module
from time import monotonic
from types import SimpleNamespace

from evidence_harness.adapters.qwen import Qwen
from evidence_harness.core.contracts import Document, Evidence
from evidence_harness.runtime.config import Endpoint

rules=import_module('evidence_harness.skills.harness-verify-evidence.scripts.evidence_rules')
relations=import_module('evidence_harness.skills.harness-verify-evidence.scripts.single_slot_relations')
facts=import_module('evidence_harness.skills.harness-verify-evidence.scripts.facts')

STATEMENT='甲公司在调解协议履行完毕后仍未支付拖欠货款'


def reference(text, relation='OPPOSE', prefix=''):
    document=Document('settlement','v1','settlement.txt')
    source=Evidence('e1',document,{},prefix+text)
    ref={'evidence_id':'e1','start':len(prefix),'end':len(prefix)+len(text),'quote':text,'relation':relation,'reason':'固定模型回包'}
    return source,ref


class SettlementCompletionTests(unittest.TestCase):
    def test_explicit_named_payment_obligation_completed_keeps_opposition(self):
        for text in ('甲公司已履行完毕调解协议项下全部货款付款义务。',
                     '甲公司按调解协议约定的全部货款支付义务已履行完毕。',
                     '甲公司已按调解协议付清全部拖欠货款。'):
            with self.subTest(text=text):
                source,ref=reference(text)
                refs,coverage,_,_=rules.check_cited_opposition({'statement':STATEMENT},[ref],'NONE',[],'模型反证',{'e1':source})
                self.assertEqual(refs[0]['relation'],'OPPOSE')
                self.assertEqual(refs[0]['quote'],text)
                self.assertEqual(coverage,'NONE')

    def test_single_slot_context_on_explicit_payment_completion_is_opposition(self):
        quote='甲公司已履行完毕调解协议项下全部货款付款义务。'
        source,_=reference(quote)
        requests=[]
        def transport(endpoint,body,timeout,**kwargs):
            requests.append(body)
            item,=json.loads(body['messages'][-1]['content'])['items']
            claim,=item['claims']; span,=item['evidence'][0]['spans']
            result={'items':[{'fragment_id':item['fragment_id'],'assessments':[{'claim_id':claim['claim_id'],'coverage':'UNCERTAIN',
                'reviewed_evidence_ids':[item['evidence'][0]['evidence_id']],
                'references':[{'span_id':span['span_id'],'relation':'CONTEXT','reason':'模型没有识别履行关系'}],
                'reason':'模型待核','missing':['缺少履行材料']}]}]}
            return {'choices':[{'finish_reason':'stop','message':{'content':json.dumps(result)}}]}
        settings=SimpleNamespace(model=Endpoint('https://example.invalid/chat','UNUSED',10),model_id='qwen3.8-flash',allow_model_transfer=True,timeout=10)
        run=facts._Run(SimpleNamespace(settings=settings,model=Qwen(settings,transport=transport),retrieval=None,clock=monotonic),None,{'track':'litigation','stage':'first_instance'})
        run.fragment=STATEMENT
        run.claims=[{'claim_id':'c1','statement':STATEMENT,'quote':STATEMENT,'start':0,'end':len(STATEMENT),'references':[],
                     'missing':[],'reason':'','verdict':'INDETERMINATE','coverage':None,'assessment_complete':False,'search_status':'NOT_RUN'}]
        self.assertTrue(run.assess([source],'initial_assessment'))
        self.assertEqual(len(requests),1)
        self.assertEqual(run.claims[0]['verdict'],'CONTRADICTED')
        self.assertEqual(run.claims[0]['references'][0]['quote'],quote)
        self.assertIn('同一付款义务',run.claims[0]['reason'])
        self.assertEqual(run.claims[0]['missing'],[])

    def test_no_opposition_from_wrong_party_agreement_object_or_plan(self):
        for text,prefix in (
            ('乙公司已履行完毕调解协议项下全部货款付款义务。',''),
            ('甲公司已履行完毕和解协议项下全部货款付款义务。',''),
            ('甲公司已履行完毕调解协议项下全部工程款付款义务。',''),
            ('甲公司拟履行完毕调解协议项下全部货款付款义务。',''),
            ('甲公司尚未履行完毕调解协议项下全部货款付款义务。',''),
            ('甲公司已履行完毕另一份调解协议项下全部货款付款义务。',''),
            ('甲公司已履行完毕调解协议项下全部货款付款义务。','原告称'),
            ('目前，已全部履行完毕。',''),
            ('甲公司已履行完毕调解协议项下全部解除保全义务。',''),
        ):
            with self.subTest(text=text,prefix=prefix):
                source,ref=reference(text,'CONTEXT',prefix)
                self.assertEqual(relations.check_single_slot_relations(STATEMENT,[ref],{'e1':source}),[ref])

    def test_unverified_extra_agreement_or_time_qualifier_is_not_promoted(self):
        source,ref=reference('甲公司已履行完毕调解协议项下全部货款付款义务。','CONTEXT')
        for statement in ('甲公司在编号A的调解协议履行完毕后仍未支付拖欠货款',
                          '甲公司在另一份调解协议履行完毕后仍未支付拖欠货款',
                          '甲公司在调解协议履行完毕后仍未支付拖欠货款及违约金',
                          '甲公司在调解协议履行完毕后于2024年8月仍未支付拖欠货款'):
            with self.subTest(statement=statement):
                self.assertEqual(relations.check_single_slot_relations(statement,[ref],{'e1':source}),[ref])

    def test_incomplete_or_orphan_completion_does_not_change_model_ref(self):
        source,ref=reference('目前，已全部履行完毕。','CONTEXT')
        self.assertEqual(relations.check_single_slot_relations(STATEMENT,[ref],{'e1':source}),[ref])
