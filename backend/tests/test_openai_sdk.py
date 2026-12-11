"""Acceptance test: the official openai SDK works by changing only base_url and api_key."""

import httpx
import pytest
import respx
from openai import AsyncOpenAI, NotFoundError

from tests.upstream import UPSTREAM, completion, default_stream


@pytest.fixture
def sdk(app, api_key):
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app))
    return AsyncOpenAI(base_url="http://gw/v1", api_key=api_key, http_client=http,
                       max_retries=0)


@respx.mock
async def test_sdk_non_stream(sdk):
    respx.post(UPSTREAM).mock(return_value=completion("Hi there", usage=(7, 2)))
    resp = await sdk.chat.completions.create(
        model="smart-chat", messages=[{"role": "user", "content": "Hi"}], temperature=0,
        max_tokens=20,
    )
    assert resp.choices[0].message.content == "Hi there"
    assert resp.usage.prompt_tokens == 7


@respx.mock
async def test_sdk_stream_with_usage(sdk):
    respx.post(UPSTREAM).mock(return_value=default_stream())
    stream = await sdk.chat.completions.create(
        model="smart-chat", messages=[{"role": "user", "content": "Hi"}], stream=True,
        stream_options={"include_usage": True},
    )
    text, usage = "", None
    async for chunk in stream:
        if chunk.choices:
            text += chunk.choices[0].delta.content or ""
        if chunk.usage:
            usage = chunk.usage
    assert text == "Hello" and usage.completion_tokens == 3


async def test_sdk_models_and_errors(sdk):
    models = await sdk.models.list()
    assert "smart-chat" in [m.id for m in models.data]
    with pytest.raises(NotFoundError):
        await sdk.chat.completions.create(model="nope", messages=[{"role": "user",
                                                                     "content": "x"}])
