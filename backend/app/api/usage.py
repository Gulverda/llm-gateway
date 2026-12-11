import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.core.auth import require_admin
from app.core.errors import GatewayError
from app.db.session import SessionDep
from app.usage.queries import GroupBy, UsageFilter, recent_requests, usage_summary

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


def usage_filter(
    start: Annotated[date | None, Query(description="First day, UTC (default: 29 days ago)")]
    = None,
    end: Annotated[date | None, Query(description="Last day, inclusive, UTC (default: today)")]
    = None,
    key_id: Annotated[uuid.UUID | None, Query()] = None,
    model: Annotated[str | None, Query(description="Model alias")] = None,
) -> UsageFilter:
    end = end or datetime.now(UTC).date()
    start = start or end - timedelta(days=29)
    if start > end:
        raise GatewayError(400, "start must be on or before end", param="start")
    if (end - start).days > 366:
        raise GatewayError(400, "date range is limited to 366 days", param="start")
    return UsageFilter(start=start, end=end, key_id=key_id, model=model)


Filter = Annotated[UsageFilter, Depends(usage_filter)]


@router.get("/usage")
async def usage(session: SessionDep, f: Filter, group_by: GroupBy = "day") -> dict:
    """Totals, a series grouped by day, model or key, and per-deployment error rates."""
    return await usage_summary(session, f, group_by)


@router.get("/requests")
async def requests(
    session: SessionDep, f: Filter,
    status: Annotated[str | None, Query(description="success, error, or an HTTP code")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    attempts: Annotated[bool, Query(description="Include fallback attempts")] = False,
    request_id: Annotated[str | None, Query(description="One client request")] = None,
) -> dict:
    parsed: str | int | None = status
    if status and status not in ("success", "error"):
        if not status.isdigit():
            raise GatewayError(400, "status must be success, error or an HTTP code",
                               param="status")
        parsed = int(status)
    return await recent_requests(session, f, parsed, limit, offset, final_only=not attempts,
                                 request_id=request_id)
