"""Fault injection: make a chosen deployment fail so fallback can be shown on real traffic."""

import asyncio
from dataclasses import asdict, dataclass

from app.providers.base import UpstreamError


@dataclass
class Fault:
    deployment_id: str
    status: int | None = None   # HTTP status to return, e.g. 503
    timeout: bool = False       # simulate an upstream timeout instead
    remaining: int | None = None  # fail this many times, then clear; None = until removed

    def as_dict(self) -> dict:
        return asdict(self)


class FaultRegistry:
    """In-memory, per process. Good enough for a demo; see README for the trade-off."""

    def __init__(self, timeout_delay_seconds: float = 0.0) -> None:
        self._faults: dict[str, Fault] = {}
        self._lock = asyncio.Lock()
        self.timeout_delay_seconds = timeout_delay_seconds

    def list(self) -> list[Fault]:
        return list(self._faults.values())

    def set(self, fault: Fault) -> Fault:
        self._faults[fault.deployment_id] = fault
        return fault

    def clear(self, deployment_id: str) -> bool:
        return self._faults.pop(deployment_id, None) is not None

    def clear_all(self) -> None:
        self._faults.clear()

    async def check(self, deployment_id: str) -> None:
        """Raise the injected error for this deployment, if any."""
        async with self._lock:
            fault = self._faults.get(deployment_id)
            if fault is None:
                return
            if fault.remaining is not None:
                fault.remaining -= 1
                if fault.remaining <= 0:
                    self._faults.pop(deployment_id, None)
        if fault.timeout:
            if self.timeout_delay_seconds:
                await asyncio.sleep(self.timeout_delay_seconds)
            raise UpstreamError(message=f"Injected timeout on {deployment_id}", kind="timeout",
                                code="injected_fault")
        status = fault.status or 503
        raise UpstreamError(message=f"Injected HTTP {status} on {deployment_id}", status=status,
                            code="injected_fault")
