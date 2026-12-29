from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ApiKeyInfo:
    key_id: str  # stable label, never the secret itself in logs/metrics
    role: str = "user"  # "admin" | "user"
    request_quota: int = 10_000
    token_quota: int = 1_000_000


def _demo_keys() -> dict[str, ApiKeyInfo]:
    return {
        "demo-admin-key": ApiKeyInfo("demo-admin", role="admin"),
        "demo-user-key": ApiKeyInfo("demo-user", role="user"),
        "demo-limited-key": ApiKeyInfo(
            "demo-limited", role="user", request_quota=3, token_quota=200
        ),
    }


@dataclass
class Settings:
    app_name: str = "llm-gateway-platform"
    allow_demo_keys: bool = True
    api_keys: dict[str, ApiKeyInfo] = field(default_factory=_demo_keys)
    cache_ttl_seconds: float = 300.0
    rate_limit_capacity: float = 60.0
    rate_limit_refill_per_second: float = 1.0
    provider_max_retries: int = 2
    provider_retry_base_delay_seconds: float = 0.05
    provider_timeout_seconds: float = 10.0
    openai_compatible_base_url: str = ""
    openai_compatible_api_key: str = ""
    openai_compatible_model: str = "gpt-4o-mini"

    @classmethod
    def from_env(cls) -> "Settings":
        allow_demo = os.getenv("ALLOW_DEMO_KEYS", "true").lower() in {"1", "true", "yes"}
        keys: dict[str, ApiKeyInfo] = _demo_keys() if allow_demo else {}
        raw = os.getenv("API_KEYS_JSON", "").strip()
        if raw:
            parsed = json.loads(raw)
            keys = {
                secret: ApiKeyInfo(
                    key_id=str(v.get("key_id", f"key-{i}")),
                    role=str(v.get("role", "user")),
                    request_quota=int(v.get("request_quota", 10_000)),
                    token_quota=int(v.get("token_quota", 1_000_000)),
                )
                for i, (secret, v) in enumerate(parsed.items())
            }
        return cls(
            app_name=os.getenv("APP_NAME", "llm-gateway-platform"),
            allow_demo_keys=allow_demo,
            api_keys=keys,
            cache_ttl_seconds=float(os.getenv("CACHE_TTL_SECONDS", "300")),
            rate_limit_capacity=float(os.getenv("RATE_LIMIT_CAPACITY", "60")),
            rate_limit_refill_per_second=float(
                os.getenv("RATE_LIMIT_REFILL_PER_SECOND", "1.0")
            ),
            provider_max_retries=int(os.getenv("PROVIDER_MAX_RETRIES", "2")),
            provider_retry_base_delay_seconds=float(
                os.getenv("PROVIDER_RETRY_BASE_DELAY_SECONDS", "0.05")
            ),
            provider_timeout_seconds=float(os.getenv("PROVIDER_TIMEOUT_SECONDS", "10")),
            openai_compatible_base_url=os.getenv("OPENAI_COMPATIBLE_BASE_URL", ""),
            openai_compatible_api_key=os.getenv("OPENAI_COMPATIBLE_API_KEY", ""),
            openai_compatible_model=os.getenv(
                "OPENAI_COMPATIBLE_MODEL", "gpt-4o-mini"
            ),
        )
