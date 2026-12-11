"""Load test (or smoke test) the gateway with concurrent chat completions.

  python -m loadtest.run --url http://localhost:8001 --key gw-... --requests 2000 --concurrency 50

With --create-key NAME it creates a gateway key directly in the database (needs
DATABASE_URL, so run it inside the api image) and revokes it at the end.

It reports throughput, latency percentiles, time to first token for streams, which
deployments answered, and, from /metrics, the gateway's own overhead: the time a
request spent in the gateway minus the time spent waiting on the upstream.
"""

import argparse
import asyncio
import json
import os
import random
import re
import statistics
import time
from collections import Counter
from dataclasses import dataclass

import httpx


@dataclass
class Result:
    status: int
    seconds: float
    ttft: float | None
    deployment: str | None
    stream: bool
    error: str | None = None


def pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    values = sorted(values)
    k = max(0, min(len(values) - 1, round(p / 100 * len(values)) - 1))
    return values[k]


def metric_sums(text: str) -> dict[str, float]:
    """Totals of the few /metrics series used for the overhead estimate."""
    out: dict[str, float] = Counter()
    for line in text.splitlines():
        m = re.match(r'^(\w+)\{([^}]*)\} ([0-9.eE+-]+)$', line)
        if not m:
            continue
        name, labels, value = m.group(1), m.group(2), float(m.group(3))
        if name.startswith("gateway_http_request_duration_seconds_") and \
                'route="/v1/chat/completions"' in labels and 'method="POST"' in labels:
            out["http_" + name.rsplit("_", 1)[1]] += value
        elif name.startswith("gateway_upstream_latency_seconds_"):
            out["upstream_" + name.rsplit("_", 1)[1]] += value
        elif name == "gateway_upstream_attempts_total":
            outcome = re.search(r'outcome="(\w+)"', labels).group(1)
            out["attempts_" + outcome] += value
    return out


async def one(client: httpx.AsyncClient, url: str, headers: dict, model: str, stream: bool,
              max_tokens: int) -> Result:
    body = {"model": model, "stream": stream, "max_tokens": max_tokens,
            # a different prompt each time, so the response cache never answers
            "messages": [{"role": "user",
                          "content": f"Reply with one short sentence. #{random.random()}"}]}
    started = time.perf_counter()
    ttft = None
    try:
        if not stream:
            r = await client.post(url, json=body, headers=headers)
            err = None if r.status_code == 200 else r.text[:200]
            return Result(r.status_code, time.perf_counter() - started, None,
                          r.headers.get("x-gateway-deployment"), False, err)
        async with client.stream("POST", url, json=body, headers=headers) as r:
            err = None
            if r.status_code != 200:
                err = (await r.aread()).decode(errors="replace")[:200]
            async for line in r.aiter_lines() if r.status_code == 200 else _empty():
                if not line.startswith("data:"):
                    continue
                if ttft is None:
                    ttft = time.perf_counter() - started
                data = line[5:].strip()
                if data != "[DONE]" and '"error"' in data:
                    err = data[:200]
            status = r.status_code
            if status == 200 and err:
                status = 502  # an error event inside an accepted stream
            return Result(status, time.perf_counter() - started, ttft,
                          r.headers.get("x-gateway-deployment"), True, err)
    except httpx.HTTPError as exc:
        return Result(0, time.perf_counter() - started, ttft, None, stream,
                      f"{type(exc).__name__}: {exc}")


async def _empty():
    return
    yield


async def wait_ready(client: httpx.AsyncClient, base: str, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if (await client.get(f"{base}/healthz")).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            raise SystemExit(f"gateway at {base} is not answering /healthz")
        await asyncio.sleep(1)


async def create_key(name: str) -> tuple[object, str]:
    from app.api.keys import create_key as create
    from app.core.config import get_settings
    from app.db.session import get_sessionmaker, init_engine
    init_engine(get_settings().database_url)
    async with get_sessionmaker()() as s:
        key, secret = await create(s, name)
    return key.id, secret


async def revoke_key(key_id) -> None:
    from datetime import UTC, datetime

    from app.db.models import ApiKey
    from app.db.session import dispose_engine, get_sessionmaker
    async with get_sessionmaker()() as s:
        key = await s.get(ApiKey, key_id)
        key.revoked_at = datetime.now(UTC)
        await s.commit()
    await dispose_engine()


async def main(args: argparse.Namespace) -> None:
    base = args.url.rstrip("/")
    limits = httpx.Limits(max_connections=args.concurrency + 5,
                          max_keepalive_connections=args.concurrency + 5)
    async with httpx.AsyncClient(timeout=args.timeout, limits=limits) as client:
        await wait_ready(client, base)
        key_id, key = None, args.key or os.environ.get("GATEWAY_API_KEY")
        if args.create_key:
            key_id, key = await create_key(args.create_key)
        if not key:
            raise SystemExit("pass --key, set GATEWAY_API_KEY or use --create-key")
        headers = {"Authorization": f"Bearer {key}"}
        if args.routing:
            headers["X-Gateway-Routing"] = args.routing
        if args.metrics_token:
            metrics_headers = {"Authorization": f"Bearer {args.metrics_token}"}
        else:
            metrics_headers = {}

        async def scrape() -> dict[str, float] | None:
            try:
                r = await client.get(f"{base}/metrics", headers=metrics_headers)
                return metric_sums(r.text) if r.status_code == 200 else None
            except httpx.HTTPError:
                return None

        models = [m.strip() for m in args.model.split(",") if m.strip()]
        before = await scrape()
        queue: asyncio.Queue[int] = asyncio.Queue()
        for i in range(args.requests):
            queue.put_nowait(i)
        results: list[Result] = []

        async def worker() -> None:
            while True:
                try:
                    i = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                stream = random.random() < args.stream_ratio
                results.append(await one(client, f"{base}/v1/chat/completions", headers,
                                         models[i % len(models)], stream, args.max_tokens))

        print(f"{args.requests} requests to {base}, concurrency {args.concurrency}, "
              f"models {', '.join(models)}, {args.stream_ratio:.0%} streamed"
              + (f", routing {args.routing}" if args.routing else ""), flush=True)
        started = time.perf_counter()
        await asyncio.gather(*[worker() for _ in range(args.concurrency)])
        elapsed = time.perf_counter() - started
        after = await scrape()
        try:
            if key_id is not None:
                await revoke_key(key_id)
        except Exception as exc:  # report, but keep the results
            print(f"could not revoke the temporary key: {exc}")

    report(args, results, elapsed, before, after)
    if args.fail_on_errors and any(r.status != 200 for r in results):
        raise SystemExit(1)


def report(args, results: list[Result], elapsed: float, before, after) -> None:
    ok = [r for r in results if r.status == 200]
    plain = [r.seconds for r in ok if not r.stream]
    streamed = [r for r in ok if r.stream]
    ms = 1000

    def line(label: str, values: list[float]) -> None:
        if values:
            print(f"  {label:<22} p50 {pct(values, 50) * ms:7.0f} ms   p90 "
                  f"{pct(values, 90) * ms:7.0f} ms   p99 {pct(values, 99) * ms:7.0f} ms   "
                  f"max {max(values) * ms:7.0f} ms")

    print()
    print(f"Finished in {elapsed:.1f} s: {len(results) / elapsed:.1f} requests/s, "
          f"{len(ok)} ok, {len(results) - len(ok)} failed")
    print("Status codes:", dict(sorted(Counter(r.status for r in results).items())))
    print("Answered by: ", dict(Counter(r.deployment for r in ok).most_common()))
    print("Latency, as the client sees it:")
    line("non-streamed", plain)
    line("streamed, first token", [r.ttft for r in streamed if r.ttft is not None])
    line("streamed, whole stream", [r.seconds for r in streamed])
    if before is not None and after is not None:
        d = {k: after.get(k, 0) - before.get(k, 0) for k in set(after) | set(before)}
        count = d.get("http_count", 0)
        if count:
            overhead = (d.get("http_sum", 0) - d.get("upstream_sum", 0)) / count
            print(f"Gateway overhead (from /metrics): {overhead * ms:.1f} ms per request on "
                  f"average (time in the gateway minus time waiting on the upstream, "
                  f"fallback waits included as upstream time)")
        print("Upstream attempts:", {k.removeprefix("attempts_"): int(v)
                                    for k, v in sorted(d.items())
                                    if k.startswith("attempts_") and v})
    failures = [r.error for r in results if r.error][:3]
    if failures:
        print("Sample errors:")
        for e in failures:
            print("  ", e)
    if plain:
        print(f"(mean non-streamed latency {statistics.mean(plain) * ms:.0f} ms)")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default="http://localhost:8001")
    p.add_argument("--key", help="gateway API key (or GATEWAY_API_KEY)")
    p.add_argument("--create-key", metavar="NAME",
                   help="create a temporary key in the database and revoke it at the end")
    p.add_argument("--model", default="fast-chat,smart-chat",
                   help="alias, or a comma-separated list used in turn")
    p.add_argument("--requests", type=int, default=1000)
    p.add_argument("--concurrency", type=int, default=50)
    p.add_argument("--stream-ratio", type=float, default=0.3)
    p.add_argument("--max-tokens", type=int, default=40)
    p.add_argument("--routing", help="send X-Gateway-Routing (priority, cheapest, "
                                     "lowest_latency)")
    p.add_argument("--timeout", type=float, default=120)
    p.add_argument("--metrics-token", default=os.environ.get("METRICS_TOKEN"))
    p.add_argument("--fail-on-errors", action="store_true")
    return p.parse_args()


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
