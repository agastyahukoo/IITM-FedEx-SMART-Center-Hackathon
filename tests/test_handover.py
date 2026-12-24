import subprocess
import zipfile
from pathlib import Path

import pytest

from eval.handover import ITEMS, MARKER, build, missing


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    root = tmp_path / "repository"
    for _, _, parts in ITEMS:
        for source in parts.values():
            path = root / source if Path(source).suffix else root / source / "one.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source)
    who = ["-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]
    for command in (["init", "-q"], ["add", "-A"], [*who, "commit", "-qm", "all"]):
        subprocess.run(["git", *command], cwd=root, check=True)
    return root


def test_the_folder_holds_the_eight_items(repository: Path, tmp_path: Path) -> None:
    assert missing(repository) == []
    out = tmp_path / "out"
    build(repository, out)
    build(repository, out)
    folders = sorted(p.name for p in out.iterdir() if p.is_dir())
    assert folders == [folder for folder, _, _ in ITEMS] and len(folders) == 8
    for folder, _, parts in ITEMS:
        assert (out / folder / next(iter(parts), "Tracer-source.zip")).exists()
        assert folder in (out / MARKER).read_text()
    with zipfile.ZipFile(out / "2_source_code/Tracer-source.zip") as archive:
        assert "Tracer/README.md" in archive.namelist()


def test_a_missing_item_is_named_and_a_foreign_folder_is_kept(repository: Path, tmp_path: Path) -> None:
    (repository / "README.md").unlink()
    assert missing(repository) == ["README.md"]
    foreign = tmp_path / "mine"
    foreign.mkdir()
    (foreign / "notes.txt").write_text("keep")
    with pytest.raises(SystemExit):
        build(repository, foreign)
    assert (foreign / "notes.txt").read_text() == "keep"
