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
cp .env.example .env          # then put your KodikRouter key in KODIKROUTER_API_KEY
docker compose up --build     # or: make up
```

| What | Where |
| --- | --- |
| Gateway API | http://localhost:8000 (OpenAPI docs at `/docs`) |
| Console | http://localhost:5173 |
| Postgres | inside compose, volume `pgdata` |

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
    limits --> router["Router<br/>catalog order, fallback,<br/>circuit breaker, cache"]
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
  app/core/         settings, auth, OpenAI-format errors, JSON logging
  app/providers/    Provider protocol + OpenAI-compatible provider (KodikRouter)
  app/routing/      catalog loader, router, fallback, circuit breaker, faults, cache, price sync
  app/usage/        cost (Decimal), usage recorder, limits, aggregations
  alembic/          migrations
  catalog.yaml      public aliases -> ordered deployments with prices
  scripts/seed.py   admin token + demo key
frontend/           Vite + React + TypeScript console
```

### Request flow

1. `require_api_key` hashes the bearer key and looks it up (SHA-256, never stored in
   plain text). `last_used_at` is updated.
2. Rate limit and budget are checked before any upstream call (see below).
3. The router takes the alias's deployments in catalog order, minus those whose circuit
   is open, and calls each through its provider until one succeeds.
4. **Fallback** happens on a timeout, a connection error, or HTTP 429/502/503/504, and
   only while nothing has been sent to the client. 400/401/402/403/404 are never retried.
   KodikRouter's own `models`, `route` and `kodikrouter/auto` are not used; `models`,
   `route` and `provider` are stripped from client payloads.
5. Every attempt, failed or not, is one row in `request_logs` with key, alias,
   deployment, tokens from the upstream `usage` object, cost, latency, status and error.
   Attempts of one request share a `request_id`; the one the client saw has `is_final`.
6. The response carries `X-Gateway-Deployment` and `X-Request-ID`.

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
| GET | `/admin/catalog` | aliases, deployments, prices, faults and circuit state |
| POST | `/admin/catalog/sync-prices` | reload prices from KodikRouter's public catalog |

Errors always use the OpenAI shape `{"error": {"message", "type", "param", "code"}}`.

## Key decisions and trade-offs

- **Upstream 401/402/403/404 become 502 for the client.** They mean the gateway's own
  KodikRouter account or catalog is wrong (bad key, no credit, unknown upstream model),
  not the caller's request. Returning 401 would tell a client with a valid gateway key
  that its key is bad. The upstream status and message are kept in the log and in the
  error message. Upstream 400 passes through, since it is about the caller's parameters.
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

**Rate limits and budgets under concurrency.** Requests per minute use one atomic
`INSERT ... ON CONFLICT DO UPDATE ... RETURNING count` per key and minute, so the
database serialises the increments. For budgets, each request first reserves its
worst-case cost (prompt estimate plus `max_tokens`, or 1024 output tokens, at the most
expensive deployment of the alias) with one conditional `UPDATE ... WHERE spent +
reserved + this <= budget`. When the request ends, the reservation is released and the
real cost is added to `spent_usd`. Tests fire concurrent requests: 12 at a 5/min limit
give exactly 5 successes, and 6 slow requests against a cap that fits 3 reservations give
exactly 3. The same 5-of-12 result was checked against Postgres.

## Not done, and known limitations

- **Routing strategies** (cheapest, lowest latency, weighted), a **second provider**,
  Prometheus metrics and a load test are not implemented. A second OpenAI-compatible
  provider is one entry in `providers` in `app/main.py` plus deployments in the catalog.
- In-memory state (faults, breaker, cache) is per process and resets on restart.
- The rate-limit window is a fixed minute, not sliding; rejected requests also count.
- Price sync updates prices in memory only; `catalog.yaml` is not rewritten.
- A budget reservation assumes 1024 output tokens when `max_tokens` is missing; a longer
  answer can push `spent_usd` slightly past the cap. Setting `max_tokens` makes it exact.
- Token estimation is a character heuristic, not a real tokenizer.
- The console stores the admin token in `localStorage`. Fine for a local tool; a
  deployed console would use real sign-in.
- Days in usage queries are UTC days.

## Next steps

Redis for shared breaker/fault/cache/rate state, routing strategies per alias, a
Prometheus `/metrics` endpoint, a k6 load test with results here, tiktoken for estimates,
and editing limits from the console.

## Configuration

All settings are environment variables; see [`.env.example`](.env.example). Notable ones:
`KODIKROUTER_API_KEY` (never committed), `ADMIN_TOKEN` (optional extra admin token),
`UPSTREAM_TIMEOUT_SECONDS`, `CIRCUIT_BREAKER_*`, `PRICE_SYNC_ON_STARTUP`, `CACHE_*`,
`PUBLIC_API_URL` (where the browser reaches the API).

## Notable libraries

- **FastAPI + Pydantic v2** for the API and request validation.
- **httpx** (async) for upstream calls and streaming; **respx** mocks it in tests.
- **SQLAlchemy 2 (async) + asyncpg + Alembic** for Postgres and migrations;
  **aiosqlite** for tests.
- **TanStack Query** for server state in the console, **Recharts** for the chart,
  **Tailwind CSS** for styling, **React Router** for the three screens.

## How AI tools were used

<!-- Luka: rewrite this in your own words before submitting; only you know your part. -->

This project was built with Claude (Claude Code) as a pair programmer. Claude wrote
most of the code and tests, phase by phase, from a plan we agreed on, and read the
KodikRouter docs (errors, streaming, catalog) so the gateway matches its real behaviour.
[Your part: what you decided, reviewed, changed and tested yourself, for example the
trade-offs above and the checks against real KodikRouter models.]
# llm-gateway
