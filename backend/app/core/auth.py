"""Bearer authentication for clients (gateway API keys) and for the admin API."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from fastapi import Request
from sqlalchemy import select, update

from app.core.errors import GatewayError
from app.core.security import constant_time_equals, hash_secret
from app.db.models import AdminToken, ApiKey
from app.db.session import SessionDep


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise GatewayError(
            401,
            "Missing API key. Pass it as 'Authorization: Bearer <key>'.",
            code="missing_api_key",
        )
    return token.strip()


@dataclass(frozen=True)
class Principal:
    """The authenticated client of a /v1 request."""

    key_id: uuid.UUID
    key_name: str
    rpm_limit: int | None = None
    budget_usd: Decimal | None = None


async def require_api_key(
    request: Request, session: SessionDep
) -> Principal:
    token = _bearer(request)
    key = await session.scalar(select(ApiKey).where(ApiKey.key_hash == hash_secret(token)))
    if key is None or key.revoked_at is not None:
        raise GatewayError(401, "Invalid or revoked API key.", code="invalid_api_key")
    await session.execute(
        update(ApiKey).where(ApiKey.id == key.id).values(last_used_at=datetime.now(UTC))
    )
    await session.commit()
    return Principal(key_id=key.id, key_name=key.name, rpm_limit=key.rpm_limit,
                     budget_usd=key.budget_usd)


async def require_admin(
    request: Request, session: SessionDep
) -> None:
    token = _bearer(request)
    env_token = request.app.state.settings.admin_token.get_secret_value()
    if env_token and constant_time_equals(token, env_token):
        return
    found = await session.scalar(
        select(AdminToken.id).where(AdminToken.token_hash == hash_secret(token))
    )
    if found is None:
        raise GatewayError(401, "Invalid admin token.", code="invalid_admin_token")
