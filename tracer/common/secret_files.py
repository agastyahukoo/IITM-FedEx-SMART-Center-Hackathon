import os
from pathlib import Path
from typing import Any, get_args

from pydantic import BaseModel, SecretStr
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource

PREFIX, SUFFIX, DELIMITER = "TRACER_", "_FILE", "__"
MAX_BYTES = 65536


class SecretFileError(RuntimeError):
    pass


def secret_paths(model: type[BaseModel], before: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    found = []
    for name, field in model.model_fields.items():
        kinds = (field.annotation, *get_args(field.annotation))
        if SecretStr in kinds:
            found.append((*before, name))
        for kind in kinds:
            if isinstance(kind, type) and issubclass(kind, BaseModel):
                found += secret_paths(kind, (*before, name))
    return found


def variable_of(path: tuple[str, ...]) -> str:
    return PREFIX + DELIMITER.join(path).upper()


def read_secret(variable: str, location: str) -> str:
    try:
        raw = Path(location).read_bytes()
    except OSError as error:
        raise SecretFileError(f"{variable} names a file that cannot be read") from error
    if len(raw) > MAX_BYTES:
        raise SecretFileError(f"{variable} names a file that is too large to be a secret")
    try:
        value = raw.decode().strip()
    except UnicodeDecodeError as error:
        raise SecretFileError(f"{variable} names a file that is not text") from error
    if not value:
        raise SecretFileError(f"{variable} names an empty file")
    return value


def secret_from_environment(variable: str) -> str:
    location = os.environ.get(variable + SUFFIX)
    if location and os.environ.get(variable):
        raise SecretFileError(f"set either {variable} or {variable}{SUFFIX}, not both")
    return read_secret(variable + SUFFIX, location) if location else os.environ.get(variable, "")


class SecretFileSource(PydanticBaseSettingsSource):
    def __init__(self, settings_cls: type[BaseSettings]) -> None:
        super().__init__(settings_cls)

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for path in secret_paths(self.settings_cls):
            variable = variable_of(path)
            location = os.environ.get(variable + SUFFIX)
            if not location:
                continue
            if os.environ.get(variable):
                raise SecretFileError(f"set either {variable} or {variable}{SUFFIX}, not both")
            target = values
            for name in path[:-1]:
                target = target.setdefault(name, {})
            target[path[-1]] = read_secret(variable + SUFFIX, location)
        return values
