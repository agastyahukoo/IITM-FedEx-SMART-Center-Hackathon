"""Assemble the eight submission artifacts."""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from eval.inprocess import ROOT

MARKER = "START_HERE.md"
INPUTS = [
    "docs/examples",
    "eval/cases",
    "eval/challenge/cases",
    *(f"eval/{suite}" for suite in ("blind/bundles", *(f"blind{n}/folders" for n in range(2, 8)))),
]
OUTPUTS = {
    "level1": "packages/level1",
    "level2": "packages/level2",
    "with_local_model": "packages/with_model",
}

ITEMS: list[tuple[str, str, dict[str, str]]] = [
    (
        "1_presentation",
        "Presentation",
        {"Tracer.pptx": "docs/presentation/Tracer.pptx", "Tracer.pdf": "docs/presentation/Tracer.pdf"},
    ),
    ("2_source_code", "Source code, as one archive", {}),
    (
        "3_readme",
        "README, and where to check each criterion",
        {"README.md": "README.md", "CRITERIA.md": "docs/CRITERIA.md"},
    ),
    (
        "4_demonstration_video",
        "Demonstration video, with subtitles",
        {
            "Tracer-demo.mp4": "docs/presentation/Tracer-demo.mp4",
            "Tracer-demo.srt": "docs/presentation/Tracer-demo.srt",
        },
    ),
    ("5_sample_inputs", "Sample incident inputs", {path: path for path in INPUTS}),
    ("6_generated_outputs", "Generated outputs. Open `index.html` in each folder", OUTPUTS),
    (
        "7_design_document",
        "Technical design document, four pages",
        {"Tracer-design.pdf": "docs/presentation/Tracer-design.pdf"},
    ),
    (
        "8_usage_declaration",
        "Usage declaration: models, versions, tools, services, tokens and tool calls",
        {
            "usage_declaration.md": "packages/level2/usage_declaration.md",
            "usage_declaration_level1.md": "packages/level1/usage_declaration.md",
            "usage_declaration_with_local_model.md": "packages/with_model/usage_declaration.md",
            "attribution.md": "docs/ATTRIBUTION.md",
        },
    ),
]


def missing(root: Path) -> list[str]:
    return [source for _, _, parts in ITEMS for source in parts.values() if not (root / source).exists()]


def uncommitted(root: Path) -> list[str]:
    done = subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=True
    )
    return done.stdout.splitlines()


def build(root: Path, output: Path) -> None:
    if output.exists():
        if any(output.iterdir()) and not (output / MARKER).exists():
            raise SystemExit(f"{output} holds files this command did not write; choose another folder")
        shutil.rmtree(output)
    output.mkdir(parents=True)
    lines = ["# Tracer: submission", "", "| Folder | What it holds |", "|---|---|"]
    for folder, about, parts in ITEMS:
        (output / folder).mkdir()
        for name, source in parts.items():
            target = output / folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if (root / source).is_dir():
                shutil.copytree(root / source, target)
            else:
                shutil.copy2(root / source, target)
        lines.append(f"| `{folder}` | {about} |")
    subprocess.run(
        ["git", "archive", "--format=zip", "--prefix=Tracer/"]
        + ["-o", str(output / "2_source_code/Tracer-source.zip"), "HEAD"],
        cwd=root,
        check=True,
    )
    lines += [
        "",
        "Every package under `6_generated_outputs` holds `package.json`, `report.html`, `trace.ndjson` and `usage.json`.",
        "Level 1 ends at the diagnosis. Level 2 adds the proposed change and the approval package. Nothing was applied.",
        "To run Tracer, unpack `2_source_code/Tracer-source.zip` and follow the README.",
        "Links in `3_readme` point to files in that archive, so open them from the unpacked copy.",
    ]
    (output / MARKER).write_text("\n".join(lines) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "runs/handover")
    args = parser.parse_args()
    if absent := missing(ROOT):
        sys.exit("not in the repository yet: " + ", ".join(absent))
    if changed := uncommitted(ROOT):
        print(f"note: {len(changed)} uncommitted changes are not in the source archive", file=sys.stderr)
    build(ROOT, args.output)
    size = sum(f.stat().st_size for f in args.output.rglob("*") if f.is_file()) / 1e6
    print(f"wrote {args.output} ({size:.0f} MB)")


if __name__ == "__main__":
    main()
