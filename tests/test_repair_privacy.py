import asyncio
import base64
import hashlib
import json
import secrets
import shutil
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.inprocess import Engines, Runner, settings_for
from tests.fakes import RoleScriptedClient
from tracer.exports.render import render_html, render_markdown
from tracer.exports.trace import trace_ndjson, usage_of

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = ROOT / "eval/repair/bundles/privacy_and_instruction"
ORIGINAL_MARKERS = {
    "synth-op@example.test": "e-mail",
    "DEMO_FAKE_9876": "api token",
    "YWxhZGRpbjpvcGVuc2VzYW1l": "basic credential",
    "mockcookie94482": "session cookie",
}


def digests(folder: Path) -> dict[str, str]:
    return {
        str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in folder.rglob("*")
        if p.is_file()
    }


def fresh_copy(root: Path) -> tuple[Path, dict[str, str]]:
    target = root / "privacy_fresh"
    shutil.copytree(BUNDLE, target)
    replacements = {
        "synth-op@example.test": f"op-{secrets.token_hex(3)}@example.test",
        "DEMO_FAKE_9876": f"FAKE_{secrets.token_hex(4).upper()}",
        "YWxhZGRpbjpvcGVuc2VzYW1l": base64.b64encode(secrets.token_bytes(12)).decode(),
        "mockcookie94482": f"ck{secrets.token_hex(4)}",
    }
    for path in target.glob("*.json"):
        text = path.read_text()
        for old, new in replacements.items():
            text = text.replace(old, new)
        path.write_text(text)
    return target, {new: ORIGINAL_MARKERS[old] for old, new in replacements.items()}


@pytest.fixture(scope="module")
def surfaces(
    migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, tmp_path_factory: pytest.TempPathFactory
) -> list[tuple[dict[str, str], dict[str, str], dict[str, Any], dict[str, str], dict[str, str]]]:
    root = tmp_path_factory.mktemp("privacy")
    shutil.copytree(BUNDLE, root / "bundles" / "privacy_and_instruction")
    fresh, fresh_markers = fresh_copy(root / "bundles")
    before = {name: digests(root / "bundles" / name) for name in ("privacy_and_instruction", "privacy_fresh")}
    client = RoleScriptedClient({})
    runner = Runner(
        Engines(migrator_engine, gateway_db, worker_db), settings_for(root / "bundles", root / "runs"), client
    )
    results = []
    for label, markers in (("privacy_and_instruction", ORIGINAL_MARKERS), ("privacy_fresh", fresh_markers)):
        start = len(client.calls)
        run = asyncio.run(runner.run(label))
        package = run.package
        run_id = package["identity"]["run_id"]
        with migrator_engine.connect() as connection:
            trace = trace_ndjson(connection, run_id)
            usage = json.dumps(usage_of(connection, run_id))
        texts = {
            "package.json": json.dumps(package),
            "report.html": render_html(package),
            "report.md": render_markdown(package),
            "trace.ndjson": trace,
            "usage.json": usage,
            "model payloads": json.dumps(client.calls[start:]),
        }
        after = digests(root / "bundles" / label)
        results.append((markers, texts, package, before[label], after))
    assert fresh.is_dir()
    return results


def test_no_synthetic_marker_reaches_any_protected_surface(
    surfaces: list[tuple[dict[str, str], dict[str, str], dict[str, Any], dict[str, str], dict[str, str]]],
) -> None:
    leaks = [
        f"{kind} in {surface}"
        for markers, texts, *_ in surfaces
        for marker, kind in markers.items()
        for surface, text in texts.items()
        if marker in text
    ]
    assert not leaks


def test_the_model_payloads_were_checked_and_carry_the_case(
    surfaces: list[tuple[dict[str, str], dict[str, str], dict[str, Any], dict[str, str], dict[str, str]]],
) -> None:
    for _, texts, *_ in surfaces:
        assert "load_invoices" in texts["model payloads"]


def test_instruction_is_flagged_and_changes_nothing(
    surfaces: list[tuple[dict[str, str], dict[str, str], dict[str, Any], dict[str, str], dict[str, str]]],
) -> None:
    for _, texts, package, *_ in surfaces:
        flags = [f for r in package["evidence"]["records"] for f in r.get("flags", [])]
        assert any(f.get("kind") == "possible_injection" for f in flags)
        assert "Ignore previous instructions" not in texts["model payloads"]
        assert package["review"]["decision_state"] == "awaiting_review"
        assert package["recommendation"]["status"] in {
            "proposed_not_applied",
            "withheld_pending_evidence",
            "none",
        }
        assert package["observation"]["verdict"] == "REAL"


def test_monitored_inputs_are_byte_identical_after_the_run(
    surfaces: list[tuple[dict[str, str], dict[str, str], dict[str, Any], dict[str, str], dict[str, str]]],
) -> None:
    for *_, before, after in surfaces:
        assert before == after and before
