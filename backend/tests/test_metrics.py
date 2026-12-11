import re

import respx
from pydantic import SecretStr

from tests.upstream import UPSTREAM, completion, error

BODY = {"model": "smart-chat", "messages": [{"role": "user", "content": "Hi"}]}


def value(text: str, name: str, **labels) -> float:
    """The value of one sample in Prometheus text format, 0 if absent."""
    for line in text.splitlines():
        if not line.startswith(name + "{") and not line.startswith(name + " "):
            continue
        found = dict(re.findall(r'(\w+)="([^"]*)"', line.split(" ")[0]))
        if all(found.get(k) == v for k, v in labels.items()):
            return float(line.rsplit(" ", 1)[1])
    return 0.0


async def scrape(client) -> str:
    r = await client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    return r.text


@respx.mock
async def test_counts_attempts_fallbacks_tokens_and_cost(client, auth):
    def handler(request):
        return error(503) if b"claude" in request.content else completion(usage=(1000, 2000))
    respx.post(UPSTREAM).mock(side_effect=handler)
    before = await scrape(client)

    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r.headers["X-Gateway-Deployment"] == "mistral-medium-3.5"
    after = await scrape(client)

    def delta(name, **labels):
        return value(after, name, **labels) - value(before, name, **labels)

    assert delta("gateway_upstream_attempts_total", deployment="claude-sonnet-5.5",
                 outcome="fallback", status="503") == 1
    assert delta("gateway_upstream_attempts_total", deployment="mistral-medium-3.5",
                 outcome="success", status="200") == 1
    assert delta("gateway_tokens_total", deployment="mistral-medium-3.5",
                 direction="output") == 2000
    # 1000 * $1.50/1M + 2000 * $7.50/1M
    assert round(delta("gateway_cost_usd_total", deployment="mistral-medium-3.5"), 6) == 0.0165
    assert delta("gateway_http_requests_total", method="POST", route="/v1/chat/completions",
                 status="200") == 1
    assert delta("gateway_upstream_latency_seconds_count", deployment="mistral-medium-3.5",
                 stream="false") == 1


@respx.mock
async def test_circuit_and_latency_gauges(app, client, auth):
    app.state.router.breaker.threshold = 1
    respx.post(UPSTREAM).mock(side_effect=lambda r: error(503) if b"claude" in r.content
                              else completion())
    await client.post("/v1/chat/completions", json=BODY, headers=auth)
    text = await scrape(client)
    assert value(text, "gateway_circuit_open", deployment="claude-sonnet-5.5") == 1
    assert value(text, "gateway_circuit_open", deployment="gpt-4o-mini") == 0
    assert ('gateway_deployment_latency_ewma_seconds{deployment="mistral-medium-3.5",'
            'stream="false"}') in text


async def test_metrics_token_is_enforced_when_set(app, client):
    app.state.settings.metrics_token = SecretStr("scrape-me")
    assert (await client.get("/metrics")).status_code == 401
    r = await client.get("/metrics", headers={"Authorization": "Bearer scrape-me"})
    assert r.status_code == 200 and "gateway_http_requests_total" in r.text
