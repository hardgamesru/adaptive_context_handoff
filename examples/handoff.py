"""Run a synthetic v0.3 handoff with known source coverage and quality gates."""
from memory import Config, EssentialState, Event, Query, State, ToolEvent, digest
from memory_v03 import ObservationLedger, Policy03, extract03, source_observation

PATH = 'pkg/example.py'
SOURCE = 'def total(items):\n    return sum(items)\n'
REVISION = digest(SOURCE.encode())


def main():
    events = [
        Event(1, 'demo', 'read_file', 'success', SOURCE, file=PATH,
              after_hash=REVISION, start_line=1, end_line=2),
        Event(2, 'demo', 'read_file', 'denied', 'Tool denied; not executed', file=PATH),
    ]
    store = extract03(events, task_id='demo', checkpoint_id='checkpoint-demo',
                      barrier=2, allowed_paths=[PATH],
                      metadata={1: {'observed_payload_hash': REVISION, 'truncated_or_sanitized': False}})
    cfg = Config(12000, 3500, 2400, 3, 1024, 12000, version='ach-v0.3')
    state = State.from_bytes({PATH: SOURCE.encode()}, 'demo-env', 'demo-tests')
    essential = EssentialState((), (), True, ('Scoped tools only',), len(store.records), state.revision)
    query = Query('total items', (PATH,))
    trigger = ToolEvent('read_file', 'success', query)

    def successor():
        return Policy03('M1', store, essential, state, cfg,
                        task_id='demo', checkpoint_id='checkpoint-demo')

    fresh = successor()
    delivery = fresh.on_tool_completed('first', trigger)
    quality = [r['reason'] for r in fresh.audit if r.get('reason','').startswith('Q:')]
    assert delivery.record_ids and 'Q:GENERIC_DENIAL' in quality
    print('Quality exclusions:', quality)
    print('Automatic compact payload:', delivery.payload)

    observed = successor()
    observed.observations.confirm([source_observation(PATH, REVISION, 1, 2, SOURCE, known=True)])
    suppressed = observed.on_tool_completed('second', trigger)
    assert not suppressed.record_ids and any(r['proof']=='COVERED' for r in observed.proofs)
    print('Previously observed source: suppressed after exact coverage proof')
    explicit = observed.request('explicit', 'explicit', Query(record_id=delivery.record_ids[0]))
    assert explicit.record_ids
    print('Explicit lookup returns:', explicit.record_ids)


if __name__=='__main__':
    main()
