"""Model catalog: public alias -> ordered list of deployments, loaded from YAML."""

from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator


class Deployment(BaseModel):
    id: str
    provider: str
    model: str  # upstream model id, e.g. "anthropic/claude-sonnet-5.5"
    input_price_per_1m: Decimal = Field(ge=0)
    output_price_per_1m: Decimal = Field(ge=0)

    @field_validator("input_price_per_1m", "output_price_per_1m", mode="before")
    @classmethod
    def _as_decimal(cls, v: object) -> Decimal:
        # Go through str() so YAML floats never leak binary rounding into prices.
        return Decimal(str(v))


class ModelAlias(BaseModel):
    alias: str
    description: str = ""
    deployments: list[Deployment] = Field(min_length=1)


class Catalog(BaseModel):
    models: dict[str, ModelAlias]

    def get(self, alias: str) -> ModelAlias | None:
        return self.models.get(alias)

    def aliases(self) -> list[ModelAlias]:
        return list(self.models.values())

    def deployment_ids(self) -> set[str]:
        return {d.id for m in self.models.values() for d in m.deployments}


def parse_catalog(data: dict) -> Catalog:
    models = {}
    for alias, spec in (data.get("models") or {}).items():
        models[alias] = ModelAlias(alias=alias, **spec)
    if not models:
        raise ValueError("catalog has no models")
    return Catalog(models=models)


def load_catalog(path: str | Path) -> Catalog:
    with open(path, encoding="utf-8") as f:
        return parse_catalog(yaml.safe_load(f) or {})
