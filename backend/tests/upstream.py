"""Helpers to fake KodikRouter responses with respx."""

import json

import httpx

UPSTREAM = "https://upstream.test/v1/chat/completions"


def completion(content="Hello!", model="anthropic/claude-sonnet-5.5", usage=(12, 5)):
    body = {
        "id": "chatcmpl-test", "object": "chat.completion", "created": 1, "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                     "finish_reason": "stop"}],
    }
    if usage:
        body["usage"] = {"prompt_tokens": usage[0], "completion_tokens": usage[1],
                         "total_tokens": usage[0] + usage[1]}
    return httpx.Response(200, json=body)


def error(status, code="provider_error", message="boom"):
    return httpx.Response(status, json={"error": {"message": message, "code": code,
                                                  "type": "api_error"}})


def chunk(content=None, finish=None, role=None):
    delta = {}
    if role:
        delta["role"] = role
    if content is not None:
        delta["content"] = content
    return {"id": "chatcmpl-s", "object": "chat.completion.chunk", "created": 1,
            "model": "x", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def usage_chunk(prompt=10, completion=3):
    return {"id": "chatcmpl-s", "object": "chat.completion.chunk", "created": 1, "model": "x",
            "choices": [], "usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                                     "total_tokens": prompt + completion}}


def sse(*events, done=True):
    lines = [f"data: {json.dumps(e)}\n\n" for e in events]
    if done:
        lines.append("data: [DONE]\n\n")
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content="".join(lines).encode())


def default_stream():
    return sse(chunk(role="assistant", content=""), chunk("Hel"), chunk("lo"),
               chunk(finish="stop"), usage_chunk(10, 3))
