from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import ApiKeyInfo, Settings
from app.main import create_app
from app.models import ChatRequest
from app.providers import BaseProvider, MockProvider, ProviderError, ProviderResult, Router

USER = {"X-API-Key": "demo-user-key"}
ADMIN = {"X-API-Key": "demo-admin-key"}


def payload(model="mock-fast", text="hello gateway", **kw):
    return {"model": model, "messages": [{"role": "user", "content": text}], **kw}


@pytest.fixture()
def client() -> TestClient:
    return TestClient(create_app(Settings()))


class FailingProvider(BaseProvider):
    name = "failing"
    calls = 0

    async def complete(self, request: ChatRequest) -> ProviderResult:
        type(self).calls += 1
        raise ProviderError("boom")


class SlowProvider(BaseProvider):
    name = "slow"

    async def complete(self, request: ChatRequest) -> ProviderResult:
        import asyncio

        await asyncio.sleep(5)
        raise AssertionError("unreachable")


def test_health_ready_metrics(client: TestClient):
    assert client.get("/health").json() == {"status": "ok"}
    ready = client.get("/ready")
    assert ready.status_code == 200 and "mock" in ready.json()["providers"]
    client.post("/v1/chat/completions", json=payload(), headers=USER)
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "llm_gateway_requests_total" in metrics.text
    assert "llm_gateway_tokens_total" in metrics.text
    assert metrics.headers["x-request-id"]


def test_auth_required_and_bearer(client: TestClient):
    assert client.post("/v1/chat/completions", json=payload()).status_code == 401
    bad = client.post(
        "/v1/chat/completions", json=payload(), headers={"X-API-Key": "nope"}
    )
    assert bad.status_code == 401
    ok = client.post(
        "/v1/chat/completions",
        json=payload(),
        headers={"Authorization": "Bearer demo-user-key"},
    )
    assert ok.status_code == 200


def test_routing_mock_and_openai_fallback(client: TestClient):
    mock = client.post("/v1/chat/completions", json=payload("mock-smart"), headers=USER)
    assert mock.status_code == 200
    body = mock.json()
    assert body["provider"] == "mock"
    assert body["usage"]["total_tokens"] > 0
    assert body["cost_usd"] > 0  # mock-smart has non-zero demo pricing
    assert mock.headers["x-cache"] == "MISS"
    # gpt-* routes to openai-compatible first; unconfigured locally -> mock fallback
    gpt = client.post(
        "/v1/chat/completions", json=payload("gpt-4o-mini", "fallback please"), headers=USER
    )
    assert gpt.status_code == 200
    assert gpt.json()["provider"] == "mock"


def test_fallback_chain_and_retries():
    FailingProvider.calls = 0
    router = Router(
        providers={"failing": FailingProvider(), "mock": MockProvider()},
        routes={"mock-*": ["failing", "mock"]},
        default_chain=["mock"],
        max_retries=1,
        retry_base_delay_seconds=0.001,
    )
    c = TestClient(create_app(Settings(), router=router))
    resp = c.post("/v1/chat/completions", json=payload(text="retry me"), headers=USER)
    assert resp.status_code == 200
    assert resp.json()["provider"] == "mock"
    assert FailingProvider.calls == 2  # initial + 1 retry, then fallback


def test_all_providers_fail_502():
    router = Router(
        providers={"failing": FailingProvider()},
        routes={},
        default_chain=["failing"],
        max_retries=0,
        retry_base_delay_seconds=0.001,
    )
    c = TestClient(create_app(Settings(), router=router))
    assert c.post("/v1/chat/completions", json=payload(), headers=USER).status_code == 502


def test_provider_timeout_falls_back():
    router = Router(
        providers={"slow": SlowProvider(), "mock": MockProvider()},
        routes={},
        default_chain=["slow", "mock"],
        max_retries=0,
        retry_base_delay_seconds=0.001,
        timeout_seconds=0.05,
    )
    c = TestClient(create_app(Settings(), router=router))
    resp = c.post("/v1/chat/completions", json=payload(text="timeout test"), headers=USER)
    assert resp.status_code == 200 and resp.json()["provider"] == "mock"


def test_rate_limit_429():
    settings = Settings(rate_limit_capacity=2, rate_limit_refill_per_second=0.01)
    c = TestClient(create_app(settings))
    for i in range(2):
        assert c.post(
            "/v1/chat/completions", json=payload(text=f"msg {i}"), headers=USER
        ).status_code == 200
    limited = c.post("/v1/chat/completions", json=payload(text="msg 3"), headers=USER)
    assert limited.status_code == 429
    assert limited.json()["detail"]["error"] == "rate_limited"
    assert "retry-after" in limited.headers


def test_quota_exceeded():
    settings = Settings(
        api_keys={
            "k1": ApiKeyInfo("k1", role="user", request_quota=1, token_quota=100_000)
        }
    )
    c = TestClient(create_app(settings))
    headers = {"X-API-Key": "k1"}
    assert c.post("/v1/chat/completions", json=payload(text="one"), headers=headers).status_code == 200
    over = c.post("/v1/chat/completions", json=payload(text="two"), headers=headers)
    assert over.status_code == 429
    assert over.json()["detail"]["error"] == "quota_exceeded"


def test_cache_hit(client: TestClient):
    first = client.post("/v1/chat/completions", json=payload(text="cache  me"), headers=USER)
    # whitespace-normalized equivalent request hits the same cache entry
    second = client.post("/v1/chat/completions", json=payload(text="cache me"), headers=USER)
    assert first.headers["x-cache"] == "MISS" and first.json()["cached"] is False
    assert second.headers["x-cache"] == "HIT" and second.json()["cached"] is True
    assert second.json()["choices"] == first.json()["choices"]


def test_cost_and_usage_aggregation(client: TestClient):
    client.post("/v1/chat/completions", json=payload("mock-smart", "usage one"), headers=USER)
    client.post("/v1/chat/completions", json=payload("mock-smart", "usage two"), headers=ADMIN)
    mine = client.get("/v1/usage", headers=USER).json()
    assert mine["totals"]["requests"] == 1
    assert mine["totals"]["total_tokens"] > 0
    assert mine["totals"]["cost_usd"] > 0
    assert mine["usage"][0]["model"] == "mock-smart"
    # non-admin cannot see all keys; admin can
    assert client.get("/v1/usage?all_keys=true", headers=USER).status_code == 403
    everyone = client.get("/v1/usage?all_keys=true", headers=ADMIN).json()
    assert everyone["totals"]["requests"] == 2


def test_streaming_sse(client: TestClient):
    with client.stream(
        "POST", "/v1/chat/completions/stream", json=payload(text="stream hello"), headers=USER
    ) as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers["content-type"]
        body = "".join(resp.iter_text())
    assert "data:" in body
    assert "chat.completion.chunk" in body
    assert body.rstrip().endswith("data: [DONE]")
    # stream=true on the main endpoint also streams
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json=payload(text="stream flag", stream=True),
        headers=USER,
    ) as resp:
        assert "text/event-stream" in resp.headers["content-type"]
        assert "[DONE]" in "".join(resp.iter_text())
