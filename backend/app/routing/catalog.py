"""Model catalog: public alias -> ordered list of deployments, loaded from YAML."""

from decimal import Decimal
from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator


class Strategy(StrEnum):
    """Routing strategy of an alias (see app.routing.strategy)."""

    PRIORITY = "priority"
    CHEAPEST = "cheapest"
    LOWEST_LATENCY = "lowest_latency"

    @classmethod
    def parse(cls, value: str) -> "Strategy":
        """Accept "lowest-latency" as well as "lowest_latency"."""
        return cls(value.strip().lower().replace("-", "_"))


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
    # How deployments are ordered for each request: priority, cheapest or lowest_latency.
    routing: Strategy = Strategy.PRIORITY
    deployments: list[Deployment] = Field(min_length=1)

    @field_validator("routing", mode="before")
    @classmethod
    def _strategy(cls, v: object) -> Strategy:
        return Strategy.parse(str(v))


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
