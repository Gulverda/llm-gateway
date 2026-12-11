"""The official openai SDK against the gateway: only base_url and api_key change.

    pip install openai
    GATEWAY_API_KEY=gw-... python examples/sdk_example.py
"""

import os

from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key=os.environ["GATEWAY_API_KEY"])

print("models:", [m.id for m in client.models.list().data])

resp = client.chat.completions.create(
    model="smart-chat",
    messages=[{"role": "user", "content": "Say hello in Georgian."}],
    max_tokens=50,
)
print(resp.choices[0].message.content)
print("usage:", resp.usage)

raw = client.chat.completions.with_raw_response.create(
    model="fast-chat", messages=[{"role": "user", "content": "One word: hi"}], max_tokens=5,
)
print("served by:", raw.headers.get("x-gateway-deployment"))

stream = client.chat.completions.create(
    model="smart-chat",
    messages=[{"role": "user", "content": "Count from 1 to 5."}],
    stream=True,
    stream_options={"include_usage": True},
)
for chunk in stream:
    if chunk.choices and chunk.choices[0].delta.content:
        print(chunk.choices[0].delta.content, end="", flush=True)
    if chunk.usage:
        print("\nusage:", chunk.usage)
