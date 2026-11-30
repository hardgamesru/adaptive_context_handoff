import json
import shutil
from dataclasses import dataclass
from pathlib import Path
import time
from memory import extract, essential_state, canonical, digest, Store, Policy
from .state import Repository


def write_json(file, value):
    file.write_text(canonical(value) + '\n', encoding='utf-8')


@dataclass(frozen=True)
class Stopped:
    terminal_status: str
    server_exited: bool
    active_operations: int
    active_containers: int
    child_processes: int
    evidence_kind: str  # offline_replay or verified_live_quiescence

    def validate(self):
        if self.terminal_status not in ('interrupted', 'completed') or not self.server_exited or any(
                (self.active_operations, self.active_containers, self.child_processes)):
            raise RuntimeError('Quiescence not confirmed')
        if self.evidence_kind not in ('offline_replay', 'verified_live_quiescence'):
            raise ValueError('Unknown evidence type')


@dataclass(frozen=True)
class Checkpoint:
    directory: Path
    repository: Repository
    store: Store
    l1: object
    lineage: str
    snapshot_hashes: tuple

    def clone(self, destination):
        destination = Path(destination).resolve()
        if destination.is_relative_to(self.directory) or self.directory.is_relative_to(destination):
            raise ValueError('Branch cannot contain or share checkpoint directory')
        verify_snapshot(self.directory / 'snapshot', dict(self.snapshot_hashes))
        shutil.copytree(self.directory / 'snapshot', destination)
        verify_snapshot(destination, dict(self.snapshot_hashes))
        return self.repository.relocated(destination)

    def policy(self, name, repository, config):
        if repository.state() != self.repository.state():
            raise ValueError('Branch initial source state mismatch')
        return Policy(name, self.store, self.l1, repository.state(), config,
                      task_id=self.store.task_id, checkpoint_id=self.store.checkpoint_id)


def snapshot_files(repository):
    paths = list(repository.paths)
    git = repository.root / '.git'
    if git.exists():
        if not git.is_dir() or git.is_symlink() or getattr(git.lstat(), 'st_file_attributes', 0) & 0x400:
            raise ValueError('Only local regular Git metadata supported')
        paths += [p.relative_to(repository.root).as_posix() for p in git.rglob('*') if p.is_file()]
    files = {}
    for relative in sorted(paths):
        p = repository.root / relative
        if not p.exists():
            continue
        if not p.resolve().is_relative_to(repository.root) or p.is_symlink() or p.lstat().st_nlink != 1:
            raise ValueError('Unsafe snapshot path')
        files[relative] = digest(p.read_bytes())
    return files


def verify_snapshot(root, expected):
    actual = {}
    for p in root.rglob('*'):
        if p.is_symlink() or getattr(p.lstat(), 'st_file_attributes', 0) & 0x400:
            raise ValueError('Unsafe branch entry')
        if p.is_file():
            actual[p.relative_to(root).as_posix()] = digest(p.read_bytes())
    if actual != expected:
        raise ValueError('Snapshot content mismatch')


def freeze(integrated, directory, stopped, checkpoint_id, *, constraints, stability_seconds=.05, chunk_bytes=240, task_unfinished=None):
    directory = Path(directory).resolve()
    repo = integrated.repository
    if directory.is_relative_to(repo.root) or repo.root.is_relative_to(directory):
        raise ValueError('Checkpoint must be outside agent workspace')
    with integrated.lock:
        stopped.validate()
        if integrated.base.active:
            raise RuntimeError('Broker still active')
        integrated.base.runner.assert_stopped()
        before = snapshot_files(repo)
        time.sleep(stability_seconds)
        if snapshot_files(repo) != before:
            raise RuntimeError('Workspace is changing')
        directory.mkdir(parents=True, exist_ok=False)
        snapshot = directory / 'snapshot'
        snapshot.mkdir()
        for relative in before:
            dest = snapshot / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(repo.root / relative, dest)
        verify_snapshot(snapshot, before)
        if snapshot_files(repo) != before:
            raise RuntimeError('Concurrent mutation while copying')
        state = repo.state()
        events = tuple(integrated.capture.events)
        store = extract(events, task_id=integrated.capture.task_id, checkpoint_id=checkpoint_id,
                        barrier=events[-1].event_id if events else 0, allowed_paths=repo.paths, chunk_bytes=chunk_bytes)
        l1 = essential_state(store, state, unfinished=stopped.terminal_status == 'interrupted' if task_unfinished is None else task_unfinished, constraints=constraints)
        lineage = digest((store.address, state, before, stopped))
        write_json(directory / 'lineage.json', {'lineage': lineage, 'store_address': store.address, 'state': state,
            'snapshot_hashes': before, 'quiescence': stopped, 'barrier': events[-1].event_id if events else 0,
            'public_tests': repo.protected_hashes, 'runtime': repo.runtime, 'capabilities': repo.descriptor()})
        (directory / 'memory.jsonl').write_text(store.jsonl(), encoding='utf-8')
        write_json(directory / 'essential_state.json', l1)
        integrated.capture.sealed = True
        snapshot_repo = repo.relocated(snapshot)
        return Checkpoint(directory, snapshot_repo, store, l1, lineage, tuple(sorted(before.items())))
