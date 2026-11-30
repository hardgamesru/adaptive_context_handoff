from dataclasses import dataclass
from pathlib import Path
import stat
from memory import State, canonical, digest
from memory.schema import path


@dataclass(frozen=True)
class Runtime:
    image_id: str | None
    version: str
    command_id: str
    argv: tuple[str, ...]

    def __post_init__(self):
        object.__setattr__(self, 'argv', tuple(self.argv))


class Repository:
    """Explicit source allowlist, including protected public tests. No directory scan."""
    def __init__(self, root, source_paths, public_paths, runtime):
        self.root = Path(root).resolve()
        self.paths = tuple(sorted({path(p) for p in source_paths}))
        self.public_paths = tuple(sorted({path(p) for p in public_paths}))
        if not set(self.public_paths) <= set(self.paths):
            raise ValueError('Public tests must be in the source manifest')
        self.runtime = runtime
        self.protected_hashes = self.public_hashes()

    def file(self, relative):
        # Membership cache contains names only, never bytes/hashes or stat results.
        if getattr(self,'_scope_tuple',None) is not self.paths:
            self._scope_tuple=self.paths;self._scope_names=frozenset(self.paths)
        if path(relative) not in self._scope_names:
            raise PermissionError('File is outside the source capability')
        p = self.root / relative
        for q in (p, *p.parents):
            if q == self.root.parent:
                break
            try:
                info = q.lstat()
            except FileNotFoundError:
                continue
            else:
                if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                    raise PermissionError('Linked/reparse path denied')
                if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                    raise PermissionError('Hard link denied')
        if not p.resolve().is_relative_to(self.root):
            raise PermissionError('Resolved outside workspace')
        return p

    def public_hashes(self):
        return {p: digest(self.file(p).read_bytes()) for p in self.public_paths}

    def state(self):
        # Read/hash every current file on every state boundary. Reuse those exact
        # bytes for protected checks and freshness, rather than reading twice.
        manifest={}
        for relative in self.paths:
            p=self.file(relative)
            try:content=p.read_bytes()
            except FileNotFoundError:
                if relative in self.protected_hashes:raise RuntimeError('Protected public tests changed')
                continue
            manifest[relative]=digest(content)
        if {p:manifest.get(p) for p in self.public_paths} != self.protected_hashes:
            raise RuntimeError('Protected public tests changed')
        return State(tuple(sorted(manifest.items())),digest(self.runtime),digest((self.runtime.command_id,self.runtime.argv)))

    def descriptor(self):
        return {'state': self.state(), 'public_tests': self.protected_hashes, 'runtime': self.runtime}

    def relocated(self, root):
        return Repository(root, self.paths, self.public_paths, self.runtime)
