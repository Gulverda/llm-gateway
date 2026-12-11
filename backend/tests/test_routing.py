import json
from decimal import Decimal

import pytest
import respx

from app.routing.catalog import Deployment, Strategy, parse_catalog
from app.routing.strategy import LatencyTracker, estimated_cost, order
from tests.upstream import UPSTREAM, completion, error

SMART = {"model": "smart-chat", "max_tokens": 50,
         "messages": [{"role": "user", "content": "Hi"}]}
FAST = {**SMART, "model": "fast-chat"}


def dep(id_, inp, out):
    return Deployment(id=id_, provider="p", model=id_, input_price_per_1m=inp,
                      output_price_per_1m=out)


def sent_models(route):
    return [json.loads(c.request.content)["model"] for c in route.calls]


def test_cheapest_uses_the_request_size():
    long_prompt = {"messages": [{"role": "user", "content": "x" * 40_000}], "max_tokens": 10}
    short_prompt = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 4000}
    cheap_input = dep("cheap-input", "0.10", "5.00")
    cheap_output = dep("cheap-output", "2.00", "0.50")
    both = [cheap_output, cheap_input]
    # a long prompt and a short answer: input price dominates, and the other way round
    assert [d.id for d in order(both, Strategy.CHEAPEST, long_prompt, False,
                                LatencyTracker())][0] == "cheap-input"
    assert [d.id for d in order(both, Strategy.CHEAPEST, short_prompt, False,
                                LatencyTracker())][0] == "cheap-output"
    assert estimated_cost(cheap_input, short_prompt) > Decimal(0)


def test_lowest_latency_measures_unknown_deployments_first_then_sorts():
    a, b, c = dep("a", 1, 1), dep("b", 1, 1), dep("c", 1, 1)
    t = LatencyTracker(alpha=0.5)
    t.observe("a", False, 900)
    t.observe("b", False, 100)
    assert [d.id for d in order([a, b, c], Strategy.LOWEST_LATENCY, {}, False, t)] == \
        ["c", "b", "a"]
    t.observe("c", False, 500)
    assert [d.id for d in order([a, b, c], Strategy.LOWEST_LATENCY, {}, False, t)] == \
        ["b", "c", "a"]
    # streams are measured apart (time to first event), so nothing is known for them yet
    assert [d.id for d in order([a, b, c], Strategy.LOWEST_LATENCY, {}, True, t)] == \
        ["a", "b", "c"]
    t.observe("b", False, 1100)  # EWMA: 0.5 * 1100 + 0.5 * 100
    assert t.get("b", False) == 600


def test_catalog_routing_defaults_to_priority_and_accepts_dashes():
    cat = parse_catalog({"models": {
        "x": {"deployments": [{"id": "d", "provider": "p", "model": "m",
                               "input_price_per_1m": 1, "output_price_per_1m": 1}]},
        "y": {"routing": "lowest-latency", "deployments": [
            {"id": "d", "provider": "p", "model": "m",
             "input_price_per_1m": 1, "output_price_per_1m": 1}]},
    }})
    assert cat.get("x").routing is Strategy.PRIORITY
    assert cat.get("y").routing is Strategy.LOWEST_LATENCY
    with pytest.raises(ValueError):
        parse_catalog({"models": {"z": {"routing": "random", "deployments": [
            {"id": "d", "provider": "p", "model": "m",
             "input_price_per_1m": 1, "output_price_per_1m": 1}]}}})


@respx.mock
async def test_header_picks_the_cheapest_deployment(client, auth):
    route = respx.post(UPSTREAM).mock(return_value=completion())
    r = await client.post("/v1/chat/completions", json=SMART,
                          headers={**auth, "X-Gateway-Routing": "cheapest"})
    assert r.status_code == 200
    assert r.headers["X-Gateway-Deployment"] == "gpt-4o-mini"
    assert r.headers["X-Gateway-Routing"] == "cheapest"
    assert sent_models(route) == ["openai/gpt-4o-mini"]


@respx.mock
async def test_cheapest_still_falls_back_in_price_order(client, auth):
    def handler(request):
        model = json.loads(request.content)["model"]
        return error(503) if model == "openai/gpt-4o-mini" else completion(model=model)
    route = respx.post(UPSTREAM).mock(side_effect=handler)
    r = await client.post("/v1/chat/completions", json=SMART,
                          headers={**auth, "X-Gateway-Routing": "cheapest"})
    assert r.headers["X-Gateway-Deployment"] == "mistral-medium-3.5"
    assert sent_models(route) == ["openai/gpt-4o-mini", "mistralai/mistral-medium-3-5"]


@respx.mock
async def test_alias_default_is_used_without_a_header(app, client, auth):
    route = respx.post(UPSTREAM).mock(return_value=completion())
    latency = app.state.router.latency
    for d, ms in [("gpt-4o-mini", 800), ("gemma-3-27b", 120), ("qwen3.5-flash", 400)]:
        latency.observe(d, False, ms)
    r = await client.post("/v1/chat/completions", json=FAST, headers=auth)
    assert r.headers["X-Gateway-Routing"] == "lowest_latency"
    assert r.headers["X-Gateway-Deployment"] == "gemma-3-27b"
    assert sent_models(route) == ["google/gemma-3-27b-it"]
    # smart-chat keeps its priority order
    r = await client.post("/v1/chat/completions", json=SMART, headers=auth)
    assert (r.headers["X-Gateway-Routing"], r.headers["X-Gateway-Deployment"]) == (
        "priority", "claude-sonnet-5.5")


@respx.mock
async def test_successful_calls_feed_the_latency_tracker(app, client, auth, admin_headers):
    respx.post(UPSTREAM).mock(return_value=completion())
    await client.post("/v1/chat/completions", json=SMART, headers=auth)
    assert app.state.router.latency.get("claude-sonnet-5.5", False) is not None
    cat = (await client.get("/admin/catalog", headers=admin_headers)).json()["data"]
    smart = next(m for m in cat if m["alias"] == "smart-chat")
    assert smart["routing"] == "priority"
    assert smart["deployments"][0]["latency"]["ms"] is not None


async def test_unknown_strategy_is_a_400(client, auth):
    r = await client.post("/v1/chat/completions", json=SMART,
                          headers={**auth, "X-Gateway-Routing": "random"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_routing"
