import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class CatalogEntry(BaseModel):
    id: str
    name: str
    display: str
    family: str
    vendor: str = Field(min_length=1)
    parameters_b: float = Field(gt=0)
    quantisation: str
    size_gb: float = Field(gt=0)
    context_length: int = Field(gt=0)
    licence: str = Field(min_length=1)
    licence_url: str
    quality: int = Field(ge=1, le=10)
    kv_kib_per_token: float = Field(gt=0)
    min_memory_gb: float = Field(gt=0)
    recommended_memory_gb: float = Field(gt=0)
    structured_output: Literal["supported", "partial", "unknown"]
    notes: str = ""
    reasoning: bool = False
    eval_suitable: bool = True

    @model_validator(mode="after")
    def memory_order(self) -> "CatalogEntry":
        if self.recommended_memory_gb < self.min_memory_gb:
            raise ValueError(f"{self.id}: recommended memory is below the minimum")
        if self.min_memory_gb < self.size_gb:
            raise ValueError(f"{self.id}: minimum memory is below the download size")
        return self


def load_catalog(path: Path) -> list[CatalogEntry]:
    entries = [CatalogEntry.model_validate(item) for item in tomllib.loads(path.read_text())["models"]]
    for attribute in ("id", "name"):
        values = [getattr(entry, attribute) for entry in entries]
        if len(values) != len(set(values)):
            raise ValueError(f"duplicate catalogue {attribute}")
    return entries
