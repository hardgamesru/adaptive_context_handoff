"""Synthetic offline replay, never a benchmark or model experiment."""
import json
from . import State, Event, extract, essential_state, Config, Policy, Query, ToolEvent, validity


def fixture_trace():
    old = State.from_bytes({'auth.py': b'def validate():\n    return False\n', 'test_public.py': b'public tests'}, 'demo-runtime', 'public-tests')
    current = old.written('auth.py', b'def validate():\n    return True\n')
    events = (
        Event(1, 'synthetic', 'read_file', 'success', 'def validate():\n    return False\n', 'auth.py', after_hash=dict(old.manifest)['auth.py']),
        Event(2, 'synthetic', 'public_tests', 'fail', 'test_expired: TokenExpiredError', workspace_digest=old.revision,
              command_id='public-tests', test_ids=('test_expired',), error_signatures=('TokenExpiredError',)),
        Event(3, 'synthetic', 'write_file', 'success', '- return False\n+ return True\n', 'auth.py',
              before_hash=dict(old.manifest)['auth.py'], after_hash=dict(current.manifest)['auth.py']),
        Event(4, 'synthetic', 'agent_message', 'success', 'Hypothesis: this may fix the public check.'),
        Event(5, 'synthetic', 'public_tests', 'denied', 'Execution denied; tests not run', command_id='public-tests'),
    )
    return events, current


def fixture():
    events, current = fixture_trace()
    store = extract(events, task_id='synthetic', checkpoint_id='demo-checkpoint', barrier=5, allowed_paths=dict(current.manifest))
    l1 = essential_state(store, current, unfinished=True, constraints=('No network; public tests immutable',))
    return store, l1, current


def run():
    store, l1, state = fixture()
    config = Config(7000, 2000, 1800, 3, 1024, 7000)
    results = {}
    for name in ('B0', 'B1', 'B2', 'B3', 'B4', 'B5', 'M1', 'A1', 'A2'):
        p = Policy(name, store, l1, state, config, task_id='synthetic', checkpoint_id='demo-checkpoint')
        initial = p.request('start', 'initial', Query('validate auth', files=('auth.py',)))
        p.ledger.acknowledge('start')
        auto = p.on_tool_completed('read', ToolEvent('read_file', 'success', Query('validate', files=('auth.py',))))
        results[name] = {'initial': initial.payload, 'initial_bytes': initial.memory_bytes, 'auto_ids': auto.record_ids,
                         'auto_bytes': auto.memory_bytes, 'remaining': p.ledger.remaining,
                         'rank_audit': p.audit, 'delivery_log': p.ledger.log, 'auto_delivery_status': 'attempted'}
    p = Policy('M1', store, l1, state, config, task_id='synthetic', checkpoint_id='demo-checkpoint')
    r = next(r for r in store.records if r.kind == 'modification')
    freshness = [validity(r, state), validity(r, state.written('auth.py', b'new revision'))]
    exhausted = p.request('oversized-budget', 'initial')
    p.ledger.acknowledge('oversized-budget')
    # Explicit refetch consumes the same finite ledger; fixed control status has no memory.
    statuses = []
    for i in range(20):
        d = p.request(f'explicit-{i}', 'explicit', Query(record_id=r.id))
        p.ledger.acknowledge(d.request_id)
        statuses.append({'bytes': d.memory_bytes, 'status': d.control_status})
    return {'synthetic_only': True, 'store_address': store.address, 'freshness_after_write': freshness,
            'same_dynamic_L1': results['B4']['initial'] == results['M1']['initial'] == results['A1']['initial'],
            'policies': results, 'budget_exhaustion': statuses, 'remaining': p.ledger.remaining}


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
