from decimal import Decimal

import httpx
import respx

CATALOG = "https://upstream.test/v1/catalog/models/"


@respx.mock
async def test_sync_updates_prices_and_keeps_missing_ones(app, client, admin_headers):
    def handler(request: httpx.Request):
        model = request.url.path.removeprefix("/v1/catalog/models/")
        if model == "anthropic/claude-sonnet-5.5":
            return httpx.Response(200, json={"id": model, "input_price_per_1m": 2.5,
                                             "output_price_per_1m": 12.0})
        if model == "openai/gpt-4o-mini":  # same as catalog.yaml
            return httpx.Response(200, json={"id": model, "input_price_per_1m": 0.15,
                                             "output_price_per_1m": 0.6})
        return httpx.Response(404, json={"error": {"message": "not found"}})

    route = respx.get(url__startswith=CATALOG).mock(side_effect=handler)
    r = await client.post("/admin/catalog/sync-prices", headers=admin_headers)
    assert r.status_code == 200
    report = {x["deployment_id"]: x["status"] for x in r.json()["data"]}
    assert report["claude-sonnet-5.5"] == "updated"
    assert report["gpt-4o-mini"] == "unchanged"
    assert report["mistral-medium-3.5"] == "kept (not found)"
    # each distinct upstream model is fetched once, though gpt-4o-mini is in two aliases
    assert route.call_count == 5

    d = app.state.catalog.get("smart-chat").deployments[0]
    assert d.input_price_per_1m == Decimal("2.5") and d.output_price_per_1m == Decimal("12.0")


@respx.mock
async def test_sync_survives_an_unreachable_catalog(app, client, admin_headers):
    respx.get(url__startswith=CATALOG).mock(side_effect=httpx.ConnectError("down"))
    r = await client.post("/admin/catalog/sync-prices", headers=admin_headers)
    assert r.status_code == 200
    assert {x["status"] for x in r.json()["data"]} == {"kept (not found)"}
    assert app.state.catalog.get("smart-chat").deployments[0].input_price_per_1m == Decimal("2.00")
