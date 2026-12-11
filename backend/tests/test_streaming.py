import json

import httpx
import respx

from tests.conftest import request_logs
from tests.upstream import UPSTREAM, chunk, default_stream, error, sse, usage_chunk

BODY = {"model": "smart-chat", "stream": True,
        "messages": [{"role": "user", "content": "Hi"}]}


def events(text: str):
    out = []
    for block in text.strip().split("\n\n"):
        data = block.removeprefix("data: ")
        out.append(data if data == "[DONE]" else json.loads(data))
    return out


@respx.mock
async def test_stream_relays_chunks_and_records_usage(client, auth):
    route = respx.post(UPSTREAM).mock(return_value=default_stream())
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)

    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["X-Gateway-Deployment"] == "claude-sonnet-4"
    evs = events(r.text)
    assert evs[-1] == "[DONE]"
    text = "".join(e["choices"][0]["delta"].get("content", "") for e in evs[:-1])
    assert text == "Hello"
    # The client did not ask for usage, so the usage-only chunk is not forwarded...
    assert not any("usage" in e for e in evs[:-1])
    # ...but the gateway asked the upstream for it, and recorded it.
    sent = json.loads(route.calls[0].request.content)
    assert sent["stream"] is True and sent["stream_options"] == {"include_usage": True}
    [row] = await request_logs()
    assert (row.stream, row.status_code, row.input_tokens, row.output_tokens) == (
        True, 200, 10, 3)
    assert row.usage_estimated is False and row.cost_usd > 0


@respx.mock
async def test_stream_forwards_usage_when_client_asks(client, auth):
    respx.post(UPSTREAM).mock(return_value=default_stream())
    body = {**BODY, "stream_options": {"include_usage": True}}
    r = await client.post("/v1/chat/completions", json=body, headers=auth)
    evs = events(r.text)
    assert evs[-2]["usage"]["completion_tokens"] == 3


@respx.mock
async def test_stream_falls_back_before_first_chunk(client, auth):
    calls = []

    def handler(request: httpx.Request):
        calls.append(json.loads(request.content)["model"])
        return error(429, "rate_limited") if len(calls) == 1 else default_stream()

    respx.post(UPSTREAM).mock(side_effect=handler)
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)

    assert r.headers["X-Gateway-Deployment"] == "mistral-large"
    assert events(r.text)[-1] == "[DONE]"
    first, second = await request_logs()
    assert (first.status_code, first.is_final) == (429, False)
    assert (second.status_code, second.input_tokens) == (200, 10)


@respx.mock
async def test_error_as_first_event_still_falls_back(client, auth):
    first_err = sse({"error": {"code": "provider_error", "message": "overloaded"}}, done=False)
    respx.post(UPSTREAM).mock(side_effect=[first_err, default_stream()])
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r.headers["X-Gateway-Deployment"] == "mistral-large"
    assert "error" not in r.text


@respx.mock
async def test_mid_stream_error_is_forwarded_and_partial_usage_billed(client, auth):
    respx.post(UPSTREAM).mock(return_value=sse(
        chunk(role="assistant", content="Hel"), chunk("lo wor"),
        {"error": {"code": "provider_error", "message": "upstream died"}}, done=False))
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)

    evs = events(r.text)
    assert evs[-1]["error"]["message"] == "upstream died"
    assert "[DONE]" not in evs
    [row] = await request_logs()
    assert row.status_code == 502 and row.error_type == "provider_error"
    assert row.usage_estimated is True and row.output_tokens == 3  # ceil(len("Hello wor") / 4)


@respx.mock
async def test_stream_without_done_is_reported(client, auth):
    respx.post(UPSTREAM).mock(return_value=sse(chunk("Hi"), usage_chunk(), done=False))
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert events(r.text)[-1]["error"]["code"] == "stream_truncated"
    [row] = await request_logs()
    assert row.status_code == 502 and row.output_tokens == 3  # usage was received
