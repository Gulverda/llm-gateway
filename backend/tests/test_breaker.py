import respx

from app.routing.breaker import CircuitBreaker
from tests.conftest import request_logs
from tests.upstream import UPSTREAM, completion, error

BODY = {"model": "smart-chat", "messages": [{"role": "user", "content": "Hi"}]}


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_opens_after_threshold_and_probes_after_cooldown():
    clock = Clock()
    b = CircuitBreaker(threshold=2, cooldown_seconds=10, clock=clock)
    b.record_failure("d")
    assert b.allow("d")
    b.record_failure("d")
    assert b.state("d") == "open" and not b.allow("d")

    clock.now = 10
    assert b.state("d") == "half_open"
    assert b.allow("d")          # one probe
    assert not b.allow("d")      # not two at once
    b.record_failure("d")        # probe failed: open again for a full cooldown
    assert b.state("d") == "open"

    clock.now = 20
    assert b.allow("d")
    b.record_success("d")
    assert b.state("d") == "closed" and b.allow("d")


@respx.mock
async def test_open_circuit_skips_the_deployment(app, client, auth, admin_headers):
    app.state.router.breaker.threshold = 2
    route = respx.post(UPSTREAM).mock(return_value=completion())
    await client.put("/admin/faults/claude-sonnet-5.5", json={"status": 503},
                     headers=admin_headers)
    for _ in range(2):
        await client.post("/v1/chat/completions", json=BODY, headers=auth)
    await client.delete("/admin/faults/claude-sonnet-5.5", headers=admin_headers)

    # The fault is gone, but the circuit is open: claude is not even tried.
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r.headers["X-Gateway-Deployment"] == "mistral-medium-3.5"
    assert len([x for x in await request_logs() if x.deployment_id == "claude-sonnet-5.5"]) == 2
    assert route.call_count == 3

    cat = (await client.get("/admin/catalog", headers=admin_headers)).json()["data"]
    claude = next(d for d in cat[0]["deployments"] if d["id"] == "claude-sonnet-5.5")
    assert claude["circuit"]["state"] == "open"


@respx.mock
async def test_all_open_still_tries_everything(app, client, auth):
    app.state.router.breaker.threshold = 1
    respx.post(UPSTREAM).mock(return_value=error(503))
    await client.post("/v1/chat/completions", json=BODY, headers=auth)
    route = respx.post(UPSTREAM).mock(return_value=completion())
    before = route.call_count  # respx reuses the route object, so count from here
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r.status_code == 200 and route.call_count - before == 1


@respx.mock
async def test_400_does_not_trip_the_breaker(app, client, auth):
    app.state.router.breaker.threshold = 1
    respx.post(UPSTREAM).mock(return_value=error(400, "invalid_request"))
    await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert app.state.router.breaker.state("claude-sonnet-5.5") == "closed"
