"""Circuit breaker: skip a deployment for a while after it keeps failing.

closed    -> requests flow; consecutive retryable failures are counted
open      -> after `threshold` failures in a row; the deployment is skipped
half-open -> after `cooldown` seconds one request is let through as a probe;
             success closes the circuit, failure opens it again

If every deployment of an alias is open, the router still tries them in order:
a slow answer beats a guaranteed error. In-memory and per process.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class _State:
    failures: int = 0
    opened_at: float | None = None
    probing: bool = False


class CircuitBreaker:
    def __init__(self, threshold: int = 3, cooldown_seconds: float = 30.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.threshold = threshold
        self.cooldown = cooldown_seconds
        self._clock = clock
        self._states: dict[str, _State] = {}

    def _get(self, deployment_id: str) -> _State:
        return self._states.setdefault(deployment_id, _State())

    def state(self, deployment_id: str) -> str:
        s = self._states.get(deployment_id)
        if s is None or s.opened_at is None:
            return "closed"
        if self._clock() - s.opened_at >= self.cooldown:
            return "half_open"
        return "open"

    def allow(self, deployment_id: str) -> bool:
        state = self.state(deployment_id)
        if state == "closed":
            return True
        if state == "half_open":
            s = self._get(deployment_id)
            if not s.probing:  # one probe at a time
                s.probing = True
                return True
        return False

    def record_success(self, deployment_id: str) -> None:
        self._states[deployment_id] = _State()

    def record_failure(self, deployment_id: str) -> None:
        s = self._get(deployment_id)
        s.failures += 1
        s.probing = False
        if s.failures >= self.threshold or s.opened_at is not None:
            s.opened_at = self._clock()

    def release_probe(self, deployment_id: str) -> None:
        """A probe ended without a verdict (e.g. a non-retryable 400)."""
        s = self._states.get(deployment_id)
        if s:
            s.probing = False

    def snapshot(self, deployment_id: str) -> dict:
        s = self._states.get(deployment_id) or _State()
        state = self.state(deployment_id)
        retry_in = None
        if state == "open" and s.opened_at is not None:
            retry_in = round(self.cooldown - (self._clock() - s.opened_at), 1)
        return {"state": state, "consecutive_failures": s.failures, "retry_in_seconds": retry_in}
