"""The router: orders an alias's deployments by its routing strategy, tries them in
that order and falls back on retryable errors, as long as nothing has been sent to
the client yet."""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.core.errors import GatewayError, error_body, error_type_for
from app.providers.base import Provider, UpstreamError, UpstreamStream
from app.routing.breaker import CircuitBreaker
from app.routing.cache import ResponseCache
from app.routing.catalog import Catalog, Deployment, Strategy
from app.routing.faults import FaultRegistry
from app.routing.strategy import LatencyTracker, order
from app.usage.recorder import Attempt, record
from app.usage.tokens import estimate_tokens, messages_text, usage_from

log = logging.getLogger("gateway.router")

# KodikRouter error codes (docs: /docs/errors) -> HTTP status, for errors that
# arrive inside an SSE stream where there is no HTTP status of their own.
_STATUS_BY_CODE = {
    "invalid_request": 400, "content_filter": 400, "invalid_api_key": 401,
    "insufficient_credits": 402, "forbidden": 403, "not_found": 404, "rate_limited": 429,
    "provider_error": 502, "service_unavailable": 503, "timeout": 504,
}

# Background tasks that must finish even if the client goes away (usage records).
_pending: set[asyncio.Task] = set()


def _keep(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _pending.add(task)
    task.add_done_callback(_pending.discard)
    return task


def _ms_since(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)


def _sse(obj: dict[str, Any] | str) -> bytes:
    data = obj if isinstance(obj, str) else json.dumps(obj, separators=(",", ":"))
    return f"data: {data}\n\n".encode()


def upstream_error_from_event(event: dict[str, Any]) -> UpstreamError:
    err = event.get("error")
    if not isinstance(err, dict):
        err = {"message": str(err)}
    code = err.get("code")
    status = err.get("status") or _STATUS_BY_CODE.get(str(code), 502)
    try:
        status = int(status)
    except (TypeError, ValueError):
        status = 502
    return UpstreamError(message=err.get("message") or "Upstream stream error", status=status,
                         code=code, body=event)


def client_error(exc: UpstreamError, deployment: Deployment | None) -> GatewayError:
    """What the client sees for a final upstream failure.

    400 is the caller's request (bad params, too many tokens) and passes through.
    401/402/403/404 from the upstream are the gateway's own account or catalog
    problems, not the caller's, so they become 502 with the upstream code kept.
    Retryable statuses (429/502/503/504) pass through as they are.
    A model the upstream no longer serves is a catalog problem too: 502.
    """
    status = exc.effective_status
    where = f" (deployment {deployment.id})" if deployment else ""
    if exc.model_unavailable:
        return GatewayError(502, f"Upstream no longer serves this model{where}: {exc.message}",
                            code="model_unavailable")
    if status == 400:
        return GatewayError(400, exc.message, code=exc.code or "upstream_bad_request")
    if status in (401, 402, 403, 404):
        return GatewayError(502, f"Upstream rejected the request with HTTP {status}{where}: "
                            f"{exc.message}", code=exc.code or f"upstream_{status}")
    return GatewayError(status, f"{exc.message}{where}", code=exc.code or "upstream_error")


@dataclass
class RequestContext:
    request_id: str
    api_key_id: uuid.UUID | None
    alias: str
    payload: dict[str, Any]
    stream: bool
    client_wants_usage: bool = False
    strategy: Strategy | None = None  # per-request override of the alias's routing
    attempts: int = 0
    cost: Decimal = Decimal("0")  # sum over all attempts, for budget settlement
    cache_hit: bool = False
    on_done: Callable[["RequestContext"], Awaitable[None]] | None = None
    _done: bool = False

    async def done(self) -> None:
        """Run once when the request has fully ended (success, failure or disconnect)."""
        if not self._done:
            self._done = True
            if self.on_done:
                await self.on_done(self)


@dataclass
class OpenedStream:
    ctx: RequestContext
    deployment: Deployment
    stream: UpstreamStream
    events: AsyncIterator[dict[str, Any] | str]
    first: dict[str, Any] | str
    started: float
    attempt: int
    content: list[str] = field(default_factory=list)


class Router:
    def __init__(self, catalog: Catalog, providers: dict[str, Provider],
                 faults: FaultRegistry, breaker: CircuitBreaker | None = None,
                 cache: ResponseCache | None = None) -> None:
        self.catalog = catalog
        self.cache = cache
        self.providers = providers
        self.faults = faults
        self.breaker = breaker or CircuitBreaker()
        self.latency = LatencyTracker()
        missing = {d.provider for m in catalog.aliases() for d in m.deployments} - set(providers)
        if missing:
            raise ValueError(f"catalog uses unknown providers: {sorted(missing)}")

    def strategy_for(self, ctx: RequestContext) -> Strategy:
        if ctx.strategy is not None:
            return ctx.strategy
        model = self.catalog.get(ctx.alias)
        return model.routing if model else Strategy.PRIORITY

    def deployments_for(self, ctx: RequestContext) -> list[Deployment]:
        """The alias's deployments in routing order, minus those whose circuit is open.
        If every circuit is open, all of them are tried anyway."""
        all_ = order(self.alias_deployments(ctx.alias), self.strategy_for(ctx), ctx.payload,
                     ctx.stream, self.latency)
        allowed = [d for d in all_ if self.breaker.allow(d.id)]
        skipped = [d.id for d in all_ if d not in allowed]
        if skipped:
            log.info("circuit open, skipping %s", ", ".join(skipped))
        return allowed or all_

    def alias_deployments(self, alias: str) -> list[Deployment]:
        """All deployments of an alias; no side effects on the circuit breaker."""
        model = self.catalog.get(alias)
        if model is None:
            raise GatewayError(404, f"The model '{alias}' does not exist. "
                               "See GET /v1/models for the available models.",
                               code="model_not_found", param="model")
        return model.deployments

    def _verdict(self, d: Deployment, exc: UpstreamError | None) -> None:
        if exc is None:
            self.breaker.record_success(d.id)
        elif exc.retryable:
            self.breaker.record_failure(d.id)
        else:
            self.breaker.release_probe(d.id)

    @staticmethod
    async def _record(ctx: RequestContext, attempt: Attempt) -> None:
        ctx.cost += attempt.cost
        await record(attempt)

    async def _record_failure(self, ctx: RequestContext, d: Deployment, exc: UpstreamError,
                              started: float, final: bool) -> None:
        await self._record(ctx, Attempt(
            request_id=ctx.request_id, api_key_id=ctx.api_key_id, model_alias=ctx.alias,
            deployment=d, attempt=ctx.attempts, stream=ctx.stream,
            status_code=exc.effective_status, latency_ms=_ms_since(started), is_final=final,
            error_type=exc.code or exc.kind, error_message=exc.message,
        ))

    # ---- non-streamed -------------------------------------------------------------

    async def complete(self, ctx: RequestContext) -> tuple[dict[str, Any], Deployment]:
        try:
            return await self._complete(ctx)
        finally:
            await ctx.done()

    async def _complete(self, ctx: RequestContext) -> tuple[dict[str, Any], Deployment]:
        cache_key = None
        if self.cache and ResponseCache.cacheable(ctx.payload, ctx.stream):
            cache_key = ResponseCache.key(ctx.alias, ctx.payload)
            hit = self.cache.get(cache_key)
            if hit:
                body, deployment_id = hit
                ctx.cache_hit = True
                ctx.attempts += 1
                await record(Attempt(
                    request_id=ctx.request_id, api_key_id=ctx.api_key_id,
                    model_alias=ctx.alias, deployment=None, attempt=ctx.attempts,
                    stream=False, status_code=200, latency_ms=0,
                    error_type=None, cache_of=deployment_id,
                ))
                served = next((d for d in self.alias_deployments(ctx.alias)
                               if d.id == deployment_id), None)
                return body, served or self.alias_deployments(ctx.alias)[0]
        body, d = await self._call(ctx)
        if cache_key:
            self.cache.put(cache_key, body, d.id)
        return body, d

    async def _call(self, ctx: RequestContext) -> tuple[dict[str, Any], Deployment]:
        deployments = self.deployments_for(ctx)
        last: tuple[UpstreamError, Deployment] | None = None
        for i, d in enumerate(deployments):
            ctx.attempts += 1
            started = time.perf_counter()
            try:
                await self.faults.check(d.id)
                body = await self.providers[d.provider].chat(d, ctx.payload)
            except UpstreamError as exc:
                has_next = i + 1 < len(deployments)
                will_retry = exc.retryable and has_next
                log.warning("request %s: %s failed (%s %s)%s", ctx.request_id, d.id,
                            exc.effective_status, exc.message,
                            ", falling back" if will_retry else "")
                self._verdict(d, exc)
                await self._record_failure(ctx, d, exc, started, final=not will_retry)
                if not exc.retryable:
                    raise client_error(exc, d) from exc
                last = (exc, d)
                continue

            self._verdict(d, None)
            self.latency.observe(d.id, False, _ms_since(started))
            usage = usage_from(body)
            estimated = usage is None
            if usage is None:
                text = "".join(
                    (c.get("message") or {}).get("content") or ""
                    for c in body.get("choices") or [] if isinstance(c, dict)
                )
                usage = (estimate_tokens(messages_text(ctx.payload["messages"])),
                         estimate_tokens(text))
            await self._record(ctx, Attempt(
                request_id=ctx.request_id, api_key_id=ctx.api_key_id, model_alias=ctx.alias,
                deployment=d, attempt=ctx.attempts, stream=False, status_code=200,
                latency_ms=_ms_since(started), input_tokens=usage[0], output_tokens=usage[1],
                usage_estimated=estimated,
            ))
            return body, d

        assert last is not None
        raise client_error(*last)

    # ---- streamed -----------------------------------------------------------------

    async def open_stream(self, ctx: RequestContext) -> OpenedStream:
        try:
            return await self._open_stream(ctx)
        except BaseException:
            await ctx.done()  # nothing will be relayed, so the request ends here
            raise

    async def _open_stream(self, ctx: RequestContext) -> OpenedStream:
        """Open a stream on the first deployment that produces a first event.

        Nothing has reached the client until this returns, so an error here,
        including an error event as the very first SSE event, still falls back.
        """
        deployments = self.deployments_for(ctx)
        last: tuple[UpstreamError, Deployment] | None = None
        for i, d in enumerate(deployments):
            ctx.attempts += 1
            started = time.perf_counter()
            stream: UpstreamStream | None = None
            try:
                await self.faults.check(d.id)
                stream = await self.providers[d.provider].open_stream(d, ctx.payload)
                events = stream.events().__aiter__()
                try:
                    first = await events.__anext__()
                except StopAsyncIteration:
                    raise UpstreamError(message="Upstream closed the stream without data",
                                        status=502) from None
                if isinstance(first, dict) and "error" in first:
                    raise upstream_error_from_event(first)
            except UpstreamError as exc:
                if stream is not None:
                    await stream.aclose()
                has_next = i + 1 < len(deployments)
                will_retry = exc.retryable and has_next
                log.warning("request %s: stream on %s failed (%s %s)%s", ctx.request_id, d.id,
                            exc.effective_status, exc.message,
                            ", falling back" if will_retry else "")
                self._verdict(d, exc)
                await self._record_failure(ctx, d, exc, started, final=not will_retry)
                if not exc.retryable:
                    raise client_error(exc, d) from exc
                last = (exc, d)
                continue
            self._verdict(d, None)
            self.latency.observe(d.id, True, _ms_since(started))
            return OpenedStream(ctx=ctx, deployment=d, stream=stream, events=events,
                                first=first, started=started, attempt=ctx.attempts)

        assert last is not None
        raise client_error(*last)

    async def relay(self, opened: OpenedStream) -> AsyncIterator[bytes]:
        """Forward an opened stream to the client and record its usage at the end.

        Once the first chunk is out, fallback is no longer possible. A mid-stream
        upstream error is forwarded as an OpenAI-style error event and the stream
        ends without [DONE]; the tokens produced so far are billed (see README).
        A client disconnect closes the upstream request and records partial usage.
        """
        ctx, d = opened.ctx, opened.deployment
        usage: tuple[int, int] | None = None
        status, err_type, err_msg = 200, None, None
        finished = False
        try:
            event = opened.first
            while True:
                if event == "[DONE]":
                    finished = True
                    yield _sse("[DONE]")
                    break
                if isinstance(event, dict):
                    if "error" in event:
                        exc = upstream_error_from_event(event)
                        status, err_type, err_msg = (exc.effective_status,
                                                     exc.code or "mid_stream_error", exc.message)
                        yield _sse(error_body(exc.message, status, code=exc.code or
                                              "mid_stream_error",
                                              type_=error_type_for(status)))
                        break
                    usage = usage_from(event) or usage
                    for choice in event.get("choices") or []:
                        delta = (choice or {}).get("delta") or {}
                        if isinstance(delta.get("content"), str):
                            opened.content.append(delta["content"])
                    out = event
                    if not ctx.client_wants_usage and "usage" in event:
                        if not event.get("choices"):
                            out = None  # usage-only chunk the client did not ask for
                        else:
                            out = {k: v for k, v in event.items() if k != "usage"}
                    if out is not None:
                        yield _sse(out)
                try:
                    event = await opened.events.__anext__()
                except StopAsyncIteration:
                    status, err_type = 502, "stream_truncated"
                    err_msg = "Upstream closed the stream before [DONE]"
                    yield _sse(error_body(err_msg, 502, code="stream_truncated"))
                    break
        except UpstreamError as exc:  # e.g. read timeout between chunks
            status, err_type, err_msg = exc.effective_status, exc.code or exc.kind, exc.message
            yield _sse(error_body(exc.message, status, code=err_type))
        except (asyncio.CancelledError, GeneratorExit):
            status, err_type = 499, "client_disconnected"
            err_msg = "Client closed the connection mid-stream"
            raise
        finally:
            estimated = usage is None
            if usage is None:
                usage = (estimate_tokens(messages_text(ctx.payload["messages"])),
                         estimate_tokens("".join(opened.content)))
            attempt = Attempt(
                request_id=ctx.request_id, api_key_id=ctx.api_key_id, model_alias=ctx.alias,
                deployment=d, attempt=opened.attempt, stream=True,
                status_code=status if not finished else 200,
                latency_ms=_ms_since(opened.started), input_tokens=usage[0],
                output_tokens=usage[1], usage_estimated=estimated,
                error_type=err_type, error_message=err_msg,
            )
            # Close upstream and record in a task that survives client cancellation.
            async def _finish() -> None:
                await opened.stream.aclose()
                await self._record(ctx, attempt)
                await ctx.done()
            task = _keep(_finish())
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                pass
