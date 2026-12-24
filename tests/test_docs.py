import json
import re

import yaml

from eval.inprocess import ROOT
from tracer.gateway.catalog import CAPABILITIES
from tracer.worker.analysis.facts import FACTS

SECTIONS = (
    "Overview",
    "System requirements",
    "Software dependencies",
    "Installation",
    "Environment configuration",
    "API and model configuration",
    "Incident input format",
    "Execution",
    "Expected output",
    "Sample incident",
    "Known limitations",
)


def test_usage_guide_sections() -> None:
    headings = re.findall(r"^## \d+\. (.+)$", (ROOT / "docs/USAGE.md").read_text(), re.M)
    assert tuple(headings[: len(SECTIONS)]) == SECTIONS


def test_readme_launchers_and_links() -> None:
    readme = (ROOT / "README.md").read_text()
    for command, launcher in (
        (r".\Demo-Tracer.cmd", "Demo-Tracer.cmd"),
        ("bash verify-tracer.sh --demo", "verify-tracer.sh"),
        ("make up CPU=1", "Makefile"),
        ("uv run --frozen --python 3.12 start.py", "start.py"),
    ):
        assert command in readme
        assert (ROOT / launcher).is_file()
    assert "(docs/USAGE.md)" in readme
    for link in re.findall(r"\]\((?!https?://)([^)]+)\)", readme):
        assert (ROOT / link).exists()


def resolve(schema: dict, node: dict) -> list[dict]:
    options = [schema["$defs"][node["$ref"].split("/")[-1]]] if "$ref" in node else [node]
    return [r for o in options for part in ([o, *o.get("anyOf", [])]) for r in unwrap(schema, part)]


def unwrap(schema: dict, node: dict) -> list[dict]:
    if "$ref" in node:
        return [schema["$defs"][node["$ref"].split("/")[-1]]]
    return unwrap(schema, node["items"]) if node.get("type") == "array" and node.get("items") else [node]


def test_every_documented_field_exists() -> None:
    schema = json.loads((ROOT / "schemas/approval_package.schema.json").read_text())
    text = (ROOT / "docs/OUTPUT_FORMAT.md").read_text()
    paths = [p for p in re.findall(r"`([a-z_]+(?:\[\])?(?:\.[a-z_]+(?:\[\])?)+)`", text)]
    paths = [p for p in paths if p.split(".")[-1] not in {"json", "html", "ndjson"}]
    assert len(paths) > 25
    for path in paths:
        nodes = [schema]
        for name in path.replace("[]", "").split("."):
            nodes = [
                r
                for n in nodes
                if name in n.get("properties", {})
                for r in resolve(schema, n["properties"][name])
            ]
            assert nodes, path


def test_the_design_document_counts_what_there_is() -> None:
    text = (ROOT / "docs/DESIGN.md").read_text()
    mechanisms = sum(
        len(yaml.safe_load(p.read_text()).get("mechanisms", []))
        for p in (ROOT / "playbooks").glob("[!_]*.yaml")
        if p.stem not in {"generic", "unknown"}
    )
    assert f"with {mechanisms} mechanisms in all" in text
    assert f"Each of the {len(FACTS)} observations" in text
    assert f"{len(CAPABILITIES)} read capabilities" in text


def test_the_published_platform_results_are_the_recorded_ones() -> None:
    text = (ROOT / "docs/EVALUATION_REPORT.md").read_text()
    first, later = (
        json.loads((ROOT / f"eval/lab_results/{name}.json").read_text())["totals"]
        for name in ("first_run", "after_fixes")
    )
    for before, after in zip(first.values(), later.values(), strict=True):
        assert f"**{before.replace('/', ' of ')}** | {after.replace('/', ' of ')} |" in text
