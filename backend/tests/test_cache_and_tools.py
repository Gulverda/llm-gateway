import json

import respx

from tests.conftest import request_logs
from tests.upstream import UPSTREAM, completion, default_stream

BODY = {"model": "smart-chat", "temperature": 0,
        "messages": [{"role": "user", "content": "What is 2+2?"}]}


@respx.mock
async def test_identical_temperature_zero_request_is_served_from_cache(client, auth):
    route = respx.post(UPSTREAM).mock(return_value=completion("4", usage=(10, 1)))
    r1 = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    r2 = await client.post("/v1/chat/completions", json=BODY, headers=auth)

    assert route.call_count == 1
    assert r1.headers["X-Gateway-Cache"] == "miss" and r2.headers["X-Gateway-Cache"] == "hit"
    assert r2.json() == r1.json()
    assert r2.headers["X-Gateway-Deployment"] == "claude-sonnet-5.5"
    miss, hit = sorted(await request_logs(), key=lambda x: x.created_at)
    assert miss.cost_usd > 0
    assert (hit.provider, hit.deployment_id, hit.cost_usd) == ("cache", "claude-sonnet-5.5", 0)


@respx.mock
async def test_no_cache_for_other_temperatures_or_streams(client, auth):
    route = respx.post(UPSTREAM).mock(return_value=completion())
    for _ in range(2):
        await client.post("/v1/chat/completions", json={**BODY, "temperature": 0.5},
                          headers=auth)
    assert route.call_count == 2
    stream = respx.post(UPSTREAM).mock(side_effect=lambda req: default_stream())
    before = stream.call_count
    for _ in range(2):
        await client.post("/v1/chat/completions", json={**BODY, "stream": True}, headers=auth)
    assert stream.call_count - before == 2


@respx.mock
async def test_tool_calls_pass_through(client, auth):
    tool_call = {"id": "call_1", "type": "function",
                 "function": {"name": "get_weather", "arguments": "{\"city\": \"Tbilisi\"}"}}
    upstream = completion(content=None)
    body = json.loads(upstream.content)
    body["choices"][0]["message"]["tool_calls"] = [tool_call]
    body["choices"][0]["finish_reason"] = "tool_calls"
    route = respx.post(UPSTREAM).mock(return_value=type(upstream)(200, json=body))

    tools = [{"type": "function", "function": {
        "name": "get_weather", "parameters": {"type": "object",
                                              "properties": {"city": {"type": "string"}}}}}]
    messages = [
        {"role": "user", "content": "Weather in Tbilisi?"},
    ]
    r = await client.post("/v1/chat/completions", headers=auth, json={
        "model": "smart-chat", "messages": messages, "tools": tools, "tool_choice": "auto"})
    assert r.json()["choices"][0]["message"]["tool_calls"] == [tool_call]
    sent = json.loads(route.calls[0].request.content)
    assert sent["tools"] == tools and sent["tool_choice"] == "auto"

    # the follow-up turn with the tool result is accepted and forwarded as is
    follow = messages + [
        {"role": "assistant", "content": None, "tool_calls": [tool_call]},
        {"role": "tool", "tool_call_id": "call_1", "content": "{\"temp\": 7}"},
    ]
    r = await client.post("/v1/chat/completions", headers=auth, json={
        "model": "smart-chat", "messages": follow, "tools": tools})
    assert r.status_code == 200
    sent = json.loads(route.calls[1].request.content)
    assert sent["messages"][1]["tool_calls"] == [tool_call]
    assert sent["messages"][2]["tool_call_id"] == "call_1"
