"""Response cache for identical non-streamed requests at temperature 0.

Keyed by the alias and the full upstream payload. In-memory LRU with a TTL, per
process. A hit costs nothing and is logged with provider "cache".
"""

import hashlib
import json
import time
from collections import OrderedDict
from typing import Any


class ResponseCache:
    def __init__(self, max_entries: int = 512, ttl_seconds: float = 600.0) -> None:
        self.max_entries = max_entries
        self.ttl = ttl_seconds
        self._data: OrderedDict[str, tuple[float, dict[str, Any], str]] = OrderedDict()

    @staticmethod
    def cacheable(payload: dict[str, Any], stream: bool) -> bool:
        return not stream and payload.get("temperature") == 0

    @staticmethod
    def key(alias: str, payload: dict[str, Any]) -> str:
        raw = json.dumps({"alias": alias, "payload": payload}, sort_keys=True,
                         separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()

    def get(self, key: str) -> tuple[dict[str, Any], str] | None:
        hit = self._data.get(key)
        if hit is None:
            return None
        stored_at, body, deployment_id = hit
        if time.monotonic() - stored_at > self.ttl:
            self._data.pop(key, None)
            return None
        self._data.move_to_end(key)
        return body, deployment_id

    def put(self, key: str, body: dict[str, Any], deployment_id: str) -> None:
        self._data[key] = (time.monotonic(), body, deployment_id)
        self._data.move_to_end(key)
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)
