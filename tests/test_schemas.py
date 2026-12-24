import json

from jsonschema import Draft202012Validator

from tests.helpers import ROOT
from tracer.domain.schemas import render_schemas


def test_committed_schemas_match_the_models() -> None:
    for name, rendered in render_schemas().items():
        committed = (ROOT / "schemas" / name).read_text()
        assert json.loads(committed) == json.loads(rendered), (
            f"{name} is stale; run python -m tracer.domain.schemas"
        )


async def test_published_package_validates_against_the_json_schema(
    tmp_path, migrator_engine, gateway_db, worker_db
) -> None:
    from tests.test_worker_e2e import run_case

    content, _ = await run_case(tmp_path, "golden", migrator_engine, gateway_db, worker_db)
    schema = json.loads((ROOT / "schemas" / "approval_package.schema.json").read_text())
    Draft202012Validator(schema).validate(content)
