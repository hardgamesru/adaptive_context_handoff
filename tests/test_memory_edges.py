import dataclasses
import unittest
from memory import *
from memory.budget import block
from memory.policies import render
from memory.extract import chunks
from memory.demo import fixture


class EdgeTests(unittest.TestCase):
    def setUp(self):
        self.store, self.l1, self.state = fixture()
        self.config = Config(9000, 3000, 2500, 3, 1024, 9000)

    def policy(self, name='M1', records=None, config=None):
        store = self.store if records is None else Store('synthetic', 'demo-checkpoint', tuple(records))
        return Policy(name, store, self.l1, self.state, config or self.config, task_id='synthetic', checkpoint_id='demo-checkpoint')

    def test_exact_utf8_wrapper_boundary(self):
        r = dataclasses.replace(self.store.records[0], content='Unicode я🙂', dependencies=())
        exact = len(block({'records': [render(r, self.state)]}).encode())
        config = dataclasses.replace(self.config, total_memory_bytes=exact, max_event_memory_bytes=exact)
        p = self.policy(records=[r], config=config)
        d = p.request('x', 'explicit', Query(record_id=r.id))
        self.assertEqual(d.memory_bytes, exact)
        self.assertEqual(p.ledger.remaining, 0)
        p.ledger.acknowledge('x')
        self.assertEqual(p.request('again', 'explicit', Query(record_id=r.id)).control_status, 'BUDGET_EXHAUSTED')
        p = self.policy(records=[r], config=dataclasses.replace(config, total_memory_bytes=exact-1))
        self.assertEqual(p.request('x', 'explicit', Query(record_id=r.id)).payload, '')

    def test_oversize_skipped_not_truncated(self):
        base = self.store.records[0]
        records = [dataclasses.replace(base, id='m000001', content='needle '*3000, dependencies=()),
                   dataclasses.replace(base, id='m000002', content='needle я🙂', dependencies=())]
        d = self.policy(records=records).request('x', 'explicit', Query('needle'))
        self.assertEqual(d.record_ids, ('m000002',))
        self.assertIn('я🙂', d.payload)

    def test_stable_rank_tie_breaks(self):
        base = self.store.records[0]
        records = [dataclasses.replace(base, id=id, content='needle', dependencies=(), sequence=seq)
                   for id, seq in [('m000003', 1), ('m000002', 2), ('m000001', 2)]]
        ranked = self.policy(records=records)._rank(Query('needle'), 'explicit')
        # Same-sized IDs, identical lexical statistics/validity; sequence then ID.
        self.assertEqual([r[2] for r in ranked], ['m000001', 'm000002', 'm000003'])

    def test_distinct_revisions_and_deleted_dependencies(self):
        events = [Event(1, 'synthetic', 'read_file', 'success', 'same', 'auth.py', after_hash=digest(b'a')),
                  Event(2, 'synthetic', 'read_file', 'success', 'same', 'auth.py', after_hash=digest(b'b'))]
        store = extract(events, task_id='synthetic', checkpoint_id='demo-checkpoint', barrier=2, allowed_paths=('auth.py',))
        reads = [r for r in store.records if r.kind == 'file_observation']
        self.assertEqual(len(reads), 2)
        self.assertNotEqual(reads[0].dependencies, reads[1].dependencies)
        self.assertEqual(validity(reads[0], State((), 'runtime', 'tests')), 'stale')

    def test_empty_store_and_no_relevant_record(self):
        p = self.policy(records=[])
        self.assertFalse(p.request('x', 'explicit', Query('anything')).payload)
        self.assertFalse(self.policy().request('x', 'explicit', Query('totallyunseen')).payload)

    def test_static_same_total_and_initial_L1(self):
        q = Query('auth validate', files=('auth.py',))
        static, dynamic = self.policy('B3'), self.policy('M1')
        a = static.request('start', 'initial', q)
        b = dynamic.request('start', 'initial', q)
        self.assertTrue(a.payload.startswith(b.payload))
        self.assertEqual(static.ledger.total, dynamic.ledger.total)
        self.assertLessEqual(a.memory_bytes, static.ledger.total)
        self.assertGreaterEqual(a.memory_bytes, b.memory_bytes)
        with self.assertRaises(ValueError):
            dynamic.request('new-start', 'initial', q)

    def test_B4_M1_same_explicit_ranking(self):
        q = Query('auth validate', files=('auth.py',))
        a = self.policy('B4').request('x', 'explicit', q)
        b = self.policy('M1').request('x', 'explicit', q)
        self.assertEqual(a.payload, b.payload)
        self.assertEqual(a.record_ids, b.record_ids)

    def test_unknown_agent_explicit_not_auto(self):
        r = next(r for r in self.store.records if r.kind == 'agent_statement')
        p = self.policy(records=[dataclasses.replace(r, files=('auth.py',))])
        self.assertFalse(p.on_tool_completed('a', ToolEvent('read_file', 'success', Query('Hypothesis', files=('auth.py',)))).payload)
        self.assertIn('UNKNOWN', p.request('e', 'explicit', Query(record_id=r.id)).payload)

    def test_chunks_and_truncation(self):
        pieces = list(chunks('я🙂\n'*30, 20))
        self.assertTrue(all(len(s.encode()) <= 20 for s, _ in pieces))
        self.assertEqual(''.join(s for s, _ in pieces), 'я🙂\n'*30)
        self.assertTrue(list(chunks('long'*100, 30))[0][1])
        event = Event(1, 'synthetic', 'read_file', 'success', 'x\n'*100, 'auth.py')
        store = extract([event], task_id='synthetic', checkpoint_id='x', barrier=1, allowed_paths=('auth.py',), chunk_bytes=20)
        self.assertEqual(sum(r.kind == 'file_observation' for r in store.records), 1)
        self.assertTrue(store.records[0].truncated)
        self.assertGreater(sum(r.kind == 'history' for r in store.records), 1)

    def test_duplicate_current_payload_excluded(self):
        r = next(r for r in self.store.records if r.kind == 'modification')
        p = self.policy(records=[r])
        e = ToolEvent('read_file', 'success', Query('auth', files=('auth.py',)), payload=r.content)
        self.assertFalse(p.on_tool_completed('x', e).payload)

    def test_no_freshness_ablation_and_failure_trigger(self):
        r = next(r for r in self.store.records if r.kind == 'test_result')
        q = Query('test_expired TokenExpiredError', test_ids=('test_expired',), failure_text='test_expired TokenExpiredError')
        event = ToolEvent('public_tests', 'fail', q)
        self.assertFalse(self.policy('B5', records=[r]).on_tool_completed('x', event).payload)
        p = self.policy('A1', records=[r])
        self.assertTrue(p.on_tool_completed('x', event).payload)
        self.assertTrue(all(row.get('V', .5) == .5 for row in p.audit))

    def test_invalid_configs_and_queries(self):
        for field in ('total_memory_bytes', 'max_record_bytes', 'record_scale_bytes'):
            with self.assertRaises(ValueError):
                dataclasses.replace(self.config, **{field: 0})
        with self.assertRaises(ValueError):
            self.policy().request('x', 'explicit', Query())
        with self.assertRaises(ValueError):
            self.policy().request('x', 'explicit', Query('a'*2000))
        with self.assertRaises(ValueError):
            Event(1, 'synthetic', 'read_file', 'pass', file='auth.py')

    def test_reference_cap_separate_from_structured_cap(self):
        p = self.policy('B1', config=dataclasses.replace(self.config, total_memory_bytes=10))
        self.assertTrue(p.request('s', 'initial').payload)
        self.assertEqual(p.ledger.total, self.config.reference_cap_bytes)

    def test_tiny_chunk_cap_and_current_state_duplicate(self):
        self.assertTrue(all(len(s.encode()) <= 1 for s, _ in chunks('🙂'*10, 1)))
        r = next(r for r in self.store.records if r.kind == 'file_observation')
        r = dataclasses.replace(r, dependencies=(('auth.py', dict(self.state.manifest)['auth.py']),))
        p = self.policy(records=[r])
        event = ToolEvent('read_file', 'success', Query('validate', files=('auth.py',)), dependencies=r.dependencies)
        self.assertFalse(p.on_tool_completed('x', event).payload)

    def test_persisted_store_roundtrip_and_cross_task(self):
        restored = Store.from_jsonl(self.store.jsonl(), task_id='synthetic', checkpoint_id='demo-checkpoint', expected_address=self.store.address)
        self.assertEqual(restored, self.store)
        with self.assertRaises(ValueError):
            Store.from_jsonl(self.store.jsonl(), task_id='other', checkpoint_id='demo-checkpoint', expected_address=self.store.address)

    def test_conflicting_replay_order_and_foreign_payload(self):
        e = Event(1, 'synthetic', 'read_file', 'success', 'text', 'auth.py')
        kwargs = dict(task_id='synthetic', checkpoint_id='demo-checkpoint', barrier=9, allowed_paths=('auth.py',))
        for events in ([e, dataclasses.replace(e, text='changed')],
                       [dataclasses.replace(e, event_id=2), e],
                       [dataclasses.replace(e, file='foreign.py')]):
            with self.assertRaises(ValueError):
                extract(events, **kwargs)
        for name in ('B0', 'B1', 'B2', 'B3', 'B4', 'B5', 'M1', 'A1'):
            text = self.policy(name).request('s', 'initial', Query('auth')).payload
            self.assertNotIn('hidden_tests', text)
            self.assertNotIn('private reasoning', text)
