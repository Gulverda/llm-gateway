import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class ApiKey(Base):
    """A gateway API key. Only a SHA-256 hash of the secret is stored."""

    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    prefix: Mapped[str] = mapped_column(String(16))  # shown in the UI, e.g. "gw-ab12cd"
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Limits (null = unlimited). Spend is settled after each request; reserved_usd holds
    # the worst-case cost of requests in flight so concurrent requests cannot overshoot.
    rpm_limit: Mapped[int | None] = mapped_column(Integer)
    budget_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    spent_usd: Mapped[Decimal] = mapped_column(Numeric(20, 10), default=Decimal("0"),
                                               server_default="0")
    reserved_usd: Mapped[Decimal] = mapped_column(Numeric(20, 10), default=Decimal("0"),
                                                  server_default="0")

    logs: Mapped[list["RequestLog"]] = relationship(back_populates="api_key")

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None


class RateWindow(Base):
    """Requests per key per minute. Incremented with an atomic upsert."""

    __tablename__ = "rate_windows"

    api_key_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("api_keys.id", ondelete="CASCADE"), primary_key=True
    )
    window_minute: Mapped[int] = mapped_column(Integer, primary_key=True)  # unix time // 60
    count: Mapped[int] = mapped_column(Integer, default=0)


class AdminToken(Base):
    """An admin token created by the seed script (hashed). ADMIN_TOKEN from the
    environment is accepted as well."""

    __tablename__ = "admin_tokens"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RequestLog(Base):
    """One row per upstream attempt. Attempts of one client request share request_id;
    the attempt that produced the client's response has is_final=True. A request the
    gateway rejected before any upstream call is one row with attempt=0."""

    __tablename__ = "request_logs"
    __table_args__ = (
        Index("ix_request_logs_created_at", "created_at"),
        Index("ix_request_logs_key_created", "api_key_id", "created_at"),
        Index("ix_request_logs_alias_created", "model_alias", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    request_id: Mapped[str] = mapped_column(String(64), index=True)
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("api_keys.id", ondelete="SET NULL")
    )
    model_alias: Mapped[str] = mapped_column(String(200))
    deployment_id: Mapped[str | None] = mapped_column(String(200))
    provider: Mapped[str | None] = mapped_column(String(100))
    upstream_model: Mapped[str | None] = mapped_column(String(200))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    is_final: Mapped[bool] = mapped_column(Boolean, default=True)
    stream: Mapped[bool] = mapped_column(Boolean, default=False)

    status_code: Mapped[int] = mapped_column(Integer)
    error_type: Mapped[str | None] = mapped_column(String(100))
    error_message: Mapped[str | None] = mapped_column(Text)

    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    usage_estimated: Mapped[bool] = mapped_column(Boolean, default=False)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(20, 10), default=Decimal("0"))
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    api_key: Mapped[ApiKey | None] = relationship(back_populates="logs")
