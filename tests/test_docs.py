import importlib.util
import json
import re

import yaml
from pydantic import BaseModel

from eval.inprocess import ROOT
from tracer.common.secret_files import variable_of
from tracer.common.settings import Settings
from tracer.gateway.catalog import CAPABILITIES
from tracer.worker.analysis.facts import FACTS

DOCUMENTS = ("README.md", "docs/DESIGN.md", "docs/GUIDE.md")


def test_there_are_three_documents_and_their_links_work() -> None:
    assert sorted(p.name for p in (ROOT / "docs").glob("*.md")) == ["DESIGN.md", "GUIDE.md"]
    for name in DOCUMENTS:
        page = ROOT / name
        for link in re.findall(r"\]\((?!https?://|#)([^)#]+)", page.read_text()):
            assert (page.parent / link).exists(), f"{name}: {link}"


def test_the_enterprise_pages_are_listed_and_their_links_work() -> None:
    folder = ROOT / "docs/enterprise"
    pages = {p.name: p.read_text() for p in folder.glob("*.md")}
    assert all(f"({name})" in pages["README.md"] for name in pages if name != "README.md")
    for name, text in pages.items():
        for link, _, heading in (
            found.partition("#") for found in re.findall(r"\]\((?!https?://)([^)]+)", text)
        ):
            target = folder / (link or name)
            assert target.exists(), f"{name}: {link}"
            if heading:
                headings = re.findall(r"^#+ (.+)$", target.read_text(), re.M)
                slugs = {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}
                assert heading in slugs, f"{name}: {link}#{heading}"


def setting_paths(model: type[BaseModel], before: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    found = []
    for name, field in model.model_fields.items():
        inner = isinstance(field.annotation, type) and issubclass(field.annotation, BaseModel)
        found += setting_paths(field.annotation, (*before, name)) if inner else [(*before, name)]
    return found


def test_the_enterprise_pages_name_what_exists() -> None:
    pages = {p.name: p.read_text() for p in (ROOT / "docs/enterprise").glob("*.md")}
    text = "\n".join(pages.values())
    targets = set(re.findall(r"^([a-z-]+):", (ROOT / "Makefile").read_text(), re.M))
    assert set(re.findall(r"\bmake ([a-z-]+)\b(?=[`\n])", text)) <= targets
    for name in set(
        re.findall(r"\b(?:compose\.production[\w.]*\.yaml|config/[\w.]+\.toml|tools/\w+\.\w+)", text)
    ):
        assert (ROOT / name).is_file(), name
    for module in set(re.findall(r"python -m ([\w.]+)", text)):
        assert importlib.util.find_spec(module), module
    settings = {variable_of(path) for path in setting_paths(Settings)}
    compose = "\n".join(p.read_text() for p in ROOT.glob("compose.production*.yaml"))
    for setting in set(re.findall(r"`([A-Z][A-Z_]+[A-Z])(?:=\w+)?`", text)) - {"NAME"}:
        assert setting in settings if setting.startswith("TRACER_") else f"${{{setting}" in compose, setting
    metrics = (ROOT / "tracer/api/routes_operations.py").read_text()
    for metric in set(re.findall(r"`(tracer_\w+)`", pages["operations.md"])):
        assert metric in metrics, metric


def test_readme_launchers() -> None:
    readme = (ROOT / "README.md").read_text()
    for command, launcher in (
        (r".\Demo-Tracer.cmd", "Demo-Tracer.cmd"),
        ("bash verify-tracer.sh --demo", "verify-tracer.sh"),
        ("make up CPU=1", "Makefile"),
        ("uv run --frozen --python 3.12 start.py", "start.py"),
    ):
        assert command in readme
        assert (ROOT / launcher).is_file()
    assert "(docs/GUIDE.md)" in readme and "(docs/DESIGN.md)" in readme


def resolve(schema: dict, node: dict) -> list[dict]:
    options = [schema["$defs"][node["$ref"].split("/")[-1]]] if "$ref" in node else [node]
    return [r for o in options for part in ([o, *o.get("anyOf", [])]) for r in unwrap(schema, part)]


def unwrap(schema: dict, node: dict) -> list[dict]:
    if "$ref" in node:
        return [schema["$defs"][node["$ref"].split("/")[-1]]]
    return unwrap(schema, node["items"]) if node.get("type") == "array" and node.get("items") else [node]


def test_every_documented_field_exists() -> None:
    schema = json.loads((ROOT / "schemas/approval_package.schema.json").read_text())
    text = (ROOT / "docs/GUIDE.md").read_text()
    paths = [p for p in re.findall(r"`([a-z_]+(?:\[\])?(?:\.[a-z_]+(?:\[\])?)+)`", text)]
    paths = [
        p for p in paths if p.split(".")[-1] not in {"json", "jsonl", "html", "ndjson", "lock", "py", "com"}
    ]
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
    text = (ROOT / "docs/DESIGN.md").read_text()
    first, later = (
        json.loads((ROOT / f"eval/lab_results/{name}.json").read_text())["totals"]
        for name in ("first_run", "after_fixes")
    )
    for before, after in zip(first.values(), later.values(), strict=True):
        assert f"**{before.replace('/', ' of ')}** | {after.replace('/', ' of ')} |" in text


def test_the_repository_files_are_complete_and_their_links_work() -> None:
    for name in ("SECURITY.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "CHANGELOG.md", "ROADMAP.md"):
        text = (ROOT / name).read_text()
        assert len(text) > 400, name
        for link in re.findall(r"\]\((?!https?://)([^)#]+)", text):
            assert (ROOT / link).exists(), f"{name}: {link}"
    assert "Apache License" in (ROOT / "LICENSE").read_text()
    for form in (ROOT / ".github/ISSUE_TEMPLATE").glob("*.yml"):
        assert yaml.safe_load(form.read_text()), form.name


def test_links_to_a_heading_find_it() -> None:
    pages = [ROOT / name for name in DOCUMENTS] + [*(ROOT / "desktop").rglob("README.md")]
    pages += [ROOT / name for name in ("SECURITY.md", "ROADMAP.md", "CONTRIBUTING.md")]
    for page in (p for p in pages if "node_modules" not in p.parts and "payload" not in p.parts):
        for link, heading in re.findall(r"\]\((?!https?://)([^)#]*)#([^)]+)\)", page.read_text()):
            target = (page.parent / link) if link else page
            headings = re.findall(r"^#+ (.+)$", target.read_text(), re.M)
            slugs = {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}
            assert heading in slugs, f"{page.name}: {link}#{heading}"
