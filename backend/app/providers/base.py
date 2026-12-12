"""Provider interface. A provider speaks to one upstream API; the router decides
which deployment to call and what to do when a call fails."""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.routing.catalog import Deployment

# Errors worth trying on the next deployment. Anything else is final.
RETRYABLE_STATUS = frozenset({429, 502, 503, 504})

# 400/401/402/403/404 are never retried, with one exception. KodikRouter answers a
# retired model with a 400, code "invalid_request" and the message "... is no longer
# available on KodikRouter: no provider serves this model anymore". That is a problem of
# the deployment, not of the caller's request, so the next deployment is tried. Only this
# exact case is matched; any other 400, and every 404, stays final.
_MODEL_RETIRED_TEXT = re.compile(r"no longer available|no provider serves this model",
                                 re.IGNORECASE)


@dataclass
class UpstreamError(Exception):
    """A failed upstream call.

    status is the upstream HTTP status, or None for transport failures
    (timeout, connection refused). kind is "http", "timeout" or "connection".
    """

    message: str
    status: int | None = None
    kind: str = "http"
    code: str | None = None
    body: dict[str, Any] | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        super().__init__(self.message)

    @property
    def model_unavailable(self) -> bool:
        """The upstream has retired this deployment's model."""
        return (self.kind == "http" and self.status == 400
                and bool(_MODEL_RETIRED_TEXT.search(self.message or "")))

    @property
    def retryable(self) -> bool:
        if self.kind in ("timeout", "connection"):
            return True
        return self.status in RETRYABLE_STATUS or self.model_unavailable

    @property
    def effective_status(self) -> int:
        if self.kind == "timeout":
            return 504
        if self.kind == "connection":
            return 502
        return self.status or 502


class UpstreamStream(Protocol):
    """An opened upstream SSE stream (HTTP status already checked)."""

    def events(self) -> AsyncIterator[dict[str, Any] | str]:
        """Yield parsed JSON events, then the string "[DONE]" if the upstream sent it."""
        ...

    async def aclose(self) -> None: ...


class Provider(Protocol):
    name: str

    async def chat(self, deployment: Deployment, payload: dict[str, Any]) -> dict[str, Any]:
        """Non-streamed completion. Returns the upstream JSON body or raises UpstreamError."""
        ...

    async def open_stream(
        self, deployment: Deployment, payload: dict[str, Any]
    ) -> UpstreamStream:
        """Open a streamed completion. Raises UpstreamError if the stream cannot be opened."""
        ...
