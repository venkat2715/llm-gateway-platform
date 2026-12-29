from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field

from .models import ChatRequest


def cache_key(request: ChatRequest) -> str:
    """Hash of the normalized request (whitespace-collapsed message text)."""
    normalized = {
        "model": request.model.strip().lower(),
        "messages": [
            {"role": m.role, "content": " ".join(m.content.split())}
            for m in request.messages
        ],
        "temperature": request.temperature,
        "max_tokens": request.max_tokens,
    }
    payload = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


@dataclass
class TTLCache:
    ttl_seconds: float = 300.0
    _store: dict[str, tuple[float, dict]] = field(default_factory=dict)

    def get(self, key: str) -> dict | None:
        item = self._store.get(key)
        if item is None:
            return None
        expires_at, value = item
        if time.monotonic() >= expires_at:
            del self._store[key]
            return None
        return value

    def set(self, key: str, value: dict) -> None:
        self._store[key] = (time.monotonic() + self.ttl_seconds, value)

    def clear(self) -> None:
        self._store.clear()
