import logging
import secrets
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.api import chat, faults, keys, models, usage
from app.core import metrics
from app.core.config import Settings, get_settings
from app.core.errors import GatewayError, install_error_handlers
from app.core.logging import RequestIdMiddleware, configure_logging
from app.db.session import dispose_engine, init_engine
from app.providers.openai_compatible import OpenAICompatibleProvider
from app.routing.breaker import CircuitBreaker
from app.routing.cache import ResponseCache
from app.routing.catalog import load_catalog
from app.routing.faults import FaultRegistry
from app.routing.prices import sync_prices
from app.routing.router import Router


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_engine(settings.database_url, settings.db_pool_size, settings.db_max_overflow)
        if settings.price_sync_on_startup:
            report = await sync_prices(app.state.catalog, app.state.http,
                                       settings.kodikrouter_base_url)
            updated = sum(r["status"] == "updated" for r in report)
            logging.getLogger("gateway.prices").info(
                "price sync: %d of %d deployments updated", updated, len(report))
        yield
        await app.state.http.aclose()
        await dispose_engine()

    app = FastAPI(title="LLM Gateway", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.catalog = load_catalog(settings.catalog_path)
    app.state.http = httpx.AsyncClient(
        timeout=httpx.Timeout(settings.upstream_timeout_seconds,
                              connect=settings.upstream_connect_timeout_seconds),
        limits=httpx.Limits(max_connections=settings.upstream_max_connections,
                            max_keepalive_connections=min(100, settings.upstream_max_connections)),
    )
    providers = {
        # Any OpenAI-compatible upstream can be added here without touching the router.
        "kodikrouter": OpenAICompatibleProvider(
            "kodikrouter", settings.kodikrouter_base_url,
            settings.kodikrouter_api_key.get_secret_value(), app.state.http,
        ),
    }
    app.state.router = Router(
        app.state.catalog, providers, FaultRegistry(settings.fault_timeout_delay_seconds),
        CircuitBreaker(settings.circuit_breaker_threshold,
                       settings.circuit_breaker_cooldown_seconds),
        ResponseCache(settings.cache_max_entries, settings.cache_ttl_seconds)
        if settings.cache_max_entries > 0 else None,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Gateway-Deployment", "X-Gateway-Cache", "X-Gateway-Routing",
                        "X-Request-ID"],
    )
    app.add_middleware(RequestIdMiddleware)
    install_error_handlers(app)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics(request: Request) -> Response:
        token = settings.metrics_token.get_secret_value()
        if token:
            given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
            if not secrets.compare_digest(given, token):
                raise GatewayError(401, "Missing or wrong metrics token.",
                                   code="invalid_metrics_token")
        body, content_type = metrics.render(app.state.router)
        return Response(body, media_type=content_type)

    app.include_router(models.router)
    app.include_router(chat.router)
    app.include_router(keys.router)
    app.include_router(faults.router)
    app.include_router(faults.catalog_router)
    app.include_router(usage.router)
    return app


app = create_app()
