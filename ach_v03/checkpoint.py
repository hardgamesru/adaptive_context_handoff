"""Versioned views around the existing quiescent checkpoint implementation."""
from dataclasses import dataclass
from pathlib import Path
import json

from ach.checkpoint import freeze, verify_snapshot
from memory import Store, EssentialState, canonical, digest
from memory_v03 import Store03, extract03


def metadata_digest(metadata):
    """Hash event IDs numerically on both sides of the JSON boundary."""
    normalized = {}
    for key, value in metadata.items():
        if type(key) is int:
            event_id = key
        elif isinstance(key, str) and key.isascii() and key.isdecimal() and str(int(key)) == key:
            event_id = int(key)
        else:
            raise ValueError('Invalid capture metadata event ID')
        if event_id < 0 or event_id in normalized:
            raise ValueError('Invalid or duplicate capture metadata event ID')
        normalized[event_id] = value
    return digest(normalized)


@dataclass(frozen=True)
class Views03:
    legacy: Store
    semantic: Store03
    l1: EssentialState
    lineage: str
    checkpoint: object = None


def freeze_views(broker, directory, stopped, checkpoint_id, *, constraints,
                 stability_seconds=.05, task_unfinished=None, extraction_cap=2400):
    """No weaker stop/seal path: legacy freeze validates and copies the snapshot."""
    if not hasattr(broker.capture, 'metadata'):
        raise ValueError('Capture03 required; historical metadata cannot be invented')
    with broker.lock:
        checkpoint = freeze(broker, directory, stopped, checkpoint_id,
                            constraints=constraints, stability_seconds=stability_seconds,
                            task_unfinished=task_unfinished)
        events = tuple(broker.capture.events)
        semantic = extract03(events, task_id=checkpoint.store.task_id,
                             checkpoint_id=checkpoint_id,
                             barrier=events[-1].event_id if events else 0,
                             allowed_paths=broker.repository.paths,
                             metadata=broker.capture.metadata, cap=extraction_cap)
        directory = Path(directory)
        data = {'legacy_lineage': checkpoint.lineage, 'legacy_store': checkpoint.store.address,
                'semantic_store': semantic.address, 'version': 'ach-v0.3',
                'l1_hash': digest(checkpoint.l1),
                'capture_hash': digest(events), 'metadata_hash': metadata_digest(broker.capture.metadata),
                'extraction_cap': extraction_cap}
        lineage = digest(data)
        for name, text in (
                ('memory_v03.jsonl', semantic.jsonl()),
                ('memory_v03_manifest.json', canonical(semantic.manifest())),
                ('capture_v03_events.jsonl', ''.join(canonical(e)+'\n' for e in events)),
                ('capture_v03_metadata.json', canonical(broker.capture.metadata)),
                ('views_v03.json', canonical({'data': data, 'lineage': lineage}))):
            (directory / name).write_text(text, encoding='utf8')
        return Views03(checkpoint.store, semantic, checkpoint.l1, lineage, checkpoint)


def load_views(directory, *, expected_lineage):
    """Validate both views, capture binding and the original snapshot seal."""
    directory = Path(directory)
    read = lambda name: json.loads((directory/name).read_text(encoding='utf8'))
    envelope = read('views_v03.json');data = envelope['data'];legacy_lineage = read('lineage.json')
    if digest(data) != envelope['lineage'] or envelope['lineage']!=expected_lineage or data['version'] != 'ach-v0.3':
        raise ValueError('Versioned lineage mismatch')
    legacy = Store.from_jsonl((directory/'memory.jsonl').read_text(encoding='utf8'),
                             task_id=read('memory_v03_manifest.json')['task_id'],
                             checkpoint_id=read('memory_v03_manifest.json')['checkpoint_id'],
                             expected_address=data['legacy_store'])
    semantic = Store03.load((directory/'memory_v03.jsonl').read_text(encoding='utf8'),
                            read('memory_v03_manifest.json'))
    events = [json.loads(line) for line in (directory/'capture_v03_events.jsonl').read_text(encoding='utf8').splitlines()]
    if (legacy_lineage['lineage'] != data['legacy_lineage'] or
        legacy_lineage['store_address'] != legacy.address or semantic.address != data['semantic_store'] or
        digest(events) != data['capture_hash'] or metadata_digest(read('capture_v03_metadata.json')) != data['metadata_hash'] or digest(read('essential_state.json'))!=data['l1_hash']):
        raise ValueError('Capture/store binding mismatch')
    # Recheck the original lineage formula, including quiescence and state.
    if digest((legacy.address, legacy_lineage['state'], legacy_lineage['snapshot_hashes'], legacy_lineage['quiescence'])) != data['legacy_lineage']:
        raise ValueError('Legacy lineage mismatch')
    verify_snapshot(directory/'snapshot', legacy_lineage['snapshot_hashes'])
    return Views03(legacy, semantic, EssentialState(**read('essential_state.json')), envelope['lineage'])
