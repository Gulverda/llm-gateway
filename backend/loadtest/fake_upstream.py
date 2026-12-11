"""A fake OpenAI-compatible upstream for load tests: no real model, no credit spent.

It answers POST /v1/chat/completions (plain and SSE) after a configurable delay,
with usage numbers, and fails a configurable share of requests with 503, so the
gateway's own overhead, routing and fallback can be measured under load.

Environment (per-model values override the defaults, "model=value,model=value"):
  FAKE_LATENCY_MS=200          time to the answer (to the first event for streams)
  FAKE_MODEL_LATENCY_MS=...    e.g. "google/gemma-3-27b-it=80,openai/gpt-4o-mini=250"
  FAKE_JITTER=0.2              +-20% random spread on the latency
  FAKE_ERROR_RATE=0            share of requests answered with 503
  FAKE_MODEL_ERROR_RATE=...    e.g. "anthropic/claude-sonnet-5.5=0.1"
  FAKE_CHUNK_INTERVAL_MS=15    delay between streamed chunks
  FAKE_OUTPUT_TOKENS=40        tokens in an answer when the request has no max_tokens

Run: uvicorn loadtest.fake_upstream:app --port 9000
"""

import asyncio
import json
import os
import random
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse


def _per_model(name: str) -> dict[str, float]:
    out = {}
    for part in os.environ.get(name, "").split(","):
        if "=" in part:
            model, value = part.rsplit("=", 1)
            out[model.strip()] = float(value)
    return out


LATENCY_MS = float(os.environ.get("FAKE_LATENCY_MS", "200"))
MODEL_LATENCY_MS = _per_model("FAKE_MODEL_LATENCY_MS")
JITTER = float(os.environ.get("FAKE_JITTER", "0.2"))
ERROR_RATE = float(os.environ.get("FAKE_ERROR_RATE", "0"))
MODEL_ERROR_RATE = _per_model("FAKE_MODEL_ERROR_RATE")
CHUNK_INTERVAL = float(os.environ.get("FAKE_CHUNK_INTERVAL_MS", "15")) / 1000
OUTPUT_TOKENS = int(os.environ.get("FAKE_OUTPUT_TOKENS", "40"))

app = FastAPI(title="Fake upstream")


def _delay(model: str) -> float:
    base = MODEL_LATENCY_MS.get(model, LATENCY_MS) / 1000
    return max(0.0, base * random.uniform(1 - JITTER, 1 + JITTER))


def _prompt_tokens(body: dict) -> int:
    text = json.dumps(body.get("messages") or [])
    return max(1, len(text) // 4)


@app.get("/v1/models")
async def models() -> dict:
    return {"object": "list", "data": []}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    model = body.get("model", "fake")
    if random.random() < MODEL_ERROR_RATE.get(model, ERROR_RATE):
        await asyncio.sleep(_delay(model) / 4)  # failures tend to come back quicker
        return JSONResponse(status_code=503, content={"error": {
            "message": f"{model}: fake upstream overloaded", "code": "service_unavailable",
            "type": "api_error"}})

    prompt = _prompt_tokens(body)
    n_out = int(body.get("max_tokens") or OUTPUT_TOKENS)
    words = ["tok"] * n_out
    gen_id = f"chatcmpl-fake-{uuid.uuid4().hex[:12]}"
    created = int(time.time())
    usage = {"prompt_tokens": prompt, "completion_tokens": n_out,
             "total_tokens": prompt + n_out}

    if not body.get("stream"):
        await asyncio.sleep(_delay(model))
        return {"id": gen_id, "object": "chat.completion", "created": created, "model": model,
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": " ".join(words)}}],
                "usage": usage}

    async def events():
        await asyncio.sleep(_delay(model))

        def chunk(delta, finish=None):
            return {"id": gen_id, "object": "chat.completion.chunk", "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

        yield f"data: {json.dumps(chunk({'role': 'assistant', 'content': ''}))}\n\n"
        # ~10 chunks whatever the length, so streams stay short
        step = max(1, n_out // 10)
        for i in range(0, n_out, step):
            yield f"data: {json.dumps(chunk({'content': ' '.join(words[i:i + step]) + ' '}))}\n\n"
            await asyncio.sleep(CHUNK_INTERVAL)
        yield f"data: {json.dumps(chunk({}, 'stop'))}\n\n"
        if (body.get("stream_options") or {}).get("include_usage"):
            yield ("data: " + json.dumps({"id": gen_id, "object": "chat.completion.chunk",
                                          "created": created, "model": model, "choices": [],
                                          "usage": usage}) + "\n\n")
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")
