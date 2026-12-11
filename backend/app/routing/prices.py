"""Price sync: load deployment prices from KodikRouter's public catalog
(GET /v1/catalog/models/{model}: input_price_per_1m, output_price_per_1m)
instead of relying only on the numbers typed into catalog.yaml.

Prices are updated in memory for the running process; catalog.yaml stays the
fallback when the catalog is unreachable or a model is missing from it.
"""

import asyncio
import logging
from decimal import Decimal
from urllib.parse import quote

import httpx

from app.routing.catalog import Catalog

log = logging.getLogger("gateway.prices")


async def fetch_price(client: httpx.AsyncClient, base_url: str,
                      model: str) -> tuple[Decimal, Decimal] | None:
    url = f"{base_url.rstrip('/')}/catalog/models/{quote(model, safe='/:')}"
    try:
        r = await client.get(url, timeout=10)
    except httpx.HTTPError as exc:
        log.warning("price sync: %s unreachable (%s)", model, type(exc).__name__)
        return None
    if r.status_code != 200:
        log.warning("price sync: %s -> HTTP %s", model, r.status_code)
        return None
    data = r.json()
    try:
        return (Decimal(str(data["input_price_per_1m"])),
                Decimal(str(data["output_price_per_1m"])))
    except (KeyError, TypeError, ArithmeticError):
        log.warning("price sync: %s has no token prices", model)
        return None


async def sync_prices(catalog: Catalog, client: httpx.AsyncClient, base_url: str,
                      provider: str = "kodikrouter") -> list[dict]:
    """Fetch every distinct upstream model once and update all deployments using it."""
    deployments = [d for m in catalog.aliases() for d in m.deployments if d.provider == provider]
    models = sorted({d.model for d in deployments})
    prices = dict(zip(models, await asyncio.gather(
        *[fetch_price(client, base_url, m) for m in models]), strict=True))

    report = []
    for d in deployments:
        new = prices.get(d.model)
        old = (d.input_price_per_1m, d.output_price_per_1m)
        changed = new is not None and new != old
        if changed:
            d.input_price_per_1m, d.output_price_per_1m = new
        report.append({
            "deployment_id": d.id, "model": d.model,
            "old": {"input": str(old[0]), "output": str(old[1])},
            "new": {"input": str(new[0]), "output": str(new[1])} if new else None,
            "status": "updated" if changed else ("unchanged" if new else "kept (not found)"),
        })
    return report
