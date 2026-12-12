from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.core.auth import Principal, require_api_key
from app.core.errors import GatewayError
from app.core.logging import new_request_id
from app.db.session import SessionDep
from app.routing.catalog import Strategy
from app.routing.router import RequestContext, Router
from app.usage.limits import check_rate_limit, reserve_budget, settle, worst_case_cost
from app.usage.recorder import record_rejection

router = APIRouter()

# Optional per-request override of the alias's routing strategy.
ROUTING_HEADER = "X-Gateway-Routing"


def _strategy_override(request: Request) -> Strategy | None:
    raw = request.headers.get(ROUTING_HEADER)
    if not raw:
        return None
    try:
        return Strategy.parse(raw)
    except ValueError:
        allowed = ", ".join(s.value for s in Strategy)
        raise GatewayError(400, f"Unknown routing strategy '{raw}'. Use one of: {allowed}.",
                           code="invalid_routing", param=ROUTING_HEADER) from None

# Upstream routing knobs the gateway must not hand to KodikRouter: fallback is ours.
_STRIPPED = {"models", "route", "provider"}


class Message(BaseModel):
    model_config = ConfigDict(extra="allow")  # tool_calls, name, tool_call_id pass through

    role: Literal["system", "user", "assistant", "tool", "developer"]
    content: str | list[dict[str, Any]] | None = None


class StreamOptions(BaseModel):
    include_usage: bool = False


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = Field(min_length=1)
    messages: list[Message] = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, gt=0)
    stream: bool = False
    stream_options: StreamOptions | None = None

    def upstream_payload(self) -> dict[str, Any]:
        body = self.model_dump(exclude_none=True, exclude={"model", "stream", "stream_options"})
        for key in _STRIPPED:
            body.pop(key, None)
        return body


@router.post("/v1/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    principal: Annotated[Principal, Depends(require_api_key)],
    session: SessionDep,
):
    gateway: Router = request.app.state.router
    ctx = RequestContext(
        request_id=getattr(request.state, "request_id", None) or new_request_id(),
        api_key_id=principal.key_id,
        alias=body.model,
        payload=body.upstream_payload(),
        stream=body.stream,
        client_wants_usage=bool(body.stream_options and body.stream_options.include_usage),
    )

    # Limits are checked before any upstream call. Order matters: a request rejected
    # by the rate limit must not hold a budget reservation.
    try:
        ctx.strategy = _strategy_override(request)
        await check_rate_limit(session, principal.key_id, principal.rpm_limit)
        deployments = gateway.alias_deployments(ctx.alias)
        routing = gateway.strategy_for(ctx).value
        reserved = await reserve_budget(session, principal.key_id, principal.budget_usd,
                                        worst_case_cost(deployments, ctx.payload))
    except GatewayError as exc:
        await record_rejection(ctx.request_id, ctx.api_key_id, ctx.alias, ctx.stream, exc)
        raise

    async def _settle(c: RequestContext) -> None:
        await settle(principal.key_id, reserved, c.cost)

    ctx.on_done = _settle

    if not body.stream:
        data, deployment = await gateway.complete(ctx)
        return JSONResponse(data, headers={
            "X-Gateway-Deployment": deployment.id, "X-Request-ID": ctx.request_id,
            "X-Gateway-Cache": "hit" if ctx.cache_hit else "miss",
            ROUTING_HEADER: routing,
        })

    opened = await gateway.open_stream(ctx)
    return StreamingResponse(
        gateway.relay(opened),
        media_type="text/event-stream",
        headers={
            "X-Gateway-Deployment": opened.deployment.id,
            "X-Request-ID": ctx.request_id,
            ROUTING_HEADER: routing,
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
