from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings, read from environment variables (and .env in development)."""

    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

    database_url: str = "sqlite+aiosqlite:///./gateway.db"
    # Every request takes a few short-lived connections (auth, limits, one usage row per
    # attempt), so the pool must grow with concurrency; see the load test in the README.
    db_pool_size: int = 20
    db_max_overflow: int = 30

    kodikrouter_api_key: SecretStr = SecretStr("")
    kodikrouter_base_url: str = "https://api.kodikrouter.ru/v1"

    admin_token: SecretStr = SecretStr("")
    # If set, GET /metrics needs "Authorization: Bearer <token>"; empty leaves it open
    # (scraped from inside the deployment's network).
    metrics_token: SecretStr = SecretStr("")

    catalog_path: str = "catalog.yaml"
    upstream_timeout_seconds: float = 60.0
    upstream_connect_timeout_seconds: float = 10.0
    # Open connections to the upstream at once (httpx's default of 100 queues the rest).
    upstream_max_connections: int = 500
    # How long an injected timeout fault waits before failing (to look like a real one).
    fault_timeout_delay_seconds: float = 2.0
    # Circuit breaker: open after N retryable failures in a row, probe again after cooldown.
    circuit_breaker_threshold: int = 3
    circuit_breaker_cooldown_seconds: float = 30.0
    # Load prices from KodikRouter's public catalog at startup (catalog.yaml is the fallback).
    price_sync_on_startup: bool = True
    # Cache identical non-streamed requests at temperature 0 (0 entries disables it).
    cache_max_entries: int = 512
    cache_ttl_seconds: float = 600.0

    log_level: str = "INFO"
    log_json: bool = True

    # Comma-separated list of origins allowed to call the API from a browser.
    cors_origins: str = "http://localhost:5173"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
