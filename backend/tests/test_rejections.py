"""Requests the gateway refuses before any upstream call are logged too."""

import respx

from app.api.keys import create_key
from app.db.session import get_sessionmaker
from tests.conftest import request_logs
from tests.upstream import UPSTREAM, completion

BODY = {"model": "smart-chat", "max_tokens": 50,
        "messages": [{"role": "user", "content": "Hi"}]}


async def limited(**limits) -> dict[str, str]:
    async with get_sessionmaker()() as s:
        _, secret = await create_key(s, "limited", **limits)
    return {"Authorization": f"Bearer {secret}"}


@respx.mock
async def test_rate_limited_request_is_logged_and_counted(app, client, admin_headers):
    route = respx.post(UPSTREAM).mock(return_value=completion())
    auth = await limited(rpm_limit=1)
    assert (await client.post("/v1/chat/completions", json=BODY, headers=auth)).status_code == 200
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r.status_code == 429 and route.call_count == 1

    rejected = (await client.get("/admin/requests?status=429", headers=admin_headers)).json()
    [row] = rejected["data"]
    assert row["request_id"] == r.headers["X-Request-ID"]
    assert (row["key_name"], row["model"], row["error_type"]) == (
        "limited", "smart-chat", "rate_limit_exceeded")
    assert (row["deployment_id"], row["attempt"], row["cost_usd"]) == (None, 0, "0")

    usage = (await client.get("/admin/usage", headers=admin_headers)).json()
    totals = usage["totals"]
    assert (totals["requests"], totals["errors"], totals["attempts"]) == (2, 1, 1)
    # no deployment failed, so deployment health is unaffected
    assert [d["errors"] for d in usage["deployments"]] == [0]


@respx.mock
async def test_budget_and_bad_requests_are_logged(app, client, auth):
    route = respx.post(UPSTREAM).mock(return_value=completion())
    broke = await limited(budget_usd="0.0000001")
    await client.post("/v1/chat/completions", json=BODY, headers=broke)
    await client.post("/v1/chat/completions", json={**BODY, "model": "x" * 300}, headers=auth)
    await client.post("/v1/chat/completions", json={**BODY, "stream": True},
                      headers={**auth, "X-Gateway-Routing": "random"})
    assert route.call_count == 0
    rows = {r.error_type: r for r in await request_logs()}
    assert {k: r.status_code for k, r in rows.items()} == {
        "budget_exceeded": 429, "model_not_found": 404, "invalid_routing": 400}
    assert len(rows["model_not_found"].model_alias) == 200
    assert rows["invalid_routing"].stream is True
    assert all(r.is_final and r.cost_usd == 0 for r in rows.values())
