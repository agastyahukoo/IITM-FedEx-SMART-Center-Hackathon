import hashlib
from pathlib import Path

from tracer.common.canonical import canonical_hash
from tracer.gateway.collect import digest_of

Stamp = tuple[tuple[str, int, int], ...]


def files_of(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink())


def stamp_of(root: Path) -> Stamp:
    found = []
    for path in files_of(root):
        stat = path.stat()
        found.append((path.relative_to(root).as_posix(), stat.st_size, stat.st_mtime_ns))
    return tuple(found)


def bundle_handle_of(folder: Path) -> str:
    return "bdl_" + hashlib.sha256(str(folder).encode()).hexdigest()[:12]


class Snapshots:
    def __init__(self) -> None:
        self.known: dict[Path, tuple[Stamp, str]] = {}

    def digest(self, root: Path) -> str:
        stamp = stamp_of(root)
        held = self.known.get(root)
        if held is not None and held[0] == stamp:
            return held[1]
        content = [(p.relative_to(root).as_posix(), digest_of(p)) for p in files_of(root)]
        digest = canonical_hash(content)
        self.known[root] = (stamp, digest)
        return digest
