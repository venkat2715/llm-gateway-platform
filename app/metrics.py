from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field


@dataclass
class Metrics:
    """Hand-rolled Prometheus-style exposition (no extra dependency)."""

    requests: Counter = field(default_factory=Counter)  # (method, path, status)
    provider_requests: Counter = field(default_factory=Counter)  # (provider, outcome)
    cache: Counter = field(default_factory=Counter)  # hit|miss
    tokens: Counter = field(default_factory=Counter)  # (model, kind)
    cost_usd_total: float = 0.0
    latency_sum: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    latency_count: Counter = field(default_factory=Counter)

    def observe_latency(self, path: str, seconds: float) -> None:
        self.latency_sum[path] += seconds
        self.latency_count[path] += 1

    def render(self) -> str:
        lines: list[str] = []

        def counter(name: str, help_text: str, samples: list[str]) -> None:
            lines.extend([f"# HELP {name} {help_text}", f"# TYPE {name} counter", *samples])

        counter(
            "llm_gateway_requests_total",
            "HTTP requests by method, path and status.",
            [
                f'llm_gateway_requests_total{{method="{m}",path="{p}",status="{s}"}} {v}'
                for (m, p, s), v in sorted(self.requests.items())
            ],
        )
        counter(
            "llm_gateway_provider_requests_total",
            "Provider attempts by provider and outcome.",
            [
                f'llm_gateway_provider_requests_total{{provider="{p}",outcome="{o}"}} {v}'
                for (p, o), v in sorted(self.provider_requests.items())
            ],
        )
        counter(
            "llm_gateway_cache_total",
            "Response cache hits and misses.",
            [f'llm_gateway_cache_total{{result="{k}"}} {v}' for k, v in sorted(self.cache.items())],
        )
        counter(
            "llm_gateway_tokens_total",
            "Tokens by model and kind (prompt/completion).",
            [
                f'llm_gateway_tokens_total{{model="{m}",kind="{k}"}} {v}'
                for (m, k), v in sorted(self.tokens.items())
            ],
        )
        lines.extend(
            [
                "# HELP llm_gateway_cost_usd_total Estimated cost in USD.",
                "# TYPE llm_gateway_cost_usd_total counter",
                f"llm_gateway_cost_usd_total {self.cost_usd_total}",
                "# HELP llm_gateway_request_latency_seconds Request latency summary.",
                "# TYPE llm_gateway_request_latency_seconds summary",
            ]
        )
        for path in sorted(self.latency_count):
            lines.append(
                f'llm_gateway_request_latency_seconds_sum{{path="{path}"}} {self.latency_sum[path]:.6f}'
            )
            lines.append(
                f'llm_gateway_request_latency_seconds_count{{path="{path}"}} {self.latency_count[path]}'
            )
        return "\n".join(lines) + "\n"
