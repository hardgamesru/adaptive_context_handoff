"""Allowlisted completed observations; intentionally incompatible with lossy POC logs."""
import ast
from dataclasses import dataclass, replace
from .schema import MemoryRecord, Store, canonical, path, safe_text, pairs


@dataclass(frozen=True)
class Event:
    event_id: int
    task_id: str
    tool: str
    outcome: str
    text: str = ''
    file: str | None = None
    before_hash: str | None = None
    after_hash: str | None = None
    dependencies: tuple[tuple[str, str], ...] = ()
    workspace_digest: str | None = None
    command_id: str = ''
    test_ids: tuple[str, ...] = ()
    error_signatures: tuple[str, ...] = ()
    truncated: bool = False
    start_line: int | None = None
    end_line: int | None = None

    def __post_init__(self):
        if type(self.event_id) is not int or self.event_id < 0 or self.tool not in ('read_file', 'write_file', 'public_tests', 'agent_message', 'list_files'):
            raise ValueError('Malformed event')
        if self.outcome not in ('success', 'pass', 'fail', 'denied', 'not_run', 'infra_error'):
            raise ValueError('Malformed outcome')
        if self.outcome in ('pass', 'fail') and self.tool != 'public_tests':
            raise ValueError('Test outcomes require executed public tests')
        safe_text(self.text)
        safe_text(self.task_id)
        safe_text(self.command_id)
        if self.file is not None:
            path(self.file)
        if self.tool in ('read_file', 'write_file') and self.file is None:
            raise ValueError('File metadata required')
        object.__setattr__(self, 'dependencies', pairs(self.dependencies))
        for f in ('test_ids', 'error_signatures'):
            object.__setattr__(self, f, tuple(getattr(self, f)))


def chunks(text, cap):
    if type(cap) is not int or cap <= 0:
        raise ValueError('Invalid content chunk cap')
    current = ''
    for line in text.splitlines(keepends=True) or ['']:
        if len(line.encode('utf-8')) > cap:
            if current:
                yield current, False
                current = ''
            marker = '[overlong line omitted]'
            yield marker if len(marker.encode()) <= cap else '', True
        elif len((current + line).encode('utf-8')) > cap:
            yield current, False
            current = line
        else:
            current += line
    if current:
        yield current, False


def extract(events, *, task_id, checkpoint_id, barrier, allowed_paths, chunk_bytes=240):
    allowed = frozenset(path(p) for p in allowed_paths)
    records = []
    seen_ids = {}
    for event in events:
        if event.task_id != task_id:
            raise ValueError('Cross-task event')
        if event.event_id > barrier:
            continue
        if event.event_id in seen_ids:
            if event != seen_ids[event.event_id]:
                raise ValueError('Conflicting event replay')
            continue
        if seen_ids and event.event_id <= max(seen_ids):
            raise ValueError('Unordered trace')
        seen_ids[event.event_id] = event
        if event.file and event.file not in allowed or any(p not in allowed for p, _ in event.dependencies):
            raise ValueError('Unauthorized file metadata')
        if event.tool == 'list_files':
            continue
        deps = event.dependencies
        source = 'broker_output'
        symbols = ()
        if event.tool == 'agent_message':
            kind, source = 'agent_statement', 'agent_message'
        elif event.outcome in ('denied', 'not_run', 'infra_error'):
            kind = 'tool_error'
        elif event.tool == 'read_file':
            kind = 'file_observation'
            deps = ((event.file, event.after_hash),) if event.after_hash else ()
            try:
                tree = ast.parse(event.text)
                symbols = tuple(sorted({n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}))
            except SyntaxError:
                pass
        elif event.tool == 'write_file':
            kind, source = 'modification', 'broker_diff'
            deps = ((event.file, event.after_hash),) if event.after_hash else ()
        else:
            if event.outcome not in ('pass', 'fail') or not event.command_id:
                raise ValueError('Executed test needs outcome and command ID')
            kind = 'test_result'
        # Chunk actual text at lines before escaping JSON, preserving boundaries.
        pieces = list(chunks(event.text, chunk_bytes)) or [('', False)]
        for i, (piece, truncated) in enumerate(pieces):
            coverage={}
            if event.tool=='read_file' and type(event.start_line) is int and type(event.end_line) is int and not truncated:
                start=event.start_line+sum(len(p.splitlines()) for p,_ in pieces[:i])
                end=start+len(piece.splitlines())-1
                if start<=end<=event.end_line:coverage={'start_line':start,'end_line':end}
            body = canonical({'tool': event.tool, 'outcome': event.outcome, 'command_id': event.command_id, **coverage,
                'path': event.file, 'before_hash': event.before_hash, 'after_hash': event.after_hash,
                'chunk': i, 'parent': f'trace:{event.event_id}', 'excerpt': piece})
            record = MemoryRecord(f'm{event.event_id:06}c{i:04}', kind, body, (event.event_id,), source,
                (event.file,) if event.file else (), symbols, event.test_ids, event.error_signatures, deps,
                workspace_digest=event.workspace_digest if event.tool == 'public_tests' else None,
                sequence=event.event_id, raw_ref=f'trace:{event.event_id}:{i}', truncated=truncated or event.truncated)
            if event.tool != 'read_file' or i == 0:
                records.append(replace(record, truncated=record.truncated or (event.tool == 'read_file' and len(pieces) > 1)))
            # L3 contains the same admissible evidence, with stable chunk IDs.
            records.append(replace(record, id=record.id.replace('c', 'h'), kind='history'))
    # Merge only exact same kind/content/source/scope/deps/state (not revisions).
    merged = {}
    for r in records:
        key = (r.kind, r.content, r.source_kind, r.files, r.dependencies, r.workspace_digest)
        # Parent/chunk provenance deliberately prevents merging distinct observations.
        if key in merged:
            old = merged[key]
            merged[key] = replace(old, source_event_ids=old.source_event_ids + r.source_event_ids)
        else:
            merged[key] = r
    return Store(task_id, checkpoint_id, tuple(merged.values()))
