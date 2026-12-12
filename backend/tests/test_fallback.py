import httpx
import pytest
import respx

from tests.conftest import request_logs
from tests.upstream import UPSTREAM, completion, error

BODY = {"model": "smart-chat", "messages": [{"role": "user", "content": "Hi"}]}


def by_model(responses: dict):
    """Respond per upstream model id; values are a response or an exception."""
    import json

    def handler(request: httpx.Request):
        model = json.loads(request.content)["model"]
        result = responses[model]
        if isinstance(result, Exception):
            raise result
        return result
    return handler


@pytest.mark.parametrize("failure", [
    error(429, "rate_limited"), error(502), error(503, "service_unavailable"),
    error(504, "timeout"), httpx.ReadTimeout("slow"), httpx.ConnectError("down"),
])
@respx.mock
async def test_retryable_errors_fall_back(client, auth, failure):
    route = respx.post(UPSTREAM).mock(side_effect=by_model({
        "anthropic/claude-sonnet-5.5": failure,
        "mistralai/mistral-medium-3-5": completion(model="mistralai/mistral-medium-3-5"),
    }))
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)

    assert r.status_code == 200
    assert r.headers["X-Gateway-Deployment"] == "mistral-medium-3.5"
    assert route.call_count == 2
    first, second = await request_logs()
    assert (first.deployment_id, first.is_final, first.attempt) == ("claude-sonnet-5.5", False, 1)
    assert first.status_code in (429, 502, 503, 504) and first.error_message
    assert (second.deployment_id, second.is_final, second.status_code) == (
        "mistral-medium-3.5", True, 200)
    assert first.request_id == second.request_id


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404])
@respx.mock
async def test_non_retryable_errors_never_fall_back(client, auth, status):
    route = respx.post(UPSTREAM).mock(return_value=error(status, "nope"))
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)

    assert route.call_count == 1
    assert r.status_code == (400 if status == 400 else 502)
    assert "error" in r.json()
    [row] = await request_logs()
    assert row.status_code == status and row.is_final


@respx.mock
async def test_all_deployments_failing_returns_last_error(client, auth):
    route = respx.post(UPSTREAM).mock(return_value=error(503, "service_unavailable"))
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)

    assert route.call_count == 3
    assert r.status_code == 503
    assert r.json()["error"]["type"] == "service_unavailable"
    rows = await request_logs()
    assert [row.is_final for row in rows] == [False, False, True]


@respx.mock
async def test_injected_fault_triggers_fallback(client, auth, admin_headers):
    route = respx.post(UPSTREAM).mock(return_value=completion())
    r = await client.put("/admin/faults/claude-sonnet-5.5", json={"status": 503},
                         headers=admin_headers)
    assert r.status_code == 200

    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r.headers["X-Gateway-Deployment"] == "mistral-medium-3.5"
    assert route.call_count == 1  # the faulted deployment never reached the upstream
    first, _ = await request_logs()
    assert first.error_type == "injected_fault" and first.status_code == 503


@respx.mock
async def test_injected_timeout_and_remaining_count(client, auth, admin_headers):
    respx.post(UPSTREAM).mock(return_value=completion())
    await client.put("/admin/faults/claude-sonnet-5.5", json={"timeout": True, "remaining": 1},
                     headers=admin_headers)

    r1 = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    r2 = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r1.headers["X-Gateway-Deployment"] == "mistral-medium-3.5"
    assert r2.headers["X-Gateway-Deployment"] == "claude-sonnet-5.5"
    assert (await client.get("/admin/faults", headers=admin_headers)).json()["data"] == []


async def test_fault_on_unknown_deployment_is_404(client, admin_headers):
    r = await client.put("/admin/faults/nope", json={"status": 503}, headers=admin_headers)
    assert r.status_code == 404


@respx.mock
async def test_attempt_chain_is_queryable_by_request_id(client, auth, admin_headers):
    respx.post(UPSTREAM).mock(side_effect=[error(503), completion()])
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    rid = r.headers["X-Request-ID"]
    chain = (await client.get(f"/admin/requests?request_id={rid}&attempts=true",
                              headers=admin_headers)).json()["data"]
    assert [c["deployment_id"] for c in chain] == ["mistral-medium-3.5", "claude-sonnet-5.5"]
    cat = (await client.get("/admin/catalog", headers=admin_headers)).json()["data"]
    assert cat[0]["deployments"][0]["input_price_per_1m"] == "2.00"


# What KodikRouter really returns for a retired model (HTTP 400, generic code).
GONE = error(400, "invalid_request",
             "Провайдер отклонил запрос: anthropic/claude-sonnet-4 is no longer available on "
             "KodikRouter: no provider serves this model anymore. See available models at "
             "https://kodikrouter.ai/billing")


@respx.mock
async def test_model_no_longer_served_falls_back(app, client, auth):
    app.state.router.breaker.threshold = 1
    route = respx.post(UPSTREAM).mock(side_effect=by_model({
        "anthropic/claude-sonnet-5.5": GONE,
        "mistralai/mistral-medium-3-5": completion(model="mistralai/mistral-medium-3-5"),
    }))
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r.status_code == 200
    assert r.headers["X-Gateway-Deployment"] == "mistral-medium-3.5"
    assert route.call_count == 2
    first, _ = await request_logs()
    assert (first.status_code, first.is_final) == (400, False)
    assert "no longer available" in first.error_message
    # it counts against the deployment, so the breaker stops trying it
    assert app.state.router.breaker.state("claude-sonnet-5.5") == "open"


@respx.mock
async def test_every_model_gone_is_a_502_not_the_callers_400(client, auth):
    respx.post(UPSTREAM).mock(return_value=GONE)
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "model_unavailable"


@respx.mock
async def test_ordinary_400_still_reaches_the_client(client, auth):
    route = respx.post(UPSTREAM).mock(
        return_value=error(400, "invalid_request", "max_tokens must be positive"))
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r.status_code == 400
    assert route.call_count == 1


@pytest.mark.parametrize("status,code,message", [
    (404, "model_not_found", "The model does not exist"),
    (404, "not_found", "mistralai/x is no longer available"),
    (400, "invalid_request", "This model is not available with tools"),
])
@respx.mock
async def test_other_model_errors_are_not_retried(client, auth, status, code, message):
    route = respx.post(UPSTREAM).mock(return_value=error(status, code, message))
    r = await client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert r.status_code == (400 if status == 400 else 502)
    assert route.call_count == 1
