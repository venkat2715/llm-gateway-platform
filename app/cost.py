from __future__ import annotations

import math
from dataclasses import dataclass, field

# USD per 1,000 tokens (input, output). Illustrative/demo pricing table;
# update from your provider's real price list before relying on it.
PRICING: dict[str, tuple[float, float]] = {
    "mock-fast": (0.0, 0.0),
    "mock-smart": (0.0005, 0.0015),
    "gpt-4o-mini": (0.00015, 0.0006),
    "gpt-4o": (0.0025, 0.01),
}
DEFAULT_PRICING = (0.001, 0.002)


def estimate_tokens(text: str) -> int:
    """Rough heuristic (~4 chars/token). Not a real tokenizer."""
    return max(1, math.ceil(len(text) / 4)) if text else 0


def cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    in_price, out_price = PRICING.get(model, DEFAULT_PRICING)
    return round(
        prompt_tokens / 1000 * in_price + completion_tokens / 1000 * out_price, 8
    )


@dataclass
class UsageBucket:
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    cache_hits: int = 0


@dataclass
class UsageStore:
    """In-memory usage aggregation keyed by (key_id, model)."""

    buckets: dict[tuple[str, str], UsageBucket] = field(default_factory=dict)

    def record(
        self,
        key_id: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost: float,
        cached: bool,
    ) -> None:
        bucket = self.buckets.setdefault((key_id, model), UsageBucket())
        bucket.requests += 1
        bucket.prompt_tokens += prompt_tokens
        bucket.completion_tokens += completion_tokens
        bucket.total_tokens += prompt_tokens + completion_tokens
        bucket.cost_usd = round(bucket.cost_usd + cost, 8)
        bucket.cache_hits += int(cached)

    def totals_for_key(self, key_id: str) -> tuple[int, int]:
        requests = tokens = 0
        for (kid, _), bucket in self.buckets.items():
            if kid == key_id:
                requests += bucket.requests
                tokens += bucket.total_tokens
        return requests, tokens

    def report(self, key_id: str | None = None) -> dict:
        rows = [
            {
                "key_id": kid,
                "model": model,
                "requests": b.requests,
                "prompt_tokens": b.prompt_tokens,
                "completion_tokens": b.completion_tokens,
                "total_tokens": b.total_tokens,
                "cost_usd": b.cost_usd,
                "cache_hits": b.cache_hits,
            }
            for (kid, model), b in sorted(self.buckets.items())
            if key_id is None or kid == key_id
        ]
        return {
            "usage": rows,
            "totals": {
                "requests": sum(r["requests"] for r in rows),
                "total_tokens": sum(r["total_tokens"] for r in rows),
                "cost_usd": round(sum(r["cost_usd"] for r in rows), 8),
                "cache_hits": sum(r["cache_hits"] for r in rows),
            },
        }
