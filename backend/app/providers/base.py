"""Provider interface. A provider speaks to one upstream API; the router decides
which deployment to call and what to do when a call fails."""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.routing.catalog import Deployment

# Errors worth trying on the next deployment. Anything else is final.
RETRYABLE_STATUS = frozenset({429, 502, 503, 504})

# "This model is gone" is a problem of one deployment, not of the caller's request:
# the next deployment (another model) can still answer. KodikRouter reports it as a
# 4xx with a message such as "... is no longer available on KodikRouter: no provider
# serves this model anymore", so it is matched by code and by message.
MODEL_UNAVAILABLE_CODES = frozenset({"model_not_found", "model_unavailable",
                                     "model_not_available", "model_deprecated"})
_MODEL_UNAVAILABLE_TEXT = re.compile(
    r"no longer available|no provider|model[^.]{0,80}?(not found|not available|unavailable"
    r"|does not exist|deprecated)",
    re.IGNORECASE,
)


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
        """The upstream no longer serves this deployment's model."""
        if self.kind != "http" or self.status not in (400, 404, 410, 422):
            return False
        if self.code in MODEL_UNAVAILABLE_CODES or self.status == 410:
            return True
        return bool(_MODEL_UNAVAILABLE_TEXT.search(self.message or ""))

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
