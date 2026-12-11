from decimal import Decimal

import pytest

from app.routing.catalog import load_catalog, parse_catalog


def test_repo_catalog_loads():
    catalog = load_catalog("catalog.yaml")
    smart = catalog.get("smart-chat")
    assert smart is not None
    assert [d.id for d in smart.deployments][0] == "claude-sonnet-5.5"
    assert isinstance(smart.deployments[0].input_price_per_1m, Decimal)


def test_prices_parse_without_float_rounding():
    catalog = parse_catalog({
        "models": {"m": {"deployments": [{
            "id": "d", "provider": "kodikrouter", "model": "x/y",
            "input_price_per_1m": 0.065, "output_price_per_1m": "0.26",
        }]}}
    })
    d = catalog.get("m").deployments[0]
    assert d.input_price_per_1m == Decimal("0.065")
    assert d.output_price_per_1m == Decimal("0.26")


def test_alias_needs_a_deployment():
    with pytest.raises(ValueError):
        parse_catalog({"models": {"m": {"deployments": []}}})
