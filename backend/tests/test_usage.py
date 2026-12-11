import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.api.keys import create_key
from app.db.models import RequestLog
from app.db.session import get_sessionmaker


def log(key_id, alias, dep, day, status=200, cost="0.001", inp=100, out=50, final=True,
        attempt=1):
    return RequestLog(
        request_id=uuid.uuid4().hex, api_key_id=key_id, model_alias=alias, deployment_id=dep,
        provider="kodikrouter", upstream_model=f"x/{dep}", attempt=attempt, is_final=final,
        stream=False, status_code=status, input_tokens=inp, output_tokens=out,
        cost_usd=Decimal(cost), latency_ms=200,
        created_at=datetime(2026, 12, day, 12, 0, tzinfo=UTC),
    )


@pytest.fixture
async def seeded(app):
    async with get_sessionmaker()() as s:
        k1, _ = await create_key(s, "alpha")
        k2, _ = await create_key(s, "beta")
        s.add_all([
            log(k1.id, "smart-chat", "claude-sonnet-5.5", 1, cost="0.0123456789"),
            # a fallback: failed attempt + final success, same client request
            log(k1.id, "smart-chat", "claude-sonnet-5.5", 2, status=503, cost="0", inp=0, out=0,
                final=False),
            log(k1.id, "smart-chat", "mistral-medium-3.5", 2, cost="0.002", attempt=2),
            log(k2.id, "fast-chat", "gpt-4o-mini", 3, status=429, cost="0", inp=0, out=0),
            log(k2.id, "fast-chat", "gpt-4o-mini", 3, cost="0.0001"),
            log(k2.id, "fast-chat", "gpt-4o-mini", 20, cost="9"),  # outside the range below
        ])
        await s.commit()
    return k1, k2


async def test_totals_and_daily_series(client, admin_headers, seeded):
    r = await client.get("/admin/usage?start=2026-12-01&end=2026-12-04", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    t = body["totals"]
    assert t["requests"] == 4          # final attempts only
    assert t["attempts"] == 5
    assert t["errors"] == 1 and t["error_rate"] == 0.25
    assert Decimal(t["cost_usd"]) == Decimal("0.0144456789")  # exact, no float drift
    assert t["input_tokens"] == 300

    days = {s["bucket"]: s for s in body["series"]}
    assert list(days) == ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
    assert days["2026-12-02"]["requests"] == 1 and days["2026-12-02"]["attempts"] == 2
    assert days["2026-12-04"]["requests"] == 0  # empty day is filled


async def test_filters_by_key_and_model(client, admin_headers, seeded):
    k1, _ = seeded
    q = "start=2026-12-01&end=2026-12-31"
    by_key = (await client.get(f"/admin/usage?{q}&key_id={k1.id}", headers=admin_headers)).json()
    assert by_key["totals"]["requests"] == 2
    by_model = (await client.get(f"/admin/usage?{q}&model=fast-chat",
                                 headers=admin_headers)).json()
    assert by_model["totals"]["requests"] == 3
    assert Decimal(by_model["totals"]["cost_usd"]) == Decimal("9.0001")


async def test_group_by_model_and_key(client, admin_headers, seeded):
    q = "start=2026-12-01&end=2026-12-04"
    models = (await client.get(f"/admin/usage?{q}&group_by=model",
                               headers=admin_headers)).json()["series"]
    assert {m["bucket"]: m["requests"] for m in models} == {"smart-chat": 2, "fast-chat": 2}
    keys = (await client.get(f"/admin/usage?{q}&group_by=key",
                             headers=admin_headers)).json()["series"]
    assert {k["key_name"] for k in keys} == {"alpha", "beta"}


async def test_deployment_error_rates(client, admin_headers, seeded):
    body = (await client.get("/admin/usage?start=2026-12-01&end=2026-12-04",
                             headers=admin_headers)).json()
    health = {d["deployment_id"]: d for d in body["deployments"]}
    assert health["claude-sonnet-5.5"]["error_rate"] == 0.5
    assert health["gpt-4o-mini"]["errors"] == 1 and health["mistral-medium-3.5"]["errors"] == 0


async def test_recent_requests_filters(client, admin_headers, seeded):
    q = "start=2026-12-01&end=2026-12-31"
    all_ = (await client.get(f"/admin/requests?{q}", headers=admin_headers)).json()
    assert all_["total"] == 5 and all_["data"][0]["key_name"] == "beta"
    errors = (await client.get(f"/admin/requests?{q}&status=error",
                               headers=admin_headers)).json()
    assert [d["status_code"] for d in errors["data"]] == [429]
    with_attempts = (await client.get(f"/admin/requests?{q}&attempts=true&status=503",
                                      headers=admin_headers)).json()
    assert with_attempts["total"] == 1 and with_attempts["data"][0]["is_final"] is False


async def test_bad_range_is_400(client, admin_headers):
    r = await client.get("/admin/usage?start=2026-12-05&end=2026-12-01", headers=admin_headers)
    assert r.status_code == 400 and r.json()["error"]["param"] == "start"


async def test_usage_needs_admin(client, auth):
    assert (await client.get("/admin/usage", headers=auth)).status_code == 401
