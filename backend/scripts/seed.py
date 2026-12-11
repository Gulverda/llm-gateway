"""Idempotent seed: creates one admin token and one demo API key if they do not exist,
and prints the secrets once. Runs on container start (see Dockerfile).

    python -m scripts.seed
"""

import asyncio

from sqlalchemy import func, select

from app.api.keys import create_key
from app.core.config import get_settings
from app.core.security import ADMIN_TOKEN_PREFIX, generate_secret, hash_secret
from app.db.models import AdminToken, ApiKey
from app.db.session import dispose_engine, get_sessionmaker, init_engine

DEMO_KEY_NAME = "demo"


async def seed() -> None:
    init_engine(get_settings().database_url)
    try:
        async with get_sessionmaker()() as session:
            lines: list[str] = []
            if not await session.scalar(select(func.count()).select_from(AdminToken)):
                token = generate_secret(ADMIN_TOKEN_PREFIX)
                session.add(AdminToken(token_hash=hash_secret(token)))
                await session.commit()
                lines.append(f"  admin token : {token}")
            if not await session.scalar(select(ApiKey.id).where(ApiKey.name == DEMO_KEY_NAME)):
                _, secret = await create_key(session, DEMO_KEY_NAME)
                lines.append(f"  demo API key: {secret}")
            if lines:
                bar = "=" * 72
                print(f"{bar}\nSeeded credentials (shown once, store them now):")
                print("\n".join(lines))
                print(bar, flush=True)
            else:
                print("seed: admin token and demo key already exist, nothing to do")
    finally:
        await dispose_engine()


def main() -> None:
    asyncio.run(seed())


if __name__ == "__main__":
    main()
