import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_admin
from app.core.errors import GatewayError
from app.core.security import CLIENT_KEY_PREFIX, display_prefix, generate_secret, hash_secret
from app.db.models import ApiKey
from app.db.session import SessionDep

router = APIRouter(prefix="/admin/keys", tags=["admin"], dependencies=[Depends(require_admin)])


class KeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class KeyOut(BaseModel):
    id: uuid.UUID
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    status: str

    @classmethod
    def of(cls, key: ApiKey) -> "KeyOut":
        return cls(
            id=key.id, name=key.name, prefix=key.prefix, created_at=key.created_at,
            last_used_at=key.last_used_at, revoked_at=key.revoked_at,
            status="active" if key.revoked_at is None else "revoked",
        )


class KeyCreated(KeyOut):
    key: str = Field(description="The secret. Shown only in this response.")


async def create_key(session: AsyncSession, name: str) -> tuple[ApiKey, str]:
    secret = generate_secret(CLIENT_KEY_PREFIX)
    key = ApiKey(name=name, prefix=display_prefix(secret), key_hash=hash_secret(secret))
    session.add(key)
    await session.commit()
    await session.refresh(key)
    return key, secret


@router.post("", status_code=201, response_model=KeyCreated)
async def create(body: KeyCreate, session: SessionDep) -> KeyCreated:
    key, secret = await create_key(session, body.name.strip())
    return KeyCreated(**KeyOut.of(key).model_dump(), key=secret)


@router.get("", response_model=dict)
async def list_keys(session: SessionDep) -> dict:
    keys = (await session.scalars(select(ApiKey).order_by(ApiKey.created_at.desc()))).all()
    return {"data": [KeyOut.of(k).model_dump(mode="json") for k in keys]}


@router.delete("/{key_id}", response_model=KeyOut)
async def revoke(key_id: uuid.UUID, session: SessionDep) -> KeyOut:
    key = await session.get(ApiKey, key_id)
    if key is None:
        raise GatewayError(404, f"API key {key_id} not found.", code="key_not_found")
    if key.revoked_at is None:
        key.revoked_at = datetime.now(UTC)
        await session.commit()
        await session.refresh(key)
    return KeyOut.of(key)
