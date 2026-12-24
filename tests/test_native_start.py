import os
from pathlib import Path
from unittest.mock import patch

import start


def test_private_lab_does_not_inherit_database_targets() -> None:
    with patch.dict(
        os.environ, {"PGHOST": "remote", "PGSERVICE": "shared", "TRACER_TEST_ADMIN_URL": "remote"}
    ):
        first = start.database_env(50120)
        second = start.database_env(50121)
    assert not {"PGHOST", "PGSERVICE", "TRACER_TEST_ADMIN_URL"}.intersection(first)
    assert first["PGHOSTADDR"] == "127.0.0.1"
    assert first["PGPORT"] == "50120"
    assert first["TRACER_PASSWORD_MIGRATOR"] != second["TRACER_PASSWORD_MIGRATOR"]


def test_postgres_tools_with_spaces(tmp_path: Path) -> None:
    folder = tmp_path / "PostgreSQL 17" / "bin"
    folder.mkdir(parents=True)
    for name in ("pg_ctl", "initdb", "postgres"):
        tool = folder / (name + ".exe" if os.name == "nt" else name)
        tool.touch()
        tool.chmod(0o755)
    with patch.dict(os.environ, {"PG_BIN": str(folder)}):
        assert start.pg_bin() == folder.resolve()
