from dataclasses import dataclass
import json
import re
from .schema import digest, pairs, path, safe_text, Store


@dataclass(frozen=True)
class State:
    manifest: tuple[tuple[str, str], ...]
    environment_id: str
    test_command_id: str

    def __post_init__(self):
        object.__setattr__(self, 'manifest', pairs(self.manifest))
        for p, h in self.manifest:
            path(p)
            if not re.fullmatch(r'sha256:[a-f0-9]{64}', h):
                raise ValueError('Invalid manifest hash')
        safe_text(self.environment_id)
        safe_text(self.test_command_id)

    @classmethod
    def from_bytes(cls, files, environment_id, test_command_id):
        return cls(tuple((path(p), digest(b)) for p, b in sorted(files.items())), environment_id, test_command_id)

    @property
    def revision(self):
        return digest(self)

    def written(self, p, content):
        data = dict(self.manifest)
        data[path(p)] = digest(content)
        return State(tuple(data.items()), self.environment_id, self.test_command_id)


def validity(record, state):
    if record.kind == 'agent_statement' or record.source_kind == 'agent_message':
        return 'unknown'
    if record.kind == 'test_result' or record.workspace_digest:
        return ('current_match' if record.workspace_digest == state.revision else 'stale') if record.workspace_digest else 'unknown'
    if not record.dependencies:
        return 'unknown'
    current = dict(state.manifest)
    return 'current_match' if all(current.get(p) == h for p, h in record.dependencies) else 'stale'


@dataclass(frozen=True)
class EssentialState:
    changed_paths: tuple[str, ...]
    public_tests: tuple[tuple[str, str], ...]
    unfinished: bool
    constraints: tuple[str, ...]
    record_count: int
    checkpoint_revision: str
    referenced_ids: tuple[str, ...] = ()

    def __post_init__(self):
        for f in ('changed_paths', 'public_tests', 'constraints', 'referenced_ids'):
            object.__setattr__(self, f, tuple(getattr(self, f)))
        object.__setattr__(self, 'public_tests', tuple(tuple(v) for v in self.public_tests))
        for p in self.changed_paths:
            path(p)
        for c in self.constraints:
            safe_text(c)


def essential_state(store: Store, checkpoint: State, *, unfinished, constraints=()):
    changed = sorted({p for r in store.records if r.kind == 'modification' for p in r.files})
    tests = tuple((f"public_tests: {json.loads(r.content)['outcome']}", r.workspace_digest or 'unknown')
                  for r in store.records if r.kind in ('test_result', 'tool_error') and 'public_tests' in r.content)
    return EssentialState(tuple(changed), tests or (('not run / no captured execution', checkpoint.revision),),
                          unfinished, tuple(constraints), len(store.records), checkpoint.revision)
