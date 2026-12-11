import asyncio
from decimal import Decimal

import respx

from app.api.keys import create_key
from app.db.models import ApiKey
from app.db.session import get_sessionmaker
from tests.upstream import UPSTREAM, completion

BODY = {"model": "fast-chat", "max_tokens": 100,
        "messages": [{"role": "user", "content": "Hi"}]}
# fast-chat routes by latency; the budget arithmetic below assumes gpt-4o-mini answers.
PRIORITY = {"X-Gateway-Routing": "priority"}


async def make_key(**limits) -> tuple[str, str]:
    async with get_sessionmaker()() as s:
        key, secret = await create_key(s, "limited", **limits)
    return str(key.id), secret


async def key_row(key_id: str) -> ApiKey:
    import uuid
    async with get_sessionmaker()() as s:
        return await s.get(ApiKey, uuid.UUID(key_id))


@respx.mock
async def test_rpm_limit_holds_under_concurrency(app, client):
    respx.post(UPSTREAM).mock(return_value=completion())
    _, secret = await make_key(rpm_limit=5)
    auth = {"Authorization": f"Bearer {secret}"}

    results = await asyncio.gather(*[
        client.post("/v1/chat/completions", json=BODY, headers=auth) for _ in range(12)
    ])
    codes = sorted(r.status_code for r in results)
    assert codes.count(200) == 5 and codes.count(429) == 7
    limited = next(r for r in results if r.status_code == 429)
    assert limited.json()["error"]["code"] == "rate_limit_exceeded"
    assert int(limited.headers["Retry-After"]) >= 1


@respx.mock
async def test_budget_holds_under_concurrency_and_settles_real_cost(app, client):
    # gpt-4o-mini is the priciest fast-chat deployment: $0.15 in / $0.60 out per 1M.
    # Worst case per request: 1 prompt token + 100 output tokens = $0.00006015.
    # A $0.0002 cap fits three reservations at once, not four.
    async def slow_upstream(request):
        await asyncio.sleep(0.2)  # keep all requests in flight at the same time
        return completion(usage=(10, 20))

    respx.post(UPSTREAM).mock(side_effect=slow_upstream)
    key_id, secret = await make_key(budget_usd=Decimal("0.0002"))
    auth = {"Authorization": f"Bearer {secret}", **PRIORITY}

    wave = await asyncio.gather(*[
        client.post("/v1/chat/completions", json=BODY, headers=auth) for _ in range(6)
    ])
    ok = [r for r in wave if r.status_code == 200]
    rejected = [r for r in wave if r.status_code == 429]
    assert len(ok) == 3 and len(rejected) == 3
    assert rejected[0].json()["error"]["code"] == "budget_exceeded"
    assert rejected[0].json()["error"]["type"] == "insufficient_quota"

    row = await key_row(key_id)
    # every reservation was released; spent is the real cost: 10*0.15 + 20*0.60 per 1M each
    assert Decimal(str(row.reserved_usd)) == 0
    assert Decimal(str(row.spent_usd)) == Decimal("0.0000135") * len(ok)
    assert Decimal(str(row.spent_usd)) <= Decimal("0.0002")


@respx.mock
async def test_budget_blocks_once_spent(app, client):
    respx.post(UPSTREAM).mock(return_value=completion(usage=(10, 20)))
    key_id, secret = await make_key(budget_usd=Decimal("0.0001"))
    auth = {"Authorization": f"Bearer {secret}", **PRIORITY}
    assert (await client.post("/v1/chat/completions", json=BODY, headers=auth)).status_code == 200
    # spent 0.0000135, worst case of the next is 0.00006015 -> still fits
    assert (await client.post("/v1/chat/completions", json=BODY, headers=auth)).status_code == 200
    # spent 0.000027 + 0.00006015 = 0.00008715 still fits; the 4th will not
    assert (await client.post("/v1/chat/completions", json=BODY, headers=auth)).status_code == 200
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r.status_code == 429 and r.json()["error"]["code"] == "budget_exceeded"


async def test_admin_can_set_and_clear_limits(client, admin_headers):
    created = (await client.post("/admin/keys", json={"name": "x", "rpm_limit": 10,
                                                      "budget_usd": "5"},
                                 headers=admin_headers)).json()
    assert created["rpm_limit"] == 10 and created["budget_usd"] == "5"
    r = await client.patch(f"/admin/keys/{created['id']}", json={"rpm_limit": None},
                           headers=admin_headers)
    assert r.json()["rpm_limit"] is None and r.json()["budget_usd"] == "5"
