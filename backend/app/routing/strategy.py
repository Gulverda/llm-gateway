"""Routing strategies: the order in which an alias's deployments are tried.

- priority:       catalog order (the default; the first deployment is the preferred one)
- cheapest:       lowest estimated cost for this request first
- lowest_latency: fastest recent successful calls first

Whatever the order, the rest of the list is still the fallback chain, and the
circuit breaker still skips deployments whose circuit is open.
"""

from typing import Any

from app.routing.catalog import Deployment, Strategy
from app.usage.cost import compute_cost
from app.usage.tokens import estimate_tokens, messages_text

# Output tokens assumed when a request has no max_tokens, for the cost estimate.
DEFAULT_OUTPUT_TOKENS = 512


class LatencyTracker:
    """Exponentially weighted moving average of successful call latency, per deployment.

    Streams and non-streamed calls are tracked apart: for a stream the number is the
    time to the first event, for a plain call the whole response time.
    """

    def __init__(self, alpha: float = 0.3) -> None:
        self.alpha = alpha
        self._ewma: dict[tuple[str, bool], float] = {}

    def observe(self, deployment_id: str, stream: bool, ms: float) -> None:
        key = (deployment_id, stream)
        prev = self._ewma.get(key)
        self._ewma[key] = ms if prev is None else self.alpha * ms + (1 - self.alpha) * prev

    def get(self, deployment_id: str, stream: bool) -> float | None:
        return self._ewma.get((deployment_id, stream))

    def snapshot(self, deployment_id: str) -> dict[str, float | None]:
        def r(v: float | None) -> float | None:
            return None if v is None else round(v, 1)
        return {"ms": r(self.get(deployment_id, False)),
                "stream_ttft_ms": r(self.get(deployment_id, True))}


def estimated_cost(d: Deployment, payload: dict[str, Any]):
    prompt = estimate_tokens(messages_text(payload.get("messages") or []))
    output = payload.get("max_tokens") or payload.get("max_completion_tokens") \
        or DEFAULT_OUTPUT_TOKENS
    return compute_cost(d, prompt, int(output))


def order(deployments: list[Deployment], strategy: Strategy, payload: dict[str, Any],
          stream: bool, latency: LatencyTracker) -> list[Deployment]:
    """Sort deployments for one request. Sorting is stable, so ties keep catalog order."""
    if strategy is Strategy.CHEAPEST:
        return sorted(deployments, key=lambda d: estimated_cost(d, payload))
    if strategy is Strategy.LOWEST_LATENCY:
        # A deployment with no measurement yet goes first, so every one gets measured.
        def key(d: Deployment) -> tuple[int, float]:
            ms = latency.get(d.id, stream)
            return (0, 0.0) if ms is None else (1, ms)
        return sorted(deployments, key=key)
    return list(deployments)
