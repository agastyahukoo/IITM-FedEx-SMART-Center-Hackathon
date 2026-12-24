from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.helpers import ROOT
from tracer.manager.catalog import load_catalog

ENTRY = """
[[models]]
id = "{id}"
name = "{name}"
display = "Model"
family = "Qwen"
vendor = "Alibaba Cloud"
parameters_b = 4
quantisation = "Q4_K_M"
size_gb = {size}
context_length = 8192
licence = "{licence}"
licence_url = "https://example.org"
quality = 5
kv_kib_per_token = 100
min_memory_gb = {minimum}
recommended_memory_gb = {recommended}
structured_output = "supported"
"""


def write(tmp_path: Path, *entries: dict[str, object]) -> Path:
    defaults = {"id": "a", "name": "a:1", "size": 2.0, "licence": "MIT", "minimum": 3.0, "recommended": 5.0}
    path = tmp_path / "catalog.toml"
    path.write_text("".join(ENTRY.format(**{**defaults, **entry}) for entry in entries))
    return path


def test_shipped_catalogue_is_valid_and_complete() -> None:
    entries = load_catalog(ROOT / "config/model_catalog.toml")
    assert len(entries) >= 6
    assert {"qwen3-4b", "qwen3-8b"} <= {e.id for e in entries}
    assert all(e.licence and e.licence_url.startswith("https://") for e in entries)
    assert len({e.family for e in entries}) >= 4


def test_every_entry_declares_a_licence(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        load_catalog(write(tmp_path, {"licence": ""}))


def test_duplicate_ids_and_names_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="duplicate catalogue id"):
        load_catalog(write(tmp_path, {}, {"name": "b:1"}))
    with pytest.raises(ValueError, match="duplicate catalogue name"):
        load_catalog(write(tmp_path, {}, {"id": "b"}))


def test_memory_figures_must_be_consistent(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="below the minimum"):
        load_catalog(write(tmp_path, {"minimum": 6.0}))
    with pytest.raises(ValidationError, match="below the download size"):
        load_catalog(write(tmp_path, {"minimum": 1.0, "recommended": 2.0}))
