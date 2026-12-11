"""Per-key rate limits and spending caps, safe under concurrent requests.

Rate limit: a counter per key per minute, incremented with one atomic upsert
(INSERT ... ON CONFLICT DO UPDATE ... RETURNING). The database serialises the
increments, so N concurrent requests can never all see "count < limit".

Budget: before a request starts, its worst-case cost is reserved with a single
conditional UPDATE (spent + reserved + this <= budget). When it ends, the
reservation is released and the real cost is added to spent. Concurrent requests
therefore cannot overshoot the cap together.
"""

import time
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import or_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import GatewayError
from app.db.models import ApiKey, RateWindow
from app.db.session import get_sessionmaker
from app.routing.catalog import Deployment
from app.usage.cost import compute_cost
from app.usage.tokens import estimate_tokens, messages_text

# Output tokens assumed for the reservation when the request sets no max_tokens.
DEFAULT_OUTPUT_RESERVE = 1024


async def check_rate_limit(session: AsyncSession, key_id: uuid.UUID, rpm: int | None) -> None:
    if not rpm:
        return
    now = time.time()
    window = int(now // 60)
    insert = pg_insert if session.bind.dialect.name == "postgresql" else sqlite_insert
    stmt = (
        insert(RateWindow)
        .values(api_key_id=key_id, window_minute=window, count=1)
        .on_conflict_do_update(index_elements=["api_key_id", "window_minute"],
                               set_={"count": RateWindow.count + 1})
        .returning(RateWindow.count)
    )
    count = (await session.execute(stmt)).scalar_one()
    await session.commit()
    if count > rpm:
        retry_after = max(1, int(60 - now % 60))
        raise GatewayError(429, f"Rate limit reached: {rpm} requests per minute for this key.",
                           code="rate_limit_exceeded",
                           headers={"Retry-After": str(retry_after)})


def worst_case_cost(deployments: list[Deployment], payload: dict[str, Any]) -> Decimal:
    """Upper bound for one request: the priciest deployment, prompt estimate plus max output."""
    prompt = estimate_tokens(messages_text(payload.get("messages", [])))
    output = int(payload.get("max_tokens") or DEFAULT_OUTPUT_RESERVE)
    worst = max(
        compute_cost(d, prompt, output) for d in deployments
    ) if deployments else Decimal("0")
    # Fallback can call several deployments; failed attempts cost nothing unless a
    # stream breaks halfway, which is already covered by the max over deployments.
    return worst


async def reserve_budget(session: AsyncSession, key_id: uuid.UUID, budget: Decimal | None,
                         amount: Decimal) -> Decimal:
    if budget is None:
        return Decimal("0")
    result = await session.execute(
        update(ApiKey)
        .where(ApiKey.id == key_id,
               or_(ApiKey.budget_usd.is_(None),
                   ApiKey.spent_usd + ApiKey.reserved_usd + amount <= ApiKey.budget_usd))
        .values(reserved_usd=ApiKey.reserved_usd + amount)
    )
    await session.commit()
    if result.rowcount == 0:
        raise GatewayError(
            429, f"Spending cap of ${budget.normalize()} reached for this key "
            f"(this request could cost up to ${amount.normalize()}).",
            type_="insufficient_quota", code="budget_exceeded",
        )
    return amount


async def settle(key_id: uuid.UUID, reserved: Decimal, actual: Decimal) -> None:
    """Release the reservation and record what the request really cost."""
    async with get_sessionmaker()() as session:
        await session.execute(
            update(ApiKey).where(ApiKey.id == key_id).values(
                reserved_usd=ApiKey.reserved_usd - reserved,
                spent_usd=ApiKey.spent_usd + actual,
            )
        )
        await session.commit()

