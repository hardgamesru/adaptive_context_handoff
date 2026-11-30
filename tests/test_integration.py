import copy
import dataclasses
import json
from pathlib import Path
import tempfile
import unittest
from memory import Policy, Config, Query, digest
from ach.state import Repository
from ach.capture import Capture, failures
from ach.checkpoint import freeze, Stopped
from ach.transport import Transport
from ach.dry_run import integrated, config, runtime, FIXED, ack_initial, ack_tool, run
from lifecycle_poc import fixture, BUGGY
from ach.session import Session, SessionLimits


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'pred'
        self.logs = self.root / 'research'
        self.logs.mkdir()
        fixture(self.ws)
        self.pred = integrated(self.ws, self.logs, 'pred')
        self.pred.dispatch('read', 'poc_read_file', {'path': 'intervals.py'})
        self.pred.dispatch('write', 'poc_write_file', {'path': 'intervals.py', 'content': FIXED})
        self.cp = freeze(self.pred, self.logs / 'cp', Stopped('interrupted', True, 0, 0, 0, 'offline_replay'), 'cp', constraints=('No network',))
        self.opened = [self.pred]

    def tearDown(self):
        for b in self.opened:
            b.base.close()
        self.tmp.cleanup()

    def branch(self, name='M1', cfg=None, label=None):
        ws = self.root / (label or name)
        repo = self.cp.clone(ws)
        p = self.cp.policy(name, repo, cfg or config())
        b = integrated(ws, self.logs, label or name, p)
        self.opened.append(b)
        return b, Transport(b)

    def test_capture_actual_read_write_and_sealed(self):
        read, write = self.pred.capture.events
        self.assertEqual(read.text, BUGGY)
        self.assertEqual(read.after_hash, digest(BUGGY.replace('\n', '\r\n').encode()) if __import__('os').name == 'nt' else digest(BUGGY.encode()))
        self.assertEqual(write.after_hash, digest(FIXED.encode()))
        self.assertIn('+    return len(range', write.text)
        with self.assertRaises(RuntimeError):
            self.pred.capture.add('agent_message', 'success', 'future')

    def test_identical_source_store_and_initial_memory(self):
        b, t = self.branch('B4')
        m, mt = self.branch('M1')
        self.assertEqual(b.repository.state(), m.repository.state())
        self.assertIs(b.policy.store, m.policy.store)
        self.assertIs(b.policy.l1, m.policy.l1)
        self.assertEqual(ack_initial(t), ack_initial(mt))

    def test_normal_response_preserved_and_policy_read_triggers(self):
        for name in ('B0', 'B1', 'B2', 'B3', 'B4', 'B5', 'M1', 'A1'):
            b, t = self.branch(name)
            response = b.dispatch('r', 'poc_read_file', {'path': 'intervals.py'})
            self.assertEqual(json.loads(response['contentItems'][0]['text']), {'content': FIXED})
            self.assertTrue(response['success'])
            self.assertEqual(len(response['contentItems']) > 1, name in ('M1', 'A1'))

    def test_write_no_auto_and_freshness_recomputed(self):
        b, t = self.branch()
        before = b.repository.state()
        response = b.dispatch('w', 'poc_write_file', {'path': 'intervals.py', 'content': BUGGY})
        self.assertEqual(len(response['contentItems']), 1)
        self.assertNotEqual(before, b.repository.state())
        self.assertEqual(b.policy.state, b.repository.state())
        self.assertFalse(b.dispatch('r', 'poc_read_file', {'path': 'intervals.py'})['contentItems'][1:])

    def test_A1_no_freshness_filter(self):
        b, t = self.branch('A1')
        b.dispatch('w', 'poc_write_file', {'path': 'intervals.py', 'content': BUGGY})
        r = b.dispatch('r', 'poc_read_file', {'path': 'intervals.py'})
        self.assertIn('NO FRESHNESS CLAIM', r['contentItems'][1]['text'])

    def test_retrieval_capability_no_recursion_and_retry(self):
        b, t = self.branch('B4')
        self.assertIn('retrieve_memory', [x['name'] for x in b.tools()])
        response = b.dispatch('e', 'retrieve_memory', {'query': 'interval', 'path': 'intervals.py'})
        self.assertEqual(len(b.capture.events), 0)
        remaining = b.policy.ledger.remaining
        self.assertEqual(response, b.dispatch('e', 'retrieve_memory', {'query': 'interval', 'path': 'intervals.py'}))
        self.assertEqual(remaining, b.policy.ledger.remaining)
        with self.assertRaises(ValueError):
            b.dispatch('e', 'retrieve_memory', {'query': 'changed'})
        b0, _ = self.branch('B0')
        self.assertNotIn('retrieve_memory', [x['name'] for x in b0.tools()])
        with self.assertRaises(PermissionError):
            b0.dispatch('e', 'retrieve_memory', {'query': 'secret'})

    def test_tool_ack_exact_echo_wrong_thread_and_uncertain(self):
        b, t = self.branch()
        r = b.dispatch('r', 'poc_read_file', {'path': 'intervals.py'})
        t.bind_tool('r', 'thread', 'turn', 'call', 'poc_read_file', r)
        msg = {'method': 'item/completed', 'params': {'threadId': 'other', 'turnId': 'turn', 'item': {
            'id': 'call', 'type': 'dynamicToolCall', 'tool': 'poc_read_file', 'status': 'completed', 'contentItems': r['contentItems']}}}
        t.observe(msg)
        self.assertFalse(b.policy.ledger.delivered)
        msg['params']['threadId'] = 'thread'
        bad = copy.deepcopy(msg); bad['params']['item']['contentItems'] = []
        t.observe(bad)
        self.assertEqual(b.policy.ledger.entries['r'][2], 'uncertain')
        t.observe(msg)
        self.assertEqual(b.policy.ledger.entries['r'][2], 'confirmed')

    def test_initial_rpc_acceptance_is_not_input_echo(self):
        b, t = self.branch('B4')
        content = t.initial('s', 'task', 'thread')
        remaining = b.policy.ledger.remaining
        t.bind_initial('s', 'turn')
        self.assertEqual(b.policy.ledger.entries['s'][2], 'uncertain')
        self.assertEqual(b.policy.ledger.remaining, remaining)
        t.observe({'method': 'item/completed', 'params': {'threadId': 'thread', 'turnId': 'turn',
            'item': {'type': 'userMessage', 'content': content}}})
        self.assertEqual(b.policy.ledger.entries['s'][2], 'confirmed')

    def test_failed_receipt_releases_reservation_and_dedup(self):
        b, t = self.branch()
        r = b.dispatch('r', 'poc_read_file', {'path': 'intervals.py'})
        t.bind_tool('r', 'a', 'b', 'r', 'poc_read_file', r)
        t.mark('r', 'failed', 'test: rejected before transport write')
        self.assertEqual(b.policy.ledger.remaining, config().total_memory_bytes)
        r2 = b.dispatch('r2', 'poc_read_file', {'path': 'intervals.py'})
        ack_tool(t, 'r2', 'poc_read_file', r2)
        self.assertFalse(b.dispatch('r3', 'poc_read_file', {'path': 'intervals.py'})['contentItems'][1:])

    def test_budget_enforcement_full_appended_envelope(self):
        b, t = self.branch(cfg=dataclasses.replace(config(), max_event_memory_bytes=1))
        self.assertEqual(len(b.dispatch('r', 'poc_read_file', {'path': 'intervals.py'})['contentItems']), 1)

    def test_hidden_evaluator_and_cross_branch_paths_denied(self):
        hidden = self.ws / 'hidden_evaluator.py'
        hidden.write_text('PRIVATE GOLD', encoding='utf-8')
        b, t = self.branch()
        self.assertFalse((b.repository.root / hidden.name).exists())
        for p in ('hidden_evaluator.py', str(hidden), '../pred/intervals.py'):
            self.assertFalse(b.dispatch('denied-' + p, 'poc_read_file', {'path': p})['success'])
            with self.assertRaises((ValueError, PermissionError)):
                b.dispatch('query-' + p, 'retrieve_memory', {'query': 'x', 'path': p})
        self.assertNotIn('PRIVATE GOLD', self.cp.store.jsonl())

    def test_public_tests_real_execution_pass_not_trigger(self):
        b, t = self.branch('B5')
        r = b.dispatch('test', 'poc_run_public_tests', {})
        self.assertEqual(json.loads(r['contentItems'][0]['text'])['exitCode'], 0)
        self.assertEqual(len(r['contentItems']), 1)
        self.assertEqual(b.capture.events[-1].outcome, 'pass')

    def test_failure_signatures_and_infra(self):
        text = 'FAIL: test_x (test_public.C.test_x)\nAssertionError: 2 != 3\nRan 1 test in 0.1s\nFAILED (failures=1)\n'
        kind, ids, errors = failures({'exitCode': 1, 'output': text})
        self.assertEqual(kind, 'fail'); self.assertEqual(errors, ('AssertionError',)); self.assertTrue(ids)
        for code, text in ((1, 'DENIED'), (137, text), (1, 'timeout'), (1, 'FAILED (failures=1)'),
                           (1, 'ERROR: _FailedTest\nImportError: bad import\nRan 1 test\nFAILED (errors=1)')):
            self.assertEqual(failures({'exitCode': code, 'output': text})[0], 'infra_error')

    def test_failed_public_test_auto_B5_actual_fixture(self):
        ws = self.root / 'failing-pred';fixture(ws)
        pred = integrated(ws, self.logs, 'failing-pred');self.opened.append(pred)
        normal = pred.dispatch('fail', 'poc_run_public_tests', {})
        self.assertEqual(json.loads(normal['contentItems'][0]['text'])['exitCode'], 1)
        self.assertEqual(pred.capture.events[-1].outcome, 'fail')
        self.assertTrue(pred.capture.events[-1].test_ids)
        self.assertIn('AssertionError', pred.capture.events[-1].error_signatures)
        cp = freeze(pred, self.logs / 'failing-cp', Stopped('interrupted', True, 0, 0, 0, 'offline_replay'), 'fail', constraints=())
        for n in ('B4', 'B5'):
            repo = cp.clone(self.root / ('fail-' + n))
            b = integrated(repo.root, self.logs, 'fail-' + n, cp.policy(n, repo, config()));self.opened.append(b)
            r = b.dispatch('tests', 'poc_run_public_tests', {})
            self.assertEqual(json.loads(r['contentItems'][0]['text'])['exitCode'], 1)
            self.assertEqual(len(r['contentItems']) > 1, n == 'B5')

    def test_client_bridge_send_failure_is_uncertain(self):
        b, t = self.branch()
        class FakeServer:
            def respond(self, *args):
                raise BrokenPipeError('mock send failure')
        request = {'id': 1, 'params': {'threadId': 't', 'turnId': 'u', 'callId': 'c',
                   'tool': 'poc_read_file', 'arguments': {'path': 'intervals.py'}}}
        with self.assertRaises(BrokenPipeError):
            t.send_tool(FakeServer(), request)
        self.assertEqual(next(iter(b.policy.ledger.entries.values()))[2], 'uncertain')
        self.assertLess(b.policy.ledger.remaining, config().total_memory_bytes)

    def test_live_session_disabled_and_rate_failure_prevents_turn(self):
        b, _ = self.branch()
        class FakeServer:
            def __init__(self):self.calls=[]
            def request(self, method, params=None):
                self.calls.append(method)
                if method=='account/read':return {'account':{'type':'chatgpt','planType':'plus'}}
                raise RuntimeError('mock rate RPC unavailable')
        fake = FakeServer()
        with self.assertRaises(PermissionError):Session(fake,'t',b).start('task')
        self.assertFalse(fake.calls)
        with self.assertRaises(RuntimeError):Session(fake,'t',b,allow_live=True).start('task')
        self.assertEqual(fake.calls,['account/read','account/rateLimits/read'])

    def test_protected_tests_and_environment_state(self):
        b, _ = self.branch()
        original = b.repository.state()
        changed = Repository(b.repository.root, b.repository.paths, b.repository.public_paths,
                             dataclasses.replace(runtime(), version='changed-runtime'))
        self.assertNotEqual(original.revision, changed.state().revision)
        (b.repository.root/'test_public.py').write_text('changed',encoding='utf-8')
        with self.assertRaises(RuntimeError):b.repository.state()

    def test_session_action_bound_before_extra_execution(self):
        b, _ = self.branch()
        class Peer:
            def __init__(self):self.methods=[]
            def respond(self,*args):pass
            def request(self,method,params):self.methods.append(method);return {}
        peer=Peer();s=Session(peer,'t',b,limits=SessionLimits(coding_calls=1))
        s.turn_id='u'
        def call(id):return {'id':1,'method':'item/tool/call','params':{'threadId':'t','turnId':'u','callId':id,'tool':'poc_read_file','arguments':{'path':'intervals.py'}}}
        s.handle(call('one'))
        with self.assertRaises(RuntimeError):s.handle(call('two'))
        self.assertEqual(len(b.base.actions),1)
        self.assertEqual(peer.methods,['turn/interrupt'])

    def test_generated_response_schema_shape(self):
        b,_=self.branch()
        response=b.dispatch('r','poc_read_file',{'path':'intervals.py'})
        schema=json.loads((Path(__file__).resolve().parents[1]/'protocol02/DynamicToolCallResponse.json').read_text(encoding='utf-8'))
        self.assertTrue(set(schema['required']) <= response.keys())
        self.assertIs(type(response['success']),bool)
        for item in response['contentItems']:
            self.assertEqual(item['type'],'inputText')
            self.assertIsInstance(item['text'],str)
        choices=schema['definitions']['DynamicToolCallOutputContentItem']['oneOf']
        self.assertTrue(any('inputText' in c['properties']['type'].get('enum',[]) for c in choices))

    def test_exception_preserved_and_no_auto(self):
        b, t = self.branch('B5')
        def timeout(*args, **kwargs):
            raise TimeoutError('synthetic infrastructure timeout')
        b.base.runner.run = timeout
        with self.assertRaises(TimeoutError):
            b.dispatch('test', 'poc_run_public_tests', {})
        self.assertEqual(b.capture.events[-1].outcome, 'infra_error')
        self.assertFalse(b.deliveries)

    def test_messages_sanitization_and_truncation(self):
        cap = Capture('x', self.pred.repository, self.logs / 'message-capture', max_payload_bytes=128)
        self.assertIsNone(cap.agent_item({'type': 'reasoning', 'text': 'PRIVATE REASONING'}))
        event = cap.agent_item({'type': 'agentMessage', 'phase': 'commentary', 'text': 'Emitted statement\nBearer private-secret\n'})
        self.assertNotIn('private-secret', event.text)
        self.assertTrue(event.truncated)
        from memory import extract
        store=extract([event],task_id='x',checkpoint_id='sanitized',barrier=event.event_id,allowed_paths=())
        self.assertTrue(all(r.truncated for r in store.records))

    def test_checkpoint_requires_quiescence_and_clone_integrity(self):
        with self.assertRaises(RuntimeError):
            freeze(self.pred, self.logs / 'bad', Stopped('active', False, 1, 0, 0, 'offline_replay'), 'bad', constraints=())
        (self.cp.directory / 'snapshot/intervals.py').write_text('tamper', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.cp.clone(self.root / 'tampered')

    def test_dry_lifecycle(self):
        result = run(self.root / 'dry-output')
        self.assertEqual(result['model_turns'], 0)
        self.assertTrue(result['same_initial_B4_M1'])
        self.assertTrue(result['all_same_store'])
        self.assertTrue(result['all_same_checkpoint_state'])
        self.assertTrue(all(b['evaluation']['passed'] == 14 for b in result['branches'].values()))
        self.assertFalse(result['branches']['A2']['extra_execution'])
