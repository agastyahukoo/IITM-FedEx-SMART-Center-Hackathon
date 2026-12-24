from pathlib import Path

import pytest

from tests.helpers import ROOT
from tracer.manager.catalog import CatalogEntry, load_catalog
from tracer.manager.fit import assess, estimate_gb, headline, recommend, score
from tracer.manager.probe import Gpu, Hardware

CATALOG = load_catalog(ROOT / "config/model_catalog.toml")
CTX = 8192


def machine(vram_free_gb: float | None, ram_free_gb: float, disk_free_gb: float = 200) -> Hardware:
    gpus = [Gpu("GPU", int((vram_free_gb + 1) * 1024), int(vram_free_gb * 1024))] if vram_free_gb else []
    return Hardware(
        "cpu",
        8,
        "x86_64",
        ram_free_gb + 4,
        ram_free_gb,
        "/m",
        500,
        disk_free_gb,
        "nvidia" if gpus else "none",
        "",
        gpus,
    )


def entry(identifier: str) -> CatalogEntry:
    return next(e for e in CATALOG if e.id == identifier)


def test_estimate_is_size_times_1_2_plus_context_cache() -> None:
    assert estimate_gb(5.2, 144, 8192) == pytest.approx(5.2 * 1.2 + 144 * 8192 / 1024 / 1024, abs=0.01)


def test_fits_gpu_when_free_vram_covers_the_estimate() -> None:
    result = assess(5.2, 144, machine(10, 16), CTX)
    assert result.verdict == "gpu" and "GPU has 10.0 GB free" in result.explanation


def test_falls_back_to_cpu_when_vram_is_too_small() -> None:
    result = assess(5.2, 144, machine(4, 16), CTX)
    assert result.verdict == "cpu" and "slower" in result.explanation


def test_no_gpu_runs_on_cpu_when_ram_allows() -> None:
    result = assess(5.2, 144, machine(None, 16), CTX)
    assert result.verdict == "cpu" and "no usable GPU" in result.explanation


def test_wont_fit_when_neither_memory_is_enough() -> None:
    result = assess(9.3, 160, machine(4, 6), CTX)
    assert result.verdict == "wont_fit" and "Only" in result.explanation


def test_disk_shortage_is_reported_separately() -> None:
    result = assess(5.2, 144, machine(10, 16, disk_free_gb=3), CTX)
    assert result.verdict == "gpu" and not result.disk_ok
    assert assess(5.2, 144, machine(10, 16, disk_free_gb=3), CTX, installed=True).disk_ok


def test_ranking_puts_fit_before_quality() -> None:
    scored = score(CATALOG, machine(6, 8), CTX, set())
    verdicts = [s.fit.verdict for s in scored]
    assert verdicts == sorted(verdicts, key=lambda v: {"gpu": 0, "cpu": 1, "wont_fit": 2}[v])
    assert scored[0].fit.verdict == "gpu"


def test_quality_orders_models_with_the_same_fit() -> None:
    scored = score(CATALOG, machine(24, 64), CTX, set())
    assert scored[0].entry.id == "qwen3-14b"
    qualities = [s.entry.quality for s in scored if s.fit.verdict == "gpu"]
    assert qualities == sorted(qualities, reverse=True)


def test_recommendation_cards_are_distinct_and_meaningful() -> None:
    scored = score(CATALOG, machine(24, 64), CTX, set())
    cards = recommend(scored)
    assert cards["best"] == "qwen3-14b" and cards["higher_quality"] is None
    assert entry(cards["faster"] or "").size_gb < entry(cards["best"] or "").size_gb


def test_higher_quality_card_appears_when_a_better_model_fits_on_cpu() -> None:
    scored = score(CATALOG, machine(8, 16), CTX, set())
    cards = recommend(scored)
    best, higher = entry(cards["best"] or ""), entry(cards["higher_quality"] or "")
    assert higher.quality > best.quality


def test_no_recommendation_when_nothing_fits() -> None:
    scored = score(CATALOG, machine(None, 1.5), CTX, set())
    assert recommend(scored) == {"best": None, "faster": None, "higher_quality": None}
    assert headline(machine(None, 1.5), scored)["tier"] == "none"


def test_headline_names_the_hardware_in_plain_words() -> None:
    gpu = machine(10, 16)
    assert (
        headline(gpu, score(CATALOG, gpu, CTX, set()))["text"]
        == "Your PC can run mid-size models on its GPU."
    )
    cpu = machine(None, 16)
    assert "CPU, which is slower" in headline(cpu, score(CATALOG, cpu, CTX, set()))["text"]


def test_missing_catalogue_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_catalog(tmp_path / "none.toml")


def test_models_not_suitable_for_evaluation_are_never_recommended() -> None:
    held = {e.id for e in CATALOG if not e.eval_suitable}
    assert held and all(e.reasoning for e in CATALOG if e.id in held)
    for hardware in (machine(12, 32), machine(24, 64), machine(8, 16), machine(None, 6)):
        assert not set(recommend(score(CATALOG, hardware, CTX, set())).values()) & held


def test_demo_gpu_fits_both_eight_billion_models() -> None:
    scored = {s.entry.id: s.fit for s in score(CATALOG, machine(11.5, 32), CTX, set())}
    assert scored["qwen3-8b"].verdict == scored["deepseek-r1-8b"].verdict == "gpu"
