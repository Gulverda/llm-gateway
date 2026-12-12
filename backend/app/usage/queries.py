"""Aggregations for the usage API. Counting rules:

- requests: client requests, i.e. final attempts (is_final = true), including the
  ones the gateway rejected itself (attempt = 0, no deployment)
- attempts: rows with a deployment, so rejected requests are not counted
- tokens and cost: every attempt, because a failed attempt can still be billed
  (a stream that broke halfway)
- error rates: every attempt, so a deployment that fails and is then covered
  by fallback still shows up as unhealthy
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy import Date, Select, and_, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiKey, RequestLog

GroupBy = Literal["day", "model", "key"]


@dataclass
class UsageFilter:
    start: date
    end: date
    key_id: uuid.UUID | None = None
    model: str | None = None

    def clauses(self) -> list:
        lo = datetime.combine(self.start, time.min, tzinfo=UTC)
        hi = datetime.combine(self.end + timedelta(days=1), time.min, tzinfo=UTC)
        out = [RequestLog.created_at >= lo, RequestLog.created_at < hi]
        if self.key_id:
            out.append(RequestLog.api_key_id == self.key_id)
        if self.model:
            out.append(RequestLog.model_alias == self.model)
        return out


def _dec(v) -> Decimal:
    return Decimal(str(v)) if v is not None else Decimal("0")


def _day_expr(session: AsyncSession):
    if session.bind.dialect.name == "postgresql":
        return cast(func.timezone("UTC", RequestLog.created_at), Date)
    return func.date(RequestLog.created_at)


def _metrics() -> list:
    is_error = RequestLog.status_code != 200
    return [
        func.count(case((RequestLog.is_final, 1))).label("requests"),
        func.count(case((and_(RequestLog.is_final, is_error), 1))).label("errors"),
        func.count(RequestLog.deployment_id).label("attempts"),
        func.coalesce(func.sum(RequestLog.input_tokens), 0).label("input_tokens"),
        func.coalesce(func.sum(RequestLog.output_tokens), 0).label("output_tokens"),
        func.coalesce(func.sum(RequestLog.cost_usd), 0).label("cost_usd"),
    ]


def _row(r) -> dict:
    requests = int(r.requests or 0)
    return {
        "requests": requests,
        "errors": int(r.errors or 0),
        "error_rate": round(int(r.errors or 0) / requests, 4) if requests else 0.0,
        "attempts": int(r.attempts or 0),
        "input_tokens": int(r.input_tokens or 0),
        "output_tokens": int(r.output_tokens or 0),
        "cost_usd": str(_dec(r.cost_usd).normalize() if r.cost_usd else Decimal("0")),
    }


async def usage_summary(session: AsyncSession, f: UsageFilter, group_by: GroupBy) -> dict:
    where = f.clauses()
    totals = (await session.execute(select(*_metrics()).where(*where))).one()

    if group_by == "day":
        bucket = _day_expr(session).label("bucket")
        q: Select = select(bucket, *_metrics()).where(*where).group_by(bucket)
    elif group_by == "model":
        bucket = RequestLog.model_alias.label("bucket")
        q = select(bucket, *_metrics()).where(*where).group_by(bucket)
    else:
        bucket = RequestLog.api_key_id.label("bucket")
        q = (select(bucket, ApiKey.name.label("key_name"), *_metrics())
             .outerjoin(ApiKey, ApiKey.id == RequestLog.api_key_id)
             .where(*where).group_by(bucket, ApiKey.name))
    rows = (await session.execute(q)).all()

    series = []
    for r in rows:
        item = {"bucket": str(r.bucket) if r.bucket is not None else None, **_row(r)}
        if group_by == "key":
            item["key_name"] = r.key_name
        series.append(item)

    if group_by == "day":  # fill empty days so charts have a continuous axis
        have = {s["bucket"]: s for s in series}
        series, d = [], f.start
        while d <= f.end:
            series.append(have.get(d.isoformat()) or {"bucket": d.isoformat(), **_row(_Zero)})
            d += timedelta(days=1)
    else:
        series.sort(key=lambda s: Decimal(s["cost_usd"]), reverse=True)

    return {
        "start": f.start.isoformat(),
        "end": f.end.isoformat(),
        "group_by": group_by,
        "totals": _row(totals),
        "series": series,
        "deployments": await deployment_health(session, f),
    }


class _Zero:
    requests = errors = attempts = input_tokens = output_tokens = 0
    cost_usd = None


async def deployment_health(session: AsyncSession, f: UsageFilter) -> list[dict]:
    is_error = RequestLog.status_code != 200
    q = (
        select(
            RequestLog.provider, RequestLog.deployment_id,
            func.count().label("attempts"),
            func.count(case((is_error, 1))).label("errors"),
            func.avg(case((~is_error, RequestLog.latency_ms))).label("avg_latency_ms"),
        )
        .where(*f.clauses(), RequestLog.deployment_id.is_not(None))
        .group_by(RequestLog.provider, RequestLog.deployment_id)
    )
    out = []
    for r in (await session.execute(q)).all():
        out.append({
            "provider": r.provider,
            "deployment_id": r.deployment_id,
            "attempts": r.attempts,
            "errors": r.errors,
            "error_rate": round(r.errors / r.attempts, 4) if r.attempts else 0.0,
            "avg_latency_ms": int(r.avg_latency_ms) if r.avg_latency_ms is not None else None,
        })
    out.sort(key=lambda x: (-x["error_rate"], x["deployment_id"]))
    return out


StatusFilter = Literal["success", "error"] | int | None


async def recent_requests(session: AsyncSession, f: UsageFilter, status: StatusFilter,
                          limit: int, offset: int, final_only: bool,
                          request_id: str | None = None) -> dict:
    where = f.clauses()
    if request_id:
        where.append(RequestLog.request_id == request_id)
    if final_only:
        where.append(RequestLog.is_final)
    if status == "success":
        where.append(RequestLog.status_code == 200)
    elif status == "error":
        where.append(RequestLog.status_code != 200)
    elif isinstance(status, int):
        where.append(RequestLog.status_code == status)

    total = await session.scalar(select(func.count()).select_from(RequestLog).where(*where))
    q = (select(RequestLog, ApiKey.name)
         .outerjoin(ApiKey, ApiKey.id == RequestLog.api_key_id)
         .where(*where)
         .order_by(RequestLog.created_at.desc(), RequestLog.attempt.desc())
         .limit(limit).offset(offset))
    data = []
    for log, key_name in (await session.execute(q)).all():
        data.append({
            "id": str(log.id), "request_id": log.request_id, "created_at": log.created_at,
            "key_id": str(log.api_key_id) if log.api_key_id else None, "key_name": key_name,
            "model": log.model_alias, "deployment_id": log.deployment_id,
            "provider": log.provider, "upstream_model": log.upstream_model,
            "attempt": log.attempt, "is_final": log.is_final, "stream": log.stream,
            "status_code": log.status_code, "error_type": log.error_type,
            "error_message": log.error_message, "input_tokens": log.input_tokens,
            "output_tokens": log.output_tokens, "usage_estimated": log.usage_estimated,
            "cost_usd": str(_dec(log.cost_usd).normalize()), "latency_ms": log.latency_ms,
        })
    return {"total": total, "limit": limit, "offset": offset, "data": data}
