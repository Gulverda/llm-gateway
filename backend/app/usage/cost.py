from decimal import ROUND_HALF_UP, Decimal

from app.routing.catalog import Deployment

ONE_MILLION = Decimal(1_000_000)
COST_QUANTUM = Decimal("0.0000000001")  # matches NUMERIC(20, 10)


def compute_cost(deployment: Deployment, input_tokens: int, output_tokens: int) -> Decimal:
    """USD cost of one call. Decimal end to end; rounded once, at the storage precision."""
    cost = (
        Decimal(input_tokens) * deployment.input_price_per_1m
        + Decimal(output_tokens) * deployment.output_price_per_1m
    ) / ONE_MILLION
    return cost.quantize(COST_QUANTUM, rounding=ROUND_HALF_UP)
