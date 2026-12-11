import json
from decimal import Decimal

import respx

from tests.conftest import request_logs
from tests.upstream import UPSTREAM, completion, error

BODY = {"model": "smart-chat", "messages": [{"role": "user", "content": "Hi"}]}


@respx.mock
async def test_non_stream_success_records_usage(client, auth):
    route = respx.post(UPSTREAM).mock(return_value=completion(usage=(1000, 2000)))
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)

    assert r.status_code == 200
    assert r.headers["X-Gateway-Deployment"] == "claude-sonnet-5.5"
    assert r.json()["usage"]["prompt_tokens"] == 1000
    sent = json.loads(route.calls[0].request.content)
    assert sent["model"] == "anthropic/claude-sonnet-5.5"
    assert route.calls[0].request.headers["authorization"] == "Bearer sk-test-upstream"

    [row] = await request_logs()
    assert (row.status_code, row.is_final, row.input_tokens, row.output_tokens) == (
        200, True, 1000, 2000)
    # 1000 * $2/1M + 2000 * $10/1M
    assert row.cost_usd == Decimal("0.022")
    assert row.usage_estimated is False


@respx.mock
async def test_routing_params_are_not_forwarded(client, auth):
    route = respx.post(UPSTREAM).mock(return_value=completion())
    body = {**BODY, "models": ["a/b"], "route": "fallback", "temperature": 0.2,
            "max_tokens": 50}
    await client.post("/v1/chat/completions", json=body, headers=auth)
    sent = json.loads(route.calls[0].request.content)
    assert "models" not in sent and "route" not in sent
    assert sent["temperature"] == 0.2 and sent["max_tokens"] == 50


async def test_unknown_model_is_404(client, auth):
    r = await client.post("/v1/chat/completions", json={**BODY, "model": "nope"}, headers=auth)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "model_not_found"
    assert r.json()["error"]["param"] == "model"


async def test_validation_error_is_openai_shaped(client, auth):
    r = await client.post("/v1/chat/completions", json={"model": "smart-chat"}, headers=auth)
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "invalid_request_error"
    assert r.json()["error"]["param"] == "messages"


@respx.mock
async def test_upstream_400_passes_through_without_retry(client, auth):
    route = respx.post(UPSTREAM).mock(return_value=error(400, "invalid_request", "bad param"))
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r.status_code == 400
    assert r.json()["error"]["message"] == "bad param"
    assert route.call_count == 1
