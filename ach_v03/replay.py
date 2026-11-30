"""Read-only, fixed-action development replay. No RPC, Docker or evaluator."""
import argparse
import json
import time
from pathlib import Path
from collections import Counter
from dataclasses import replace

from memory import Store, State, EssentialState, Policy, Config, Query, ToolEvent, Event, digest, canonical, extract
from memory.index import tokens
from ach.capture import failure_query_text
from memory_v03 import extract03, Policy03, Switches, ObservationLedger
from memory_v03.core import observed_sources, quality

INSTANCES = ('pytest-dev__pytest-6197', 'sympy__sympy-18199',
             'sphinx-doc__sphinx-9461', 'pylint-dev__pylint-4661')
ARMS = {'v02': None, 'v03': Switches(), **{
    'v03-minus-' + key: replace(Switches(), **{key: False}) for key in 'QSNDC'}}


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding='utf8').splitlines() if line]


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf8')


def verify_history(root):
    expected = read(root / 'series02/error_analysis/evidence_hashes.json')
    plan = read(root / 'series02/task17/batch-plan-v2.json')['plan']
    expected.update(plan['codeHashes'])
    expected.update(plan['files'])
    expected['MAIN_RESULTS.json'] = plan['series1ResultsHash']
    completion = read(root / 'series02/task18/completion.json')
    expected['SERIES_02_RESULTS.json'] = completion['resultHash']
    expected['SERIES_02_REPORT.md'] = completion['reportHash']
    mismatches = [p for p, h in expected.items() if digest((root / p).read_bytes()) != h]
    if mismatches:
        raise ValueError('Historical integrity mismatch: ' + ', '.join(mismatches))
    return expected


def tool_event(e, query):
    return ToolEvent(e.tool, e.outcome, query, e.text,
                     ((e.file, e.after_hash),) if e.tool == 'read_file' else (),
                     e.start_line, e.end_line)


def historical_units(record, event, metadata):
    body = json.loads(record.content)
    return [{'role': 'source' if record.kind == 'file_observation' else 'diagnostic',
             'text': body.get('excerpt', ''), 'path': event.file,
             'revision': event.after_hash, 'start': body.get('start_line'),
             'end': body.get('end_line'),
             'known': bool(observed_sources(event, metadata)) and body.get('start_line') is not None}]


def run(root, output):
    if output.exists():
        raise FileExistsError('Use a NEW output directory; historical outputs are immutable')
    history = verify_history(root)
    output.mkdir(parents=True)
    frozen_inputs = dict(history)
    summaries, store_summaries, actual, stream_rows = [], [], [], []
    for name in INSTANCES:
        directory = root / 'pilot_artifacts/series02/task17' / name
        config = read(directory / 'config.json')
        state = read(directory / 'state.json')
        checkpoint = directory / 'checkpoint'
        lineage = read(checkpoint / 'lineage.json')
        initial = State(**lineage['state'])
        l1 = EssentialState(**read(checkpoint / 'essential_state.json'))
        cfg = Config(**config['memory'])
        legacy = Store.from_jsonl((checkpoint / 'memory.jsonl').read_text(encoding='utf8'),
                                 task_id=name, checkpoint_id=config['checkpointId'],
                                 expected_address=lineage['store_address'])
        predecessor = directory / state['stages']['predecessor']['lastAttempt'] / 'capture'
        pred_events = [Event(**v) for v in lines(predecessor / 'capture.jsonl')]
        pred_meta = {v['event_id']: v for v in lines(predecessor / 'capture_meta.jsonl')}
        pred_byid = {e.event_id: e for e in pred_events}
        barrier=lineage['barrier']
        rebuilt=extract(pred_events,task_id=name,checkpoint_id=config['checkpointId'],barrier=barrier,allowed_paths=dict(initial.manifest))
        assert rebuilt.address==legacy.address, 'Canonical predecessor trace differs from sealed legacy store'
        for p in predecessor.glob('*.jsonl'):
            frozen_inputs[p.relative_to(root).as_posix()] = digest(p.read_bytes())
        # Same raw predecessor trace; never inspect a repository snapshot for text.
        stores = {}
        for mode, switches in (('v03', Switches()), ('v03-minus-S', Switches(S=False))):
            started = time.perf_counter()
            store = extract03(pred_events, task_id=name, checkpoint_id=config['checkpointId'],
                              barrier=barrier,
                              allowed_paths=dict(initial.manifest), metadata=pred_meta,
                              switches=switches, cap=cfg.max_record_bytes)
            elapsed = time.perf_counter() - started
            stores[mode] = store
            target = output / 'stores' / name / mode
            target.mkdir(parents=True)
            (target / 'memory.jsonl').write_text(store.jsonl(), encoding='utf8')
            save(target / 'manifest.json', store.manifest())
            store_summaries.append({'instance': name, 'arm': mode, 'address': store.address,
                                    'records': len(store.records), 'kinds': dict(Counter(r.kind for r in store.records)),
                                    'extraction_seconds': elapsed,
                                    'known_source_units': sum(u.get('known', False) and u.get('role')=='source' for m in store.metadata.values() for u in m.get('units', [])),
                                    'patch_certificates': sum(bool(m.get('certificate')) for m in store.metadata.values())})
        for branch in ('M1', 'B4'):
            attempt = directory / state['stages'][branch]['lastAttempt']
            events = [Event(**v) for v in lines(attempt / 'capture/capture.jsonl')]
            metadata = {v['event_id']: v for v in lines(attempt / 'capture/capture_meta.jsonl')}
            retrieval, receipts = read(attempt / 'retrieval.json'), read(attempt / 'receipts.json')
            result = read(attempt / 'result.json')
            explicit = [r for r in retrieval if r['trigger'] == 'explicit']
            assert len(explicit) == result['retrievalCalls'] == 0
            actual.append({'instance': name, 'trajectory': branch, 'explicit_calls': explicit,
                           'actual_auto_requests': len(retrieval), 'actual_memory_records': sum(len(v['ids']) for v in retrieval),
                           'initial_receipt': result['initialMemoryReceipt'],
                           'usage': result.get('usage'), 'evaluator_not_reexecuted': True})
            for arm, flags in ARMS.items():
                st = legacy if arm == 'v02' else stores['v03-minus-S' if not flags.S else 'v03']
                cls, kwargs = (Policy, {}) if arm == 'v02' else (Policy03, {'switches': flags})
                policy = cls('M1', st, l1, initial, cfg, task_id=name,
                             checkpoint_id=config['checkpointId'], **kwargs)
                initial_delivery = policy.request('initial', 'initial', Query())
                policy.ledger.acknowledge('initial', 'uncertain')
                exposure = ObservationLedger()
                manifest = dict(initial.manifest)
                recent, cursor = [], 0
                metrics = Counter()
                latency = []
                all_selected = []
                for e in events:
                    if e.tool == 'write_file' and e.outcome == 'success':
                        manifest[e.file] = e.after_hash
                    policy.state = State(tuple(sorted(manifest.items())), initial.environment_id, initial.test_command_id)
                    sources = observed_sources(e, metadata[e.event_id])
                    trigger = e.tool == 'read_file' and e.outcome == 'success' or e.tool == 'public_tests' and e.outcome == 'fail'
                    if e.tool == 'read_file' and e.outcome == 'success':
                        recent = list(dict.fromkeys([e.file, *recent]))[:8]
                        query = Query(' '.join(tokens(e.text)[:64])[:cfg.query_char_cap], files=(e.file,))
                    elif e.tool == 'public_tests':
                        text = ' '.join(tokens(failure_query_text(e))[:128])
                        query = Query((text + ' ' + ' '.join(recent))[:cfg.query_char_cap], test_ids=e.test_ids,
                                      error_signatures=e.error_signatures, failure_text=text[:cfg.query_char_cap])
                    if not trigger:
                        # No historical exact receipts retained for non-triggered
                        # packets. Capture completion is not an exposure receipt.
                        metrics['normal_packets_receipt_UNKNOWN'] += 1
                        continue
                    actual_request = retrieval[cursor] if branch == 'M1' else None
                    if actual_request:
                        cursor += 1
                        assert canonical(query) == canonical(Query(**actual_request['query']))
                    request_id = actual_request['request'] if actual_request else 'fixed-event-' + str(e.event_id)
                    ack = next((v['status'] for v in reversed(receipts) if v['request'] == request_id), 'UNKNOWN')
                    event = tool_event(e, query)
                    start_audit, start_proof = len(policy.audit), len(getattr(policy, 'proofs', []))
                    if arm != 'v02':
                        policy.current = sources
                    started = time.perf_counter()
                    delivery = policy.request(request_id, 'auto', query, event)
                    latency.append(time.perf_counter() - started)
                    if arm == 'v02' and actual_request:
                        assert list(delivery.record_ids) == actual_request['ids']
                        assert delivery.memory_bytes == actual_request['memory_bytes']
                        policy.ledger.acknowledge(request_id, ack if ack != 'UNKNOWN' else 'uncertain')
                    else:
                        # A historical receipt does not acknowledge a different
                        # counterfactual envelope. Reservation is held, not confirmed.
                        policy.ledger.acknowledge(request_id, 'uncertain')
                    byid = {r.id: r for r in st.records}
                    selected = [];packet_sources=[]
                    for rid in delivery.record_ids:
                        record = byid[rid]
                        if arm == 'v02':
                            units = historical_units(record, pred_byid[record.source_event_ids[0]], pred_meta[record.source_event_ids[0]])
                            q = quality(record, {'outcome': json.loads(record.content).get('outcome')})
                        else:
                            units = policy.pending_units[request_id][rid]
                            q = quality(record, policy.meta.get(rid, {}))
                        excerpts = sum(len(u['text'].encode()) for u in units)
                        proofs = [exposure.coverage(u, [*sources,*packet_sources]) for u in units]
                        covered = sum(len(u['text'].encode()) for u, proof in zip(units, proofs) if proof == 'COVERED')
                        low = q not in ('KEEP', 'UNKNOWN')
                        selected.append({'id': rid, 'kind': record.kind, 'source_event_ids': record.source_event_ids,
                                         'quality': q, 'excerpt_bytes': excerpts, 'low_information': low,
                                         'source_coverage': proofs, 'proven_duplicate_bytes': covered})
                        metrics['low_information_records'] += low
                        metrics['excerpt_bytes'] += excerpts
                        metrics['proven_duplicate_records'] += bool(proofs) and all(p == 'COVERED' for p in proofs)
                        metrics['proven_duplicate_bytes'] += covered
                        metrics['nontrivial_excerpt_bytes'] += 0 if low else excerpts
                        metrics['nontrivial_not_proven_duplicate_bytes'] += 0 if low else excerpts - covered
                        metrics['units_coverage_UNKNOWN'] += proofs.count('UNKNOWN')
                        for u in units:
                            if u.get('known') and u.get('role') in ('source','patch_after'):
                                packet_sources.append({k:u[k] for k in ('path','revision','start','end','text')})
                    # Discard analytical view calls from algorithm proof audit.
                    proofs = getattr(policy, 'proofs', [])[start_proof:]
                    decisions = policy.audit[start_audit:]
                    stream_rows.append({'instance': name, 'trajectory': branch, 'arm': arm,
                                        'event_id': e.event_id, 'query': json.loads(canonical(query)),
                                        'trigger': e.tool, 'selected': selected,
                                        'wire': delivery.payload, 'memory_bytes': delivery.memory_bytes,
                                        'raw_bytes': delivery.raw_payload_bytes,
                                        'normal_receipt_evidence': ack,
                                        'counterfactual_memory_receipt': 'NOT_APPLICABLE' if arm == 'v02' and branch == 'M1' else 'UNKNOWN',
                                        'rank_audit': decisions, 'proofs': proofs,
                                        'retrieval_seconds': latency[-1]})
                    all_selected.extend(selected)
                    metrics['triggers'] += 1
                    metrics['nonempty_deliveries'] += bool(delivery.record_ids)
                    metrics['records'] += len(delivery.record_ids)
                    metrics['memory_bytes'] += delivery.memory_bytes
                    # Historical receipt establishes exposure of preserved normal
                    # bytes on the fixed observed trajectory, not alternative memory.
                    if ack == 'confirmed':
                        exposure.confirm(sources)
                        if arm != 'v02':
                            policy.observations.confirm(sources)
                        metrics['normal_trigger_packets_confirmed'] += 1
                    else:
                        metrics['normal_packets_receipt_UNKNOWN'] += 1
                if branch == 'M1':
                    assert cursor == len(retrieval)
                    if arm == 'v02':
                        assert policy.audit == read(attempt / 'rank.json')
                reasons = Counter(x['reason'] or 'eligible' for x in policy.audit if 'score' in x)
                packing = Counter(x['packing_reason'] for x in policy.audit if 'packing_reason' in x)
                summaries.append({'instance': name, 'trajectory': branch, 'arm': arm,
                                  'interpretation': 'fixed-action counterfactual; not new model behavior',
                                  'metrics': {k: metrics.get(k, 0) for k in (
                                      'triggers', 'nonempty_deliveries', 'records', 'memory_bytes', 'excerpt_bytes',
                                      'low_information_records', 'proven_duplicate_records', 'proven_duplicate_bytes',
                                      'nontrivial_excerpt_bytes', 'nontrivial_not_proven_duplicate_bytes',
                                      'units_coverage_UNKNOWN', 'normal_packets_receipt_UNKNOWN', 'normal_trigger_packets_confirmed')},
                                  'initial_memory_bytes': initial_delivery.memory_bytes,
                                  'initial_receipt': 'UNCERTAIN', 'remaining_budget': policy.ledger.remaining,
                                  'retrieval_seconds': sum(latency), 'max_retrieval_seconds': max(latency, default=None),
                                  'suppression_reasons': dict(reasons), 'packing_reasons': dict(packing),
                                  'legacy_exact_rank_verified': arm == 'v02' and branch == 'M1',
                                  'memory_delivery_exposure_inferred': False})
    save(output / 'summary.json', summaries)
    save(output / 'stores.json', store_summaries)
    save(output / 'actual_explicit_calls.json', actual)
    with (output / 'replay.jsonl').open('w', encoding='utf8', newline='\n') as f:
        for row in stream_rows:
            f.write(canonical(row) + '\n')
    save(output / 'inputs.json', frozen_inputs)
    for p, expected in frozen_inputs.items():
        assert digest((root / p).read_bytes()) == expected, p
    save(output / 'verification.json', {'historical_files_checked': len(history),
                                       'all_inputs_unchanged': True, 'source_files': len(frozen_inputs),
                                       'legacy_exact_rank_replays': 4, 'trajectories': 8,
                                       'arms': list(ARMS), 'experimental_turns': 0,
                                       'docker_operations': 0, 'evaluator_runs': 0,
                                       'normal_only_receipts_without_evidence': 'UNKNOWN',
                                       'alternative_envelope_receipts': 'UNKNOWN'})
    print(json.dumps({'status': 'PASS', 'trajectories': 8, 'arms': len(ARMS), 'rows': len(stream_rows)}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    run(Path.cwd(), args.output.resolve())


if __name__ == '__main__':
    main()
