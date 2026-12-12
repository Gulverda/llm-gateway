# LLM Gateway and Usage Console

An OpenAI-compatible LLM gateway in FastAPI. It sends chat requests to real models
through [KodikRouter](https://kodikrouter.ru/docs), falls back to the next model when
one fails, and tracks tokens and cost per API key. A React console manages keys, runs
prompts and shows usage.

The acceptance test holds: the official `openai` Python SDK works against the gateway
by changing only `base_url` and `api_key` (see `backend/tests/test_openai_sdk.py`).

## Quick start

Requirements: Docker with Compose v2.24+.

```bash
cp .env.example .env          # then set KODIKROUTER_API_KEY and POSTGRES_PASSWORD
docker compose up --build     # or: make up
```

| What | Where |
| --- | --- |
| Gateway API | http://localhost:8000 (OpenAPI docs at `/docs`) |
| Console | http://localhost:5173 |
| Postgres | inside compose, volume `pgdata` |
| Prometheus metrics | http://localhost:8000/metrics |

On first start the API runs the migrations and the seed script, which prints an
**admin token** and a **demo API key** once:

```bash
docker compose logs api | grep -A3 "Seeded credentials"
```

Sign in to the console with the admin token. If you set `ADMIN_TOKEN` in `.env`, that
token works too. The seed is idempotent: later starts do not create or print new ones.

Tests (no real API calls, the HTTP layer is mocked with respx):

```bash
make test          # in Docker
make test-local    # with a local Python 3.11+
```

## Usage examples

curl:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_API_KEY" -H "Content-Type: application/json" \
  -d '{"model": "smart-chat", "messages": [{"role": "user", "content": "Hi!"}]}' -i
# the X-Gateway-Deployment header names the deployment that answered
```

openai SDK:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="gw-...")
stream = client.chat.completions.create(
    model="smart-chat",
    messages=[{"role": "user", "content": "Count from 1 to 5."}],
    stream=True,
    stream_options={"include_usage": True},
)
for chunk in stream:
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="")
```

More in [`examples/curl.sh`](examples/curl.sh) (including a fallback demo) and
[`examples/sdk_example.py`](examples/sdk_example.py).

## Architecture

```mermaid
flowchart TB
  sdk["openai SDK / curl"] -- "Bearer gateway key" --> pub
  console["React console"] -- "admin token" --> adm
  console -. "playground: gateway key" .-> pub
  subgraph gw["FastAPI gateway"]
    pub["Public API /v1<br/>chat/completions, models"] --> limits["Rate limit + budget<br/>(atomic, per key)"]
    limits --> router["Router<br/>routing strategy, fallback,<br/>circuit breaker, cache"]
    adm["Admin API<br/>keys, usage, faults, catalog"] --> faults["Fault injection"]
    faults --> router
    router --> prov["Provider adapter<br/>(OpenAI-compatible, httpx)"]
    router --> rec["Usage recorder<br/>one row per attempt, Decimal cost"]
  end
  prov --> kr["KodikRouter /v1/chat/completions"]
  rec --> db[("Postgres")]
  adm --> db
```

```
backend/
  app/api/          HTTP layer: chat, models, keys, usage, faults/catalog
  app/core/         settings, auth, OpenAI-format errors, JSON logging, Prometheus metrics
  app/providers/    Provider protocol + OpenAI-compatible provider (KodikRouter)
  app/routing/      catalog loader, router, routing strategies, fallback, circuit breaker,
                    faults, cache, price sync
  app/usage/        cost (Decimal), usage recorder, limits, aggregations
  alembic/          migrations
  catalog.yaml      public aliases -> deployments with prices and a routing strategy
  scripts/seed.py   admin token + demo key
  loadtest/         fake upstream + load/smoke test runner
frontend/           Vite + React + TypeScript console
```

### Request flow

1. `require_api_key` hashes the bearer key and looks it up (SHA-256, never stored in
   plain text). `last_used_at` is updated.
2. Rate limit and budget are checked before any upstream call (see below).
3. The router orders the alias's deployments by its routing strategy (see below), drops
   those whose circuit is open, and calls each through its provider until one succeeds.
4. **Fallback** happens on a timeout, a connection error, HTTP 429/502/503/504, or an
   upstream answer that the model is no longer served (KodikRouter sends that as a 400
   "no longer available ... no provider serves this model"), and only while nothing has
   been sent to the client. Other 400/401/402/403/404 are never retried. If every
   deployment's model is gone, the client gets 502 `model_unavailable`.
   KodikRouter's own `models`, `route` and `kodikrouter/auto` are not used; `models`,
   `route` and `provider` are stripped from client payloads.
5. Every attempt, failed or not, is one row in `request_logs` with key, alias,
   deployment, tokens from the upstream `usage` object, cost, latency, status and error.
   Attempts of one request share a `request_id`; the one the client saw has `is_final`.
   A request the gateway refuses itself (rate limit, budget, unknown model, unknown
   routing strategy) is also one row, with its status and error but no deployment or cost.
6. The response carries `X-Gateway-Deployment`, `X-Gateway-Routing` and `X-Request-ID`.

### Routing strategies

Each alias in `catalog.yaml` has a `routing` strategy that orders its deployments for
every request. The rest of the order is still the fallback chain.

| Strategy | Order |
| --- | --- |
| `priority` (default, `smart-chat`) | catalog order |
| `cheapest` | lowest estimated cost of this request first: prompt estimate at the input price plus `max_tokens` (or 512) at the output price, so a long prompt favours cheap input |
| `lowest_latency` (`fast-chat`) | lowest moving average (EWMA) of recent successful calls first; streams are ranked by time to first event, plain calls by total time; a deployment with no measurement yet goes first so each gets measured |

A client can override the strategy per request with the header
`X-Gateway-Routing: cheapest` (or `priority`, `lowest_latency`); an unknown value is a
400. `/admin/catalog` shows each alias's strategy and each deployment's latency average.

### Metrics

`GET /metrics` serves Prometheus text format (set `METRICS_TOKEN` to require a bearer
token). Main series:

| Metric | Labels |
| --- | --- |
| `gateway_http_requests_total`, `gateway_http_request_duration_seconds`, `gateway_http_requests_in_flight` | method, route template, status |
| `gateway_upstream_attempts_total` | alias, deployment, outcome (`success`, `fallback`, `error`, `cache`), status |
| `gateway_upstream_latency_seconds` | deployment, stream |
| `gateway_tokens_total`, `gateway_cost_usd_total` | alias, deployment (and direction for tokens) |
| `gateway_circuit_open`, `gateway_deployment_latency_ewma_seconds` | deployment |

Attempts are counted where they are written to `request_logs`, so the metrics and the
usage dashboard agree.

### Streaming

The gateway always asks the upstream for `stream_options.include_usage`, so every
streamed request is billed from real usage. The usage-only chunk is forwarded only if the
client asked for it. A streamed request falls back if the upstream fails before the first
event, **including an error sent as the first SSE event**, because nothing has reached
the client yet. `X-Accel-Buffering: no` keeps proxies from buffering.

## API

OpenAI-compatible, authenticated with a gateway key:

| Method | Path | |
| --- | --- | --- |
| POST | `/v1/chat/completions` | `model`, `messages`, `temperature`, `max_tokens`, `stream`, `stream_options`; `tools`/`tool_choice` pass through |
| GET | `/v1/models` | the aliases from `catalog.yaml` |

Admin, authenticated with an admin token:

| Method | Path | |
| --- | --- | --- |
| POST / GET | `/admin/keys` | create (secret shown once; optional `rpm_limit`, `budget_usd`), list |
| PATCH / DELETE | `/admin/keys/{id}` | change limits, revoke |
| GET | `/admin/usage` | totals + series; `start`, `end` (UTC days, inclusive), `key_id`, `model`, `group_by=day\|model\|key`; per-deployment error rates |
| GET | `/admin/requests` | recent requests; `status=success\|error\|<code>`, `key_id`, `model`, `request_id`, `attempts=true` to include fallback attempts |
| GET / PUT / DELETE | `/admin/faults[/{deployment}]` | fault injection: `{"status": 503}` or `{"timeout": true}`, optional `remaining` |
| GET | `/admin/catalog` | aliases, routing strategy, deployments, prices, faults, circuit state and latency averages |
| POST | `/admin/catalog/sync-prices` | reload prices from KodikRouter's public catalog |

Errors always use the OpenAI shape `{"error": {"message", "type", "param", "code"}}`.

## Key decisions and trade-offs

- **Upstream 401/402/403/404 become 502 for the client.** They mean the gateway's own
  KodikRouter account or catalog is wrong (bad key, no credit, unknown upstream model),
  not the caller's request. Returning 401 would tell a client with a valid gateway key
  that its key is bad. The upstream status and message are kept in the log and in the
  error message. Upstream 400 passes through, since it is about the caller's parameters.
- **One exception to "never retry a 400".** KodikRouter still lists retired models in its
  catalog, but answers them with 400 and "no provider serves this model anymore". This
  happened with two models during development. It says nothing about the caller's
  request, so only that exact answer moves on to the next deployment. Every other 400,
  and every 401/402/403/404, is final.
- **When every deployment fails** the client gets the last error's status (for example
  503 or 504), not a generic 500.
- **Counting.** Requests are client requests (final attempts). Tokens and cost add up
  every attempt, because a failed attempt can still cost money (a stream that broke
  halfway). Error rates per deployment count every attempt, so a deployment that fails
  and is rescued by fallback still shows as unhealthy.
- **Money is `Decimal` end to end**: YAML prices are parsed through `str()`, the
  database column is `NUMERIC(20,10)`, the API returns cost as a string, and rounding
  happens once at storage precision (half up).
- **Postgres in compose, SQLite in tests.** Models use portable types; the two
  queries that differ (day bucketing, upsert) branch on the dialect. CI also runs the
  migrations up, down and up against Postgres.
- **Keys are hashed with SHA-256, not bcrypt.** They are 256-bit random tokens, so
  there is nothing to brute-force, and lookup has to be fast on every request.
- **Fault injection, circuit breaker and cache are in memory, per process.** Fine for one
  API container and a demo. With several replicas they would move to Redis.
- **Upstream timeouts** are a 10 s connect timeout and a 60 s read timeout between
  chunks (`UPSTREAM_*` settings), so a long stream is not cut while tokens keep coming.

### Mid-stream failure (what the client sees, what is billed)

After the first chunk is sent, a transparent fallback is no longer possible. When
KodikRouter sends `data: {"error": ...}` mid-stream, or the connection drops, or the
read times out:

- the client gets one OpenAI-style error event, `data: {"error": {...}}`, and the stream
  ends **without** `data: [DONE]`. The openai SDK raises an `APIError` on it, so the
  client cannot mistake a cut-off answer for a complete one;
- the request is logged with the error and a status (502, or the status the error code
  maps to, for example 504 for `timeout`);
- **billing**: the tokens produced so far are billed. If the upstream sent a usage
  object, it is used; otherwise input and output are estimated at about 4 characters per
  token and the row is marked `usage_estimated`. The provider bills those tokens too,
  so not billing them would hide real spend.

### Cancellation

The playground has a Stop button. When any client disconnects mid-stream, the gateway
closes the upstream request (KodikRouter stops counting at the last chunk it sent) and
records the partial usage with status 499 and `client_disconnected`. The record is
written in a task that outlives the cancelled request.

## Optional extras done

| Extra | Where |
| --- | --- |
| Cancellation + Stop button | `Router.relay`, playground |
| Mid-stream failure, documented | above, `test_streaming.py` |
| Price sync from `GET /v1/catalog/models` | `routing/prices.py`; runs at startup (`PRICE_SYNC_ON_STARTUP`) and on `POST /admin/catalog/sync-prices`; `catalog.yaml` is the fallback |
| Circuit breaker + health in the console | `routing/breaker.py`: open after 3 retryable failures in a row, one probe after 30 s; state shown in the playground's fault panel and error rates on the usage page |
| Rate limits and budgets per key, safe under concurrency | `usage/limits.py`, see below |
| Caching | identical non-streamed requests at `temperature: 0`; a hit is free, logged with provider `cache`, header `X-Gateway-Cache: hit` |
| Token estimation | when the upstream sends no usage, ~4 chars/token, marked `usage_estimated` |
| Tool calling | `tools`, `tool_choice`, `tool_calls` and `tool` messages pass through |
| Operations | JSON logs with a request ID on every line, `X-Request-ID` on every response, GitHub Actions CI |
| Routing strategies | `routing/strategy.py`: priority, cheapest, lowest latency, per alias or per request (above) |
| Prometheus metrics | `core/metrics.py`, `GET /metrics` (above) |
| Load test | `loadtest/`, `make loadtest` (below) |

**Rate limits and budgets under concurrency.** Requests per minute use one atomic
`INSERT ... ON CONFLICT DO UPDATE ... RETURNING count` per key and minute, so the
database serialises the increments. For budgets, each request first reserves its
worst-case cost (prompt estimate plus `max_tokens`, or 1024 output tokens, at the most
expensive deployment of the alias) with one conditional `UPDATE ... WHERE spent +
reserved + this <= budget`. When the request ends, the reservation is released and the
real cost is added to `spent_usd`. Tests fire concurrent requests: 12 at a 5/min limit
give exactly 5 successes, and 6 slow requests against a cap that fits 3 reservations give
exactly 3. The same 5-of-12 result was checked against Postgres.

## Load test

```bash
make loadtest                                              # 2000 requests, 50 at a time
make loadtest LOADTEST_ARGS="--requests 6000 --concurrency 200"
make smoke                                                 # 6 real requests, see below
```

**The load test runs against a local fake upstream, not KodikRouter**, because what it
measures is the gateway itself (its overhead, routing, fallback and limits under
concurrency), and a few thousand real completions would spend credit and mostly measure
the model providers' speed. `make loadtest` starts a second gateway on :8001 with its own
throwaway Postgres, wired to `loadtest/fake_upstream.py`: an OpenAI-compatible server
with a set latency per model (claude 400 ms, mistral 300, gpt-4o-mini 250, qwen 180,
gemma 120, ±20%), streaming, usage, and 10% 503s on the first `smart-chat` deployment.
Real usage data and credit are untouched. The runner (`loadtest/run.py`) mixes the two
aliases, 30% streamed, and reads the gateway's overhead from `/metrics` (time in the
gateway minus time waiting on the upstream).

Results on a laptop (Apple Silicon, Docker Desktop, one uvicorn process):

| Concurrency | Throughput | Plain p50 / p99 | Stream TTFT p50 / p99 | Gateway overhead | Errors |
| --- | --- | --- | --- | --- | --- |
| 50 | 153 req/s | 328 / 520 ms | 324 / 481 ms | 9 ms | 0 of 2000 |
| 200, before pool tuning | 201 req/s | 631 / 6096 ms | 456 / 5789 ms | 272 ms | 0 of 6000 |
| 200 | 325 req/s | 538 / 1064 ms | 398 / 800 ms | 272 ms | 0 of 6000 |

What it showed:

- At 50 concurrent requests the gateway adds about 9 ms; throughput is close to the
  ceiling the fake latencies allow.
- `fast-chat` (`lowest_latency`) sent about 95% of its traffic to gemma, the fastest
  fake model, once every deployment had been measured. The injected 503s on claude fell
  back to the next model, and no client saw an error.
- At 200 concurrent requests the default SQLAlchemy pool (5 + 10 connections) and
  httpx's 100-connection limit queued requests: p99 was 6 s. They are now settings
  (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `UPSTREAM_MAX_CONNECTIONS`) with larger defaults,
  which gave 1.6x the throughput and a 6x lower p99. The overhead that remains at 200
  is probably the CPU of the single Python process, but that was not profiled. More API
  replicas would be the next step, with the in-memory state below moved to Redis.

`make smoke` is the check against real models: 6 requests (half streamed, `max_tokens`
16) through the running gateway on `smart-chat` and `fast-chat`, with a temporary key
that is revoked afterwards. It fails if any request fails. On 2026-12-11 all 6 succeeded
(claude-sonnet-5.5, gpt-4o-mini, gemma), with 16 ms of gateway overhead; one
non-streamed gpt-4o-mini call took 40 s at KodikRouter for 5 tokens, which is the kind
of outlier `lowest_latency` routing and the upstream timeout are there for.

## Not done, and known limitations

- A **second provider** and weighted routing are not implemented. A second
  OpenAI-compatible provider is one entry in `providers` in `app/main.py` plus
  deployments in the catalog.
- Requests without a valid key or with an invalid body are only in the JSON logs and
  `/metrics`, not in `request_logs`: they are refused before they belong to a key or model.
- The console does not show or change the routing strategy; its fault panel lists
  deployments in catalog order, while `fast-chat` is tried in latency order.
- With `lowest_latency`, a deployment that was slow once is only measured again when the
  faster ones fail, so it can stay unused after it recovers.
- The load test uses a small Python runner, not Locust or k6.
- In-memory state (faults, breaker, cache, latency averages) is per process and resets
  on restart.
- The rate-limit window is a fixed minute, not sliding; rejected requests also count.
- Price sync updates prices in memory only; `catalog.yaml` is not rewritten.
- A budget reservation assumes 1024 output tokens when `max_tokens` is missing; a longer
  answer can push `spent_usd` slightly past the cap. Setting `max_tokens` makes it exact.
- Token estimation is a character heuristic, not a real tokenizer.
- The console stores the admin token in `localStorage`. Fine for a local tool; a
  deployed console would use real sign-in.
- Days in usage queries are UTC days.

## Next steps

Redis for shared breaker/fault/cache/latency state so the API can run as several
replicas, a Grafana dashboard over `/metrics`, tiktoken for estimates, and editing limits
and choosing the routing strategy from the console.

## Configuration

All settings are environment variables; see [`.env.example`](.env.example). Notable ones:
`KODIKROUTER_API_KEY` (never committed), `POSTGRES_PASSWORD` (required by compose; no
default is committed), `ADMIN_TOKEN` (optional extra admin token), `METRICS_TOKEN`,
`UPSTREAM_TIMEOUT_SECONDS`, `UPSTREAM_MAX_CONNECTIONS`, `DB_POOL_SIZE`,
`DB_MAX_OVERFLOW`, `CIRCUIT_BREAKER_*`, `PRICE_SYNC_ON_STARTUP`, `CACHE_*`,
`PUBLIC_API_URL` (where the browser reaches the API).

## Notable libraries

- **FastAPI + Pydantic v2** for the API and request validation.
- **httpx** (async) for upstream calls and streaming; **respx** mocks it in tests.
- **prometheus-client** for `/metrics`.
- **SQLAlchemy 2 (async) + asyncpg + Alembic** for Postgres and migrations;
  **aiosqlite** for tests.
- **TanStack Query** for server state in the console, **Recharts** for the chart,
  **Tailwind CSS** for styling, **React Router** for the three screens.

## How AI tools were used

I built this project with Claude (Claude Code). Claude wrote most of the code, the tests
and this README. My part was to start the work from a plan, run the project on my machine
with a real KodikRouter key, report what broke and decide what to add.

**How the work went**

1. Claude read the task and turned it into a ten-phase plan: skeleton, keys, provider,
   fallback, streaming, usage, tests, console, extras, README. It then built the phases in
   that order, in small commits.
2. At first Claude had no access to KodikRouter, so the first version was tested only
   against mocks and a fake upstream.
3. I ran it with Docker and sent the first real request from the console. It failed: the
   catalog used `claude-sonnet-4`, which KodikRouter still lists but no longer serves.
   Claude then sent a small real request to each model in the catalog, found a second
   retired one, replaced both and made the gateway fall back in this case.
4. I asked what was still missing from the task, and we added routing strategies,
   Prometheus metrics and a load test. The load test showed that the database and HTTP
   connection limits were too small, and they were raised.
5. Before submitting, Claude checked the repository against the task again. It found that
   its own fallback fix also retried some 404s, which the task forbids, and narrowed the
   rule. It also found that requests rejected by the gateway were missing from the usage
   log, and they are now recorded.

**What I decided against:** running the load test on real models. Thousands of real
requests would have spent the KodikRouter credit the company gave me, and I raised that
cost before we started. Claude suggested a fake upstream instead, and I agreed. It costs
nothing and measures the gateway itself, not the speed of the models. Real models were
only checked with a few small requests.

**How it was checked:** pytest with mocked HTTP, ruff and GitHub Actions CI, a start from a
clean clone, a few real requests (`make smoke`), and my own use of the console, where I
also looked at the network requests.

The part I can explain best is the main request flow: authentication, limits, routing and
fallback, the call to KodikRouter, and usage recording.
