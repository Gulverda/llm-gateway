import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.api.keys import create_key
from app.core.config import Settings
from app.db.base import Base
from app.db.session import dispose_engine, get_sessionmaker, init_engine
from app.main import create_app

ADMIN = "test-admin-token"


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        kodikrouter_api_key=SecretStr("sk-test-upstream"),
        kodikrouter_base_url="https://upstream.test/v1",
        admin_token=SecretStr(ADMIN),
        catalog_path="catalog.yaml",
        fault_timeout_delay_seconds=0,
        price_sync_on_startup=False,
    )


@pytest.fixture
async def app(settings):
    engine = init_engine(settings.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    application = create_app(settings)
    yield application
    await application.state.http.aclose()
    await dispose_engine()


@pytest.fixture
async def client(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://gw") as c:
        yield c


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {ADMIN}"}


@pytest.fixture
async def api_key(app) -> str:
    async with get_sessionmaker()() as session:
        _, secret = await create_key(session, "test-key")
    return secret


@pytest.fixture
def auth(api_key) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


async def request_logs():
    from sqlalchemy import select

    from app.db.models import RequestLog
    async with get_sessionmaker()() as session:
        rows = (await session.scalars(select(RequestLog).order_by(RequestLog.attempt))).all()
    return list(rows)
