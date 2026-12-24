import json
from pathlib import Path

from pydantic import BaseModel

from tracer.domain.package import ApprovalPackage
from tracer.domain.trace import Manifest, TraceEvent, Usage

SCHEMAS: dict[str, type[BaseModel]] = {
    "approval_package.schema.json": ApprovalPackage,
    "trace_event.schema.json": TraceEvent,
    "usage.schema.json": Usage,
    "manifest.schema.json": Manifest,
}


def render_schemas() -> dict[str, str]:
    return {
        name: json.dumps(model.model_json_schema(), indent=2, sort_keys=True) + "\n"
        for name, model in SCHEMAS.items()
    }


def write_schemas(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for name, text in render_schemas().items():
        (target / name).write_text(text)


if __name__ == "__main__":
    write_schemas(Path("schemas"))
