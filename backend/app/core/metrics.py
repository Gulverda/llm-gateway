"""Prometheus metrics, served at GET /metrics.

Counters are updated as requests happen; per-deployment state (circuit, latency
average) is read from the router when the endpoint is scraped. The gateway keeps its
own registry so tests can create many apps in one process.
"""

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    PlatformCollector,
    ProcessCollector,
    generate_latest,
)

REGISTRY = CollectorRegistry()
ProcessCollector(registry=REGISTRY)
PlatformCollector(registry=REGISTRY)

_LATENCY_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30, 60)

HTTP_REQUESTS = Counter(
    "gateway_http_requests_total", "HTTP requests handled by the gateway",
    ["method", "route", "status"], registry=REGISTRY)
HTTP_DURATION = Histogram(
    "gateway_http_request_duration_seconds",
    "Time from request to the end of the response (whole stream for SSE)",
    ["method", "route"], buckets=_LATENCY_BUCKETS, registry=REGISTRY)
HTTP_IN_FLIGHT = Gauge(
    "gateway_http_requests_in_flight", "Requests being handled right now", registry=REGISTRY)

UPSTREAM_ATTEMPTS = Counter(
    "gateway_upstream_attempts_total",
    "Attempts per deployment. outcome: success, fallback (failed, next deployment tried), "
    "error (failed, final) or cache (served from the response cache)",
    ["alias", "deployment", "outcome", "status"], registry=REGISTRY)
UPSTREAM_LATENCY = Histogram(
    "gateway_upstream_latency_seconds",
    "Upstream attempt duration (whole stream for SSE)",
    ["deployment", "stream"], buckets=_LATENCY_BUCKETS, registry=REGISTRY)
TOKENS = Counter(
    "gateway_tokens_total", "Tokens billed, by direction (input or output)",
    ["alias", "deployment", "direction"], registry=REGISTRY)
COST = Counter(
    "gateway_cost_usd_total", "Cost in USD of upstream calls",
    ["alias", "deployment"], registry=REGISTRY)

CIRCUIT_OPEN = Gauge(
    "gateway_circuit_open", "1 if the deployment's circuit is open or half-open",
    ["deployment"], registry=REGISTRY)
LATENCY_EWMA = Gauge(
    "gateway_deployment_latency_ewma_seconds",
    "Moving average of successful call latency used by lowest_latency routing",
    ["deployment", "stream"], registry=REGISTRY)


def observe_attempt(attempt) -> None:
    """Count one upstream attempt (an app.usage.recorder.Attempt)."""
    d = attempt.deployment
    deployment = d.id if d else (attempt.cache_of or "unknown")
    if attempt.cache_of and d is None:
        outcome = "cache"
    elif attempt.status_code == 200 and not attempt.error_type:
        outcome = "success"
    else:
        outcome = "error" if attempt.is_final else "fallback"
    UPSTREAM_ATTEMPTS.labels(attempt.model_alias, deployment, outcome,
                             str(attempt.status_code)).inc()
    if d is None:
        return
    UPSTREAM_LATENCY.labels(deployment, str(attempt.stream).lower()).observe(
        attempt.latency_ms / 1000)
    if attempt.input_tokens:
        TOKENS.labels(attempt.model_alias, deployment, "input").inc(attempt.input_tokens)
    if attempt.output_tokens:
        TOKENS.labels(attempt.model_alias, deployment, "output").inc(attempt.output_tokens)
    cost = attempt.cost
    if cost:
        COST.labels(attempt.model_alias, deployment).inc(float(cost))


def render(router) -> tuple[bytes, str]:
    """Refresh per-deployment gauges from the router, then render the registry."""
    for deployment_id in router.catalog.deployment_ids():
        CIRCUIT_OPEN.labels(deployment_id).set(
            0 if router.breaker.state(deployment_id) == "closed" else 1)
        for stream in (False, True):
            ms = router.latency.get(deployment_id, stream)
            if ms is not None:
                LATENCY_EWMA.labels(deployment_id, str(stream).lower()).set(ms / 1000)
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
