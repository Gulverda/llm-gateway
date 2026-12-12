"""Writes one request_logs row per upstream attempt, and one per request the gateway
rejects before calling an upstream. Each row has its own session, so a log survives
whatever happens to the client's request."""

import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal

from app.core import metrics
from app.core.errors import GatewayError
from app.db.models import RequestLog
from app.db.session import get_sessionmaker
from app.routing.catalog import Deployment
from app.usage.cost import compute_cost

log = logging.getLogger("gateway.usage")


@dataclass
class Attempt:
    request_id: str
    api_key_id: uuid.UUID | None
    model_alias: str
    deployment: Deployment | None
    attempt: int
    stream: bool
    status_code: int
    latency_ms: int
    is_final: bool = True
    input_tokens: int = 0
    output_tokens: int = 0
    usage_estimated: bool = False
    error_type: str | None = None
    error_message: str | None = None
    cache_of: str | None = None  # a cache hit: the deployment that produced the answer

    @property
    def cost(self) -> Decimal:
        if self.deployment is None:
            return Decimal("0")
        return compute_cost(self.deployment, self.input_tokens, self.output_tokens)


async def record(attempt: Attempt) -> None:
    metrics.observe_attempt(attempt)
    d = attempt.deployment
    row = RequestLog(
        request_id=attempt.request_id,
        api_key_id=attempt.api_key_id,
        model_alias=attempt.model_alias,
        deployment_id=d.id if d else attempt.cache_of,
        provider=d.provider if d else ("cache" if attempt.cache_of else None),
        upstream_model=d.model if d else None,
        attempt=attempt.attempt,
        is_final=attempt.is_final,
        stream=attempt.stream,
        status_code=attempt.status_code,
        error_type=attempt.error_type,
        error_message=(attempt.error_message or None) and attempt.error_message[:2000],
        input_tokens=attempt.input_tokens,
        output_tokens=attempt.output_tokens,
        usage_estimated=attempt.usage_estimated,
        cost_usd=attempt.cost,
        latency_ms=attempt.latency_ms,
    )
    await _save(row)


async def record_rejection(request_id: str, api_key_id: uuid.UUID | None, alias: str,
                           stream: bool, exc: GatewayError) -> None:
    """Log a request refused by the gateway itself (rate limit, budget, unknown model).

    No upstream was called: attempt is 0, there is no deployment, and it costs nothing.
    """
    await _save(RequestLog(
        request_id=request_id, api_key_id=api_key_id,
        model_alias=alias[:200],  # an unknown model name is the client's text
        attempt=0, is_final=True, stream=stream, status_code=exc.status,
        error_type=exc.code, error_message=exc.message[:2000],
    ))


async def _save(row: RequestLog) -> None:
    try:
        async with get_sessionmaker()() as session:
            session.add(row)
            await session.commit()
    except Exception:  # never fail a client request because logging failed
        log.exception("failed to record usage for request %s", row.request_id)
