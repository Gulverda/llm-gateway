from decimal import Decimal

from app.routing.catalog import Deployment
from app.usage.cost import compute_cost


def dep(inp, out):
    return Deployment(id="d", provider="p", model="m", input_price_per_1m=inp,
                      output_price_per_1m=out)


def test_cost_is_exact_decimal():
    # 1234 * 3 / 1e6 + 567 * 15 / 1e6 = 0.003702 + 0.008505
    assert compute_cost(dep("3", "15"), 1234, 567) == Decimal("0.0122070000")


def test_cost_has_no_float_error():
    # 0.1 + 0.2 style cases: float would give 3.0000000000000004e-07
    c = compute_cost(dep("0.1", "0.2"), 1, 1)
    assert c == Decimal("0.0000003000")
    assert isinstance(c, Decimal)


def test_small_prices_round_half_up_at_storage_precision():
    # 1 token at $0.065/1M = 6.5e-8 exactly
    assert compute_cost(dep("0.065", "0"), 1, 0) == Decimal("0.0000000650")
    # 1 token at $0.00000015/1M = 1.5e-13 -> rounds to 0 at 10 places
    assert compute_cost(dep("0.00000015", "0"), 1, 0) == Decimal("0E-10")


def test_zero_tokens_cost_nothing():
    assert compute_cost(dep("3", "15"), 0, 0) == 0
