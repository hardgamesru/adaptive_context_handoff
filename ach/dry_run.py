"""Offline lifecycle: real fixture IO and Python tests, scripted actions/mock ACKs.

The local test executor is ONLY for trusted, checked-in smoke fixtures. Production
untrusted coding uses the existing ContainerRunner, never this executor.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from dataclasses import asdict
from memory import Config, canonical, digest
from lifecycle_broker import WorkspaceBroker
from lifecycle_poc import BUGGY, PUBLIC, HIDDEN, fixture
from .state import Repository, Runtime
from .capture import Capture
from .broker import IntegratedBroker
from .checkpoint import freeze, Stopped, write_json
from .transport import Transport

FIXED = BUGGY.replace('return max(0, (stop - start) // step)', 'return len(range(start, stop, step))')


class TrustedFixtureRunner:
    def __init__(self, workspace):
        self.workspace = Path(workspace)
        self.active = set()
        self.runs = []

    def run(self, argv, **kwargs):
        if kwargs or len(argv) != 5 or argv[:4] != ['python', '-I', '-B', '-c'] or argv[4] != "import sys,runpy;sys.path.insert(0,'/workspace');runpy.run_path('/workspace/test_public.py',run_name='__main__')":
            raise PermissionError('Only fixed fixture unittest command allowed')
        if (self.workspace / 'intervals.py').read_text(encoding='utf-8') not in (BUGGY, FIXED):
            raise PermissionError('Local execution restricted to trusted smoke source')
        if (self.workspace / 'test_public.py').read_text(encoding='utf-8') != PUBLIC:
            raise PermissionError('Only immutable smoke public tests allowed')
        launcher = "import sys,runpy;sys.path.insert(0," + repr(str(self.workspace)) + ");runpy.run_path(" + repr(str(self.workspace / 'test_public.py')) + ",run_name='__main__')"
        self.active.add('fixture-test')
        try:
            r = subprocess.run([sys.executable, '-I', '-B', '-c', launcher], capture_output=True,
                               text=True, encoding='utf-8', errors='replace', timeout=10)
            self.runs.append({'exitCode': r.returncode, 'executor': 'trusted_local_fixture_only'})
            return {'exitCode': r.returncode, 'stdout': r.stdout, 'stderr': r.stderr}
        finally:
            self.active.clear()

    def assert_stopped(self):
        if self.active:
            raise RuntimeError('Fixture executor active')


def runtime():
    return Runtime(None, sys.version.split()[0], 'public-unittest', ('python', '-I', '-B', '-c',
        "import sys,runpy;sys.path.insert(0,'/workspace');runpy.run_path('/workspace/test_public.py',run_name='__main__')"))


def config():
    return Config(20000, 3500, 2400, 3, 1024, 20000, version='M2-offline-fixture-only')


def integrated(root, artifacts, name, policy=None):
    repo = Repository(root, ('intervals.py', 'test_public.py'), ('test_public.py',), runtime())
    runner = TrustedFixtureRunner(root)
    base = WorkspaceBroker(root, runner, artifacts, name)
    capture = Capture('poc-smoke-fixture', repo, artifacts / (name + '-research'))
    return IntegratedBroker(base, repo, capture, policy)


def ack_initial(t, request='initial', task='Inspect the interval helper and run public tests.'):
    content = t.initial(request, task, 'offline-thread')
    t.bind_initial(request, 'offline-turn')
    t.observe({'method': 'item/completed', 'params': {'threadId': 'offline-thread', 'turnId': 'offline-turn',
               'item': {'type': 'userMessage', 'content': content}}})
    return content


def ack_tool(t, request_id, tool, response):
    t.bind_tool(request_id, 'offline-thread', 'offline-turn', request_id, tool, response)
    t.observe({'method': 'item/completed', 'params': {'threadId': 'offline-thread', 'turnId': 'offline-turn',
        'item': {'type': 'dynamicToolCall', 'id': request_id, 'tool': tool, 'status': 'completed', 'contentItems': response['contentItems']}}})


def save_branch(broker, transport, directory):
    directory.mkdir(exist_ok=True)
    write_json(directory / 'metrics.json', {'store': broker.policy.store.address, 'policy': broker.policy.name,
        'remaining_memory_bytes': broker.policy.ledger.remaining, 'normal_actions': broker.base.actions,
        'usage': None, 'usage_completeness': 'not_applicable_no_model', 'receipt_evidence': 'mock_protocol_replay'})
    for name, rows in (('delivery', broker.policy.ledger.log), ('rank', broker.policy.audit), ('receipts', transport.receipts),
                       ('transmission_attempts', transport.transmissions), ('retrieval', broker.retrieval_log)):
        (directory / (name + '.jsonl')).write_text(''.join(canonical(row) + '\n' for row in rows), encoding='utf-8')


def evaluate_fixture(root, evaluator):
    # Separate trusted fixture-only evaluation after broker idle. No evaluator to capture.
    if (root / 'intervals.py').read_text(encoding='utf-8') not in (BUGGY, FIXED):
        raise PermissionError('Offline evaluator accepts only checked-in fixture code')
    evaluator.write_text(HIDDEN, encoding='utf-8')
    before = digest(evaluator.read_bytes())
    r = subprocess.run([sys.executable, '-I', '-B', str(evaluator), str(root)], capture_output=True,
                       text=True, encoding='utf-8', errors='replace', timeout=10)
    if digest(evaluator.read_bytes()) != before:
        raise RuntimeError('Evaluator integrity changed')
    return {**json.loads(r.stdout), 'exitCode': r.returncode, 'executor': 'trusted_local_fixture_only', 'evaluator_unchanged': True}


def run(output):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix='ach-offline-') as tmp:
        root = Path(tmp)
        pred_ws = root / 'predecessor'
        fixture(pred_ws)  # existing POC smoke task, not a new benchmark
        predecessor = integrated(pred_ws, output, 'predecessor')
        predecessor.dispatch('p1', 'poc_read_file', {'path': 'intervals.py'})
        predecessor.dispatch('p2', 'poc_run_public_tests', {})
        predecessor.dispatch('p3', 'poc_write_file', {'path': 'intervals.py', 'content': FIXED})
        predecessor.capture.agent_item({'type': 'agentMessage', 'phase': 'final_answer', 'text': 'Change applied; public verification pending.'})
        cp = freeze(predecessor, output / 'checkpoint', Stopped('interrupted', True, 0, 0, 0, 'offline_replay'),
                    'offline-checkpoint', constraints=('No network', 'Public tests immutable'))
        predecessor.base.close()
        results = {}
        initial = {}
        for name in ('B0', 'B1', 'B2', 'B3', 'B4', 'B5', 'M1', 'A1'):
            ws = root / name
            repo = cp.clone(ws)
            p = cp.policy(name, repo, config())
            broker = integrated(ws, output, name, p)
            t = Transport(broker)
            initial[name] = ack_initial(t)
            read = broker.dispatch('read', 'poc_read_file', {'path': 'intervals.py'})
            ack_tool(t, 'read', 'poc_read_file', read)
            tests = broker.dispatch('tests', 'poc_run_public_tests', {})
            ack_tool(t, 'tests', 'poc_run_public_tests', tests)
            if name in ('B3', 'B4', 'B5', 'M1', 'A1'):
                explicit = broker.dispatch('explicit', 'retrieve_memory', {'query': 'interval', 'path': 'intervals.py'})
                ack_tool(t, 'explicit', 'retrieve_memory', explicit)
            broker.base.runner.assert_stopped()
            broker.base.close()
            # Independent evaluator runs after coding tools have completed/closed.
            evaluation = evaluate_fixture(ws, root / ('evaluator-' + name + '.py'))
            results[name] = {'initial_state': repo.state().revision, 'store': cp.store.address,
                'additional_read_items': len(read['contentItems']) - 1, 'public_tests_exit': json.loads(tests['contentItems'][0]['text'])['exitCode'],
                'evaluation': evaluation}
            save_branch(broker, t, output / (name + '-metrics'))
        results['A2'] = {**results['B4'], 'alias_of': 'B4', 'extra_execution': False}
        initial['A2'] = initial['B4']
        write_json(output / 'config.json', {'memory': config(), 'model': 'TBD', 'benchmark': 'TBD',
                   'repetitions': 'TBD', 'live_enabled': False, 'executor': 'trusted_local_fixture_only'})
        write_json(output / 'initial_contexts.json', initial)
        summary = {'mode': 'offline_integration', 'scripted_actions': True, 'mock_transport_ACKs': True,
            'real_files_and_python_tests': True, 'model_turns': 0, 'docker_workloads': 0,
            'lineage': cp.lineage, 'branches': results,
            'same_initial_B4_M1': initial['B4'] == initial['M1'],
            'all_same_checkpoint_state': len({v['initial_state'] for v in results.values()}) == 1,
            'all_same_store': len({v['store'] for v in results.values()}) == 1}
        write_json(output / 'results.json', summary)
        return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New directory outside all agent workspaces')
    print(json.dumps(run(parser.parse_args().output), indent=2))
