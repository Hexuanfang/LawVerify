import json
import os
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from threading import Thread
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

from evidence_harness.adapters.qwen import Qwen
from evidence_harness.core.contracts import Document, Evidence, HarnessError
from evidence_harness.runtime.config import Endpoint

facts = import_module('evidence_harness.skills.harness-verify-evidence.scripts.facts')


class SingleSlotReassessmentTests(unittest.TestCase):
    def setUp(self):
        self.fragment = '甲公司已实际向乙公司支付货款8万元。'
        self.document = Document('d1', 'v1', 'receipt.txt')
        self.evidence = Evidence('ev1', self.document, {'line': 1}, self.fragment)
        self.statement = self.fragment.rstrip('。')
        self.requests = []
        self.request_bodies = []
        self.behavior = None

    def assessment(self, claim, reviewed, reference):
        return {'claim_id': claim['claim_id'], 'coverage': 'FULL', 'reviewed_evidence_ids': reviewed,
                'references': [{**reference, 'relation': 'SUPPORT', 'reason': '同一付款。'}],
                'reason': '证据记载相同事实。', 'missing': []}

    def transport(self, endpoint, body, timeout):
        self.request_bodies.append(body)
        stage = body['response_format']['json_schema']['name'].removeprefix('evidence_')
        payload = json.loads(body['messages'][-1]['content'])
        self.requests.append((stage, payload))
        if stage == 'split':
            result = {'claims': [{'start': 0, 'end': len(self.statement), 'quote': self.statement,
                                  'statement': self.statement}], 'excluded_spans': [], 'overflow': False}
        elif stage == 'batch_reassess':
            item, = payload['items']
            evidence = item['evidence']
            result = {'items': [{'fragment_id': item['fragment_id'], 'assessments': [
                self.assessment(claim, [source['evidence_id'] for source in evidence],
                                {'span_id': evidence[0]['spans'][0]['span_id']}) for claim in item['claims']]}]}
        else:
            evidence = payload['evidence']
            result = {'assessments': [self.assessment(claim, claim.get('allowed_evidence_ids', [source['evidence_id'] for source in evidence]),
                        {'evidence_id': evidence[0]['evidence_id'], 'start': 0, 'end': len(evidence[0]['text']),
                         'quote': evidence[0]['text']}) for claim in payload['claims']]}
        if self.behavior:
            result = self.behavior(result, stage, payload)
        return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(result)}}]}

    def make_run(self, model_id='qwen3.8-flash', procedure=True):
        settings = SimpleNamespace(model=SimpleNamespace(timeout=30), model_id=model_id, timeout=180,
                                   allow_model_transfer=True, retrieval=SimpleNamespace(timeout=10))
        verifier = SimpleNamespace(settings=settings, model=Qwen(settings, transport=self.transport), retrieval=None, clock=monotonic)
        run = facts._Run(verifier, None, {'track': 'litigation', 'stage': 'first_instance'} if procedure else None)
        run.fragment = self.fragment
        run.case_context = {'case': 'ordinary'}
        run.claims = [{'claim_id': 'c1', 'quote': self.statement, 'statement': self.statement,
                       'start': 0, 'end': len(self.statement), 'references': [], 'missing': [],
                       'reason': '', 'coverage': None, 'verdict': 'INDETERMINATE', 'assessment_complete': False,
                       'search_status': 'NOT_RUN'}]
        return run

    def test_single_network_call_restores_real_anchor_and_context(self):
        run = self.make_run()
        self.assertTrue(run.assess([self.evidence], 'initial_assessment'))
        self.assertEqual(len(self.requests), 1)
        stage, payload = self.requests[0]
        self.assertEqual(stage, 'batch_reassess')
        self.assertEqual(payload['procedure'], run.procedure)
        self.assertEqual(payload['case_context'], run.case_context)
        self.assertEqual(run.claims[0]['verdict'], 'SUPPORTED')
        ref, = run.claims[0]['references']
        self.assertEqual((ref['evidence_id'], ref['document_id'], ref['document_version']), ('ev1', 'd1', 'v1'))
        self.assertEqual(self.evidence.text[ref['start']:ref['end']], ref['quote'])

    def test_actual_http_single_slot_gateway_contract(self):
        requests = []
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append((self.headers.get('X-Ai-Request-Id'), self.headers.get('Authorization'), body))
                item, = json.loads(body['messages'][-1]['content'])['items']
                claim, = item['claims']
                source, = item['evidence']
                reference = {'span_id': source['spans'][0]['span_id']}
                row = test.assessment(claim, [source['evidence_id']], reference)
                payload = {'items': [{'fragment_id': item['fragment_id'], 'assessments': [row]}]}
                raw = json.dumps({'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(payload)}}]}).encode('utf8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                endpoint = Endpoint(f'http://127.0.0.1:{server.server_port}/api/ai/chat/completions', 'LAWVERIFY_CLOUD_TOKEN', 5)
                run = self.make_run()
                run.settings.model = endpoint
                run.model = Qwen(run.settings)
                with patch.dict(os.environ, {'LAWVERIFY_DESKTOP_GATEWAY': '1', 'LAWVERIFY_CLOUD_TOKEN': 'synthetic-test-token'}):
                    self.assertTrue(run.assess([self.evidence], 'initial_assessment'))
                self.assertEqual(run.claims[0]['verdict'], 'SUPPORTED')
                ref, = run.claims[0]['references']
                self.assertEqual(ref['quote'], self.evidence.text)
            finally:
                server.shutdown()
                worker.join(5)
        request_id, auth, body = requests[0]
        self.assertEqual(len(requests), 1)
        self.assertTrue(request_id)
        self.assertEqual(auth, 'Bearer synthetic-test-token')
        self.assertEqual(body['response_format']['json_schema']['name'], 'evidence_batch_reassess')

    def test_single_prompt_uses_direct_semantics_and_existing_schema(self):
        from evidence_harness.adapters.qwen import ASSESS_SEMANTIC_RULES, BATCH_TASKS, SINGLE_REASSESS_TASK
        run = self.make_run()
        self.assertTrue(run.assess([self.evidence], 'initial_assessment'))
        prompt = self.request_bodies[0]['messages'][0]['content']
        payload = self.requests[0][1]
        self.assertIn(ASSESS_SEMANTIC_RULES, prompt)
        self.assertIn('裁判要求履行的命令', prompt)
        self.assertIn('月份已知但日不详', prompt)
        self.assertEqual(payload['items'][0]['evidence'][0]['locator'], self.evidence.locator)
        self.assertEqual(self.request_bodies[0]['response_format']['json_schema']['name'], 'evidence_batch_reassess')
        self.assertEqual(self.request_bodies[0]['temperature'], 0.1)
        run.model.call('batch_reassess', payload, 10)
        multi_prompt = self.request_bodies[1]['messages'][0]['content']
        self.assertTrue(multi_prompt.endswith(BATCH_TASKS['batch_reassess']))
        self.assertNotIn(SINGLE_REASSESS_TASK, multi_prompt)
        self.assertEqual(self.request_bodies[0]['response_format'], self.request_bodies[1]['response_format'])

    def test_malformed_slots_or_refs_do_not_trigger_a_second_call(self):
        def missing(result, _stage, _payload):
            return {'items': []}
        def duplicate(result, _stage, _payload):
            return {'items': result['items'] * 2}
        def wrong_slot(result, _stage, _payload):
            result['items'][0]['fragment_id'] = 'b2'
            return result
        def wrong_reference(result, _stage, _payload):
            result['items'][0]['assessments'][0]['references'][0]['span_id'] = 'b2e1s1'
            return result
        def wrong_review(result, _stage, _payload):
            result['items'][0]['assessments'][0]['reviewed_evidence_ids'] = ['b2e1']
            return result
        for behavior in (missing, duplicate, wrong_slot, wrong_reference, wrong_review):
            with self.subTest(behavior=behavior.__name__):
                self.requests.clear()
                self.behavior = behavior
                run = self.make_run()
                run.assess([self.evidence], 'reassess')
                self.assertEqual([stage for stage, _ in self.requests], ['batch_reassess'])
                self.assertFalse(run.claims[0]['assessment_complete'])
                self.assertTrue(run.issues)
                self.assertEqual(run.claims[0]['verdict'], 'INDETERMINATE')

    def test_retryable_network_error_keeps_single_call_and_pending_state(self):
        def timeout(*_):
            raise HarnessError('TIMEOUT', retryable=True)
        self.behavior = timeout
        run = self.make_run()
        self.assertFalse(run.assess([self.evidence], 'reassess'))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(run.issues, [{'code': 'TIMEOUT', 'stage': 'reassess', 'claim_id': 'c1'}])
        self.assertFalse(run.claims[0]['assessment_complete'])

    def test_scope_and_legacy_and_oversized_tasks_choose_direct_before_sending(self):
        for model_id, procedure, long_fragment, scoped in (
            ('qwen-old', True, False, False), ('qwen3.8-flash', False, False, False),
            ('qwen3.8-flash', True, True, False), ('qwen3.8-flash', True, False, True),
        ):
            with self.subTest(model=model_id, procedure=procedure, oversized=long_fragment, scoped=scoped):
                self.requests.clear()
                run = self.make_run(model_id, procedure)
                if long_fragment:
                    run.fragment += '补充背景。' * 100
                scope = {'c1': ({'ev1': self.evidence}, {'purpose': '确认实际付款'})} if scoped else None
                self.assertTrue(run.assess([self.evidence], 'initial_assessment', scopes=scope))
                self.assertEqual([stage for stage, _ in self.requests], ['assess_requirements' if scoped else 'assess'])
                if scoped:
                    self.assertEqual(self.requests[0][1]['claims'][0]['allowed_evidence_ids'], ['ev1'])

    def test_valid_prior_is_visible_as_span_and_relation_change_preserves_original(self):
        run = self.make_run()
        prior = {**self.evidence.public(), 'start': 3, 'end': 14, 'quote': self.evidence.text[3:14],
                 'relation': 'OPPOSE', 'reason': '已验证的反证。'}
        prior.pop('text')
        run.claims[0]['references'] = [prior]
        def change(result, _stage, payload):
            span_id = payload['items'][0]['prior_references']['c1'][0]['span_id']
            result['items'][0]['assessments'][0]['references'][0]['span_id'] = span_id
            return result
        self.behavior = change
        run.assess([self.evidence], 'reassess')
        self.assertEqual(len(self.requests), 1)
        self.assertIn(prior, run.claims[0]['references'])
        self.assertEqual(run.claims[0]['verdict'], 'INDETERMINATE')

    def test_missing_prior_reference_preflight_keeps_previous_direct_contract(self):
        run = self.make_run()
        prior = {**self.evidence.public(), 'evidence_id': 'missing', 'start': 0, 'end': len(self.evidence.text),
                 'quote': self.evidence.text, 'relation': 'OPPOSE', 'reason': '既有反证。'}
        prior.pop('text')
        run.claims[0]['references'] = [prior]
        run.assess([self.evidence], 'reassess')
        self.assertEqual([stage for stage, _ in self.requests], ['assess'])
        self.assertFalse(run.claims[0]['assessment_complete'])

    def test_unknown_unselected_claim_in_response_is_not_ignored(self):
        run = self.make_run()
        other = {**run.claims[0], 'claim_id': 'c2', 'references': []}
        run.claims.append(other)
        def extra(result, _stage, _payload):
            result['items'][0]['assessments'].append({**result['items'][0]['assessments'][0], 'claim_id': 'c2'})
            return result
        self.behavior = extra
        self.assertFalse(run.assess([self.evidence], 'reassess', claims=run.claims[:1]))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(other['coverage'], None)
        self.assertFalse(run.claims[0]['assessment_complete'])
        self.assertTrue(run.issues)

    def test_full_supplement_flow_keeps_original_call_and_search_budget(self):
        batch = import_module('evidence_harness.skills.harness-verify-evidence.scripts.batch_evidence')
        irrelevant = Evidence('other', Document('d2', 'v1', 'other.txt'), {}, '双方签订购销合同。')
        original_transport = self.transport

        def responsive_transport(endpoint, body, timeout):
            raw = original_transport(endpoint, body, timeout)
            payload = self.requests[-1][1]
            stage = self.requests[-1][0]
            if stage == 'split':
                return raw
            value = json.loads(raw['choices'][0]['message']['content'])
            if stage == 'batch_reassess':
                item = payload['items'][0]
                proof = next((span for source in item['evidence'] for span in source['spans'] if self.statement in span['text']), None)
                rows = value['items'][0]['assessments']
                for row in rows:
                    row.update(coverage='FULL' if proof else 'NONE',
                               references=[{'span_id': proof['span_id'], 'relation': 'SUPPORT', 'reason': '付款原文。'}] if proof else [],
                               missing=[] if proof else ['银行付款记录'])
            else:
                proof = next((source for source in payload['evidence'] if self.statement in source['text']), None)
                for row in value['assessments']:
                    row.update(coverage='FULL' if proof else 'NONE',
                               references=[{'evidence_id': proof['evidence_id'], 'start': 0, 'end': len(proof['text']),
                                            'quote': proof['text'], 'relation': 'SUPPORT', 'reason': '付款原文。'}] if proof else [],
                               missing=[] if proof else ['银行付款记录'])
            raw['choices'][0]['message']['content'] = json.dumps(value)
            return raw

        class Retrieval:
            def __init__(self, evidence):
                self.evidence = evidence
                self.queries = []

            def search(self, query, timeout):
                self.queries.append(query)
                return [self.evidence]

        for initial in ([], [irrelevant]):
            with self.subTest(initial=bool(initial)):
                results = []
                for enabled in (False, True):
                    self.requests.clear()
                    run = self.make_run()
                    run.claims = []
                    run.authority = SimpleNamespace(materials={
                        self.document.document_id: SimpleNamespace(kind='银行回单', document=self.document),
                        irrelevant.document.document_id: SimpleNamespace(kind='合同', document=irrelevant.document),
                    }, procedure_sources={})
                    run.model.transport = responsive_transport
                    retrieval = Retrieval(self.evidence)
                    run.retrieval = retrieval
                    if enabled:
                        answer = run.evaluate(self.fragment, initial)
                    else:
                        with patch.object(batch, 'single_reassessment', return_value=None):
                            answer = run.evaluate(self.fragment, initial)
                    self.assertEqual(answer['claims'][0]['verdict'], 'SUPPORTED')
                    results.append(([stage for stage, _ in self.requests], list(retrieval.queries),
                                    answer['claims'][0]['references'], 2 * len(self.requests)))
                baseline, candidate = results
                self.assertEqual(candidate[0], ['split', *['batch_reassess'] * (len(baseline[0]) - 1)])
                self.assertEqual(candidate[1:], baseline[1:])


if __name__ == '__main__':
    unittest.main()
