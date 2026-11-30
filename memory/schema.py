from dataclasses import asdict, dataclass, fields, is_dataclass
import hashlib
import json
import re
from pathlib import PurePosixPath

KINDS = {'file_observation', 'modification', 'test_result', 'tool_error', 'agent_statement', 'history'}
SOURCES = {'broker_output', 'broker_diff', 'agent_message', 'derived_metadata'}


def canonical(value):
    def wire(obj):
        if is_dataclass(obj):
            result = {f.name: wire(getattr(obj, f.name)) for f in fields(obj)}
            if isinstance(obj, MemoryRecord):
                result['dependencies'] = dict(obj.dependencies)
            return result
        if isinstance(obj, dict):
            return {k: wire(v) for k, v in obj.items()}
        if isinstance(obj, (tuple, list)):
            return [wire(v) for v in obj]
        return obj
    return json.dumps(wire(value), ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    data = value if isinstance(value, bytes) else canonical(value).encode('utf-8')
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def safe_text(text):
    if not isinstance(text, str) or '\x00' in text:
        raise ValueError('Invalid text')
    if re.search(r'(?i)(sk-[\w-]{16,}|bearer\s+\S+|\b(?:access_token|refresh_token|id_token)\b|eyJ[\w-]{12,}\.)', text):
        raise ValueError('Secret-like content rejected')
    if re.search(r'[A-Za-z]:[\\/]|\\\\|(?<![\w.])/(?:[\w.-]+/)*[\w.-]+', text):
        raise ValueError('Absolute path rejected')
    return text


def path(value):
    safe_text(value)
    if not value or '\\' in value or ':' in value or value.startswith('/'):
        raise ValueError('Canonical relative path required')
    parts = value.split('/')
    if any(p in ('', '.', '..', '.git', '.codex', '__pycache__') for p in parts):
        raise ValueError('Unsafe path')
    if str(PurePosixPath(value)) != value:
        raise ValueError('Noncanonical path')
    return value


def safe_record_content(text):
    """Validate JSON string values, not JSON escape syntax as if it were data.

    Extracted records are canonical JSON envelopes. A Python ``if x:\n`` becomes
    ``x:\\n`` in JSON and must not be mistaken for a Windows drive path. Actual
    decoded paths/secrets remain forbidden. Plain historical text keeps its
    original validation. No extraction/ranking/freshness behavior changes.
    """
    if not isinstance(text,str) or '\x00' in text:raise ValueError('Invalid text')
    try:value=json.loads(text)
    except json.JSONDecodeError:return safe_text(text)
    except RecursionError:raise ValueError('Record JSON too deep') from None
    pending=[value]
    while pending:
        item=pending.pop()
        if isinstance(item,str):safe_text(item)
        elif isinstance(item,dict):pending.extend(item.keys());pending.extend(item.values())
        elif isinstance(item,list):pending.extend(item)
    return text


def pairs(value):
    return tuple(sorted(dict(value).items()))


@dataclass(frozen=True)
class MemoryRecord:
    id: str
    kind: str
    content: str
    source_event_ids: tuple[int, ...]
    source_kind: str
    files: tuple[str, ...] = ()
    symbols: tuple[str, ...] = ()
    test_ids: tuple[str, ...] = ()
    error_signatures: tuple[str, ...] = ()
    dependencies: tuple[tuple[str, str], ...] = ()
    scope: str = 'workspace'
    workspace_digest: str | None = None
    sequence: int = 0
    raw_ref: str = ''
    truncated: bool = False

    def __post_init__(self):
        if not re.fullmatch(r'm\d{6}(?:[ch]\d{4})?', self.id) or self.kind not in KINDS or self.source_kind not in SOURCES:
            raise ValueError('Invalid record identity/type')
        safe_record_content(self.content)
        for field in ('source_event_ids', 'files', 'symbols', 'test_ids', 'error_signatures'):
            value = getattr(self, field)
            object.__setattr__(self, field, tuple(sorted(set(value))))
        object.__setattr__(self, 'dependencies', pairs(self.dependencies))
        if not self.source_event_ids or any(type(i) is not int or i < 0 for i in self.source_event_ids):
            raise ValueError('Invalid provenance')
        for p in self.files:
            path(p)
        for p, h in self.dependencies:
            path(p)
            if not re.fullmatch(r'sha256:[a-f0-9]{64}', h):
                raise ValueError('Invalid dependency digest')
        for tag in (*self.symbols, *self.test_ids, *self.error_signatures):
            safe_text(tag)
        if self.scope != 'workspace' or not re.fullmatch(r'trace:\d+(?::\d+)?', self.raw_ref):
            raise ValueError('Invalid scope/raw reference')
        if type(self.sequence) is not int or self.sequence < 0 or type(self.truncated) is not bool:
            raise ValueError('Malformed chronology/truncation')
        if self.workspace_digest is not None and not re.fullmatch(r'sha256:[a-f0-9]{64}', self.workspace_digest):
            raise ValueError('Invalid workspace digest')


@dataclass(frozen=True)
class Store:
    task_id: str
    checkpoint_id: str
    records: tuple[MemoryRecord, ...]

    def __post_init__(self):
        safe_text(self.task_id)
        safe_text(self.checkpoint_id)
        object.__setattr__(self, 'records', tuple(self.records))
        if len({r.id for r in self.records}) != len(self.records):
            raise ValueError('Duplicate record IDs')

    @property
    def address(self):
        return digest(self)

    def jsonl(self):
        return ''.join(canonical(r) + '\n' for r in self.records)

    @classmethod
    def from_jsonl(cls, text, *, task_id, checkpoint_id, expected_address):
        records = tuple(MemoryRecord(**json.loads(line)) for line in text.splitlines() if line)
        store = cls(task_id, checkpoint_id, records)
        if store.address != expected_address:
            raise ValueError('Store content/lineage mismatch')
        return store

    def resolve(self, ref):
        # Opaque in-memory lookup only. Never open a path from memory.
        return tuple(r for r in self.records if r.raw_ref == ref)
