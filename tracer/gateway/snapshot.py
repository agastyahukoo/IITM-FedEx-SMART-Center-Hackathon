import hashlib
import os
from pathlib import Path

from tracer.common.canonical import canonical_hash
from tracer.common.recent import Recent
from tracer.gateway.collect import digest_of

KEPT = 256
Stamp = tuple[tuple[str, int, int], ...]


def stamp_of(root: Path) -> Stamp:
    found: list[tuple[str, int, int]] = []
    folders = [(str(root), "")]
    while folders:
        folder, inside = folders.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                name = f"{inside}{entry.name}"
                if entry.is_dir(follow_symlinks=False):
                    folders.append((entry.path, f"{name}/"))
                elif entry.is_file(follow_symlinks=False):
                    stat = entry.stat(follow_symlinks=False)
                    found.append((name, stat.st_size, stat.st_mtime_ns))
    return tuple(sorted(found, key=lambda f: f[0].split("/")))


def bundle_handle_of(folder: Path) -> str:
    return "bdl_" + hashlib.sha256(str(folder).encode()).hexdigest()[:12]


class Snapshots:
    def __init__(self) -> None:
        self.known: Recent[Path, tuple[Stamp, str]] = Recent(KEPT)

    def digest(self, root: Path) -> str:
        stamp = stamp_of(root)
        held = self.known.get(root)
        if held is not None and held[0] == stamp:
            return held[1]
        digest = canonical_hash([(name, digest_of(root / name)) for name, _, _ in stamp])
        self.known.put(root, (stamp, digest))
        return digest
