"""Usage extraction, with a rough estimate when the upstream sends none."""

import math
from typing import Any


def usage_from(obj: dict[str, Any] | None) -> tuple[int, int] | None:
    usage = (obj or {}).get("usage")
    if not isinstance(usage, dict):
        return None
    return int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)


def estimate_tokens(text: str) -> int:
    """~4 characters per token for English-like text. Marked as estimated in the log."""
    return math.ceil(len(text) / 4) if text else 0


def messages_text(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.extend(p.get("text", "") for p in content if isinstance(p, dict))
    return "\n".join(parts)
