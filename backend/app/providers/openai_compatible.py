"""Provider for any OpenAI-compatible upstream. KodikRouter is one instance of it."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.providers.base import UpstreamError
from app.routing.catalog import Deployment


def _error_from_response(status: int, raw: bytes) -> UpstreamError:
    body: dict[str, Any] | None = None
    message = f"Upstream returned HTTP {status}"
    code = None
    try:
        body = json.loads(raw)
        err = body.get("error") if isinstance(body, dict) else None
        if isinstance(err, dict):
            message = err.get("message") or message
            code = err.get("code")
        elif isinstance(err, str):
            message = err
    except (ValueError, AttributeError):
        if raw:
            message = f"{message}: {raw[:200].decode(errors='replace')}"
    return UpstreamError(message=message, status=status, kind="http", code=code, body=body)


def _transport_error(exc: httpx.HTTPError) -> UpstreamError:
    if isinstance(exc, httpx.TimeoutException):
        return UpstreamError(message=f"Upstream timed out ({type(exc).__name__})", kind="timeout")
    return UpstreamError(message=f"Upstream connection failed ({type(exc).__name__})",
                         kind="connection")


class _SSEStream:
    def __init__(self, response: httpx.Response) -> None:
        self._response = response

    async def events(self) -> AsyncIterator[dict[str, Any] | str]:
        try:
            async for line in self._response.aiter_lines():
                if not line.startswith("data:"):
                    continue  # comments (": keep-alive"), event:, id:, blank lines
                data = line[5:].strip()
                if not data:
                    continue
                if data == "[DONE]":
                    yield "[DONE]"
                    return
                try:
                    yield json.loads(data)
                except ValueError:
                    continue
        except httpx.HTTPError as exc:
            raise _transport_error(exc) from exc

    async def aclose(self) -> None:
        await self._response.aclose()


class OpenAICompatibleProvider:
    def __init__(self, name: str, base_url: str, api_key: str, client: httpx.AsyncClient) -> None:
        self.name = name
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._client = client

    def _body(self, deployment: Deployment, payload: dict[str, Any]) -> dict[str, Any]:
        return {**payload, "model": deployment.model}

    async def chat(self, deployment: Deployment, payload: dict[str, Any]) -> dict[str, Any]:
        body = self._body(deployment, payload)
        body["stream"] = False
        body.pop("stream_options", None)
        try:
            response = await self._client.post(self._url, json=body, headers=self._headers)
        except httpx.HTTPError as exc:
            raise _transport_error(exc) from exc
        if response.status_code != 200:
            raise _error_from_response(response.status_code, response.content)
        try:
            return response.json()
        except ValueError as exc:
            raise UpstreamError(message="Upstream returned invalid JSON", status=502) from exc

    async def open_stream(self, deployment: Deployment, payload: dict[str, Any]) -> _SSEStream:
        body = self._body(deployment, payload)
        body["stream"] = True
        # Always ask for usage so every streamed request can be billed.
        body["stream_options"] = {**(body.get("stream_options") or {}), "include_usage": True}
        request = self._client.build_request("POST", self._url, json=body, headers=self._headers)
        try:
            response = await self._client.send(request, stream=True)
        except httpx.HTTPError as exc:
            raise _transport_error(exc) from exc
        if response.status_code != 200:
            raw = await response.aread()
            await response.aclose()
            raise _error_from_response(response.status_code, raw)
        return _SSEStream(response)
