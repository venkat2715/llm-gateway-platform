from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from .cache import TTLCache, cache_key
from .config import ApiKeyInfo, Settings
from .cost import UsageStore, cost_usd
from .metrics import Metrics
from .models import ChatMessage, ChatRequest, ChatResponse, Choice, Usage
from .observability import ObservabilityMiddleware, log_event
from .providers import (
    BaseProvider,
    MockProvider,
    OpenAICompatibleProvider,
    ProviderError,
    Router,
)
from .ratelimit import TokenBucketLimiter

MODELS = ["mock-fast", "mock-smart", "gpt-4o-mini", "gpt-4o"]


def default_router(settings: Settings, metrics: Metrics) -> Router:
    providers: dict[str, BaseProvider] = {
        "mock": MockProvider(),
        "openai-compatible": OpenAICompatibleProvider(
            base_url=settings.openai_compatible_base_url,
            api_key=settings.openai_compatible_api_key,
            timeout=settings.provider_timeout_seconds,
        ),
    }
    return Router(
        providers=providers,
        routes={
            "mock-*": ["mock"],
            "gpt-*": ["openai-compatible", "mock"],  # fallback to mock locally
        },
        default_chain=["mock"],
        max_retries=settings.provider_max_retries,
        retry_base_delay_seconds=settings.provider_retry_base_delay_seconds,
        timeout_seconds=settings.provider_timeout_seconds,
        on_attempt=lambda p, o: metrics.provider_requests.__setitem__(
            (p, o), metrics.provider_requests[(p, o)] + 1
        ),
    )


def create_app(
    settings: Settings | None = None,
    router: Router | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    metrics = Metrics()
    usage_store = UsageStore()
    cache = TTLCache(ttl_seconds=settings.cache_ttl_seconds)
    limiter = TokenBucketLimiter(
        capacity=settings.rate_limit_capacity,
        refill_per_second=settings.rate_limit_refill_per_second,
    )
    router = router or default_router(settings, metrics)
    if router.on_attempt is None:
        router.on_attempt = lambda p, o: metrics.provider_requests.__setitem__(  # noqa: E731
            (p, o), metrics.provider_requests[(p, o)] + 1
        )

    app = FastAPI(title=settings.app_name, version="0.1.0")
    app.add_middleware(ObservabilityMiddleware, metrics=metrics)
    app.state.settings = settings
    app.state.metrics = metrics
    app.state.usage = usage_store
    app.state.cache = cache
    app.state.router = router

    # -- auth / guards -----------------------------------------------------
    def authenticate(
        x_api_key: str | None, authorization: str | None
    ) -> ApiKeyInfo:
        secret = x_api_key or (
            authorization.removeprefix("Bearer ").strip() if authorization else None
        )
        info = settings.api_keys.get(secret or "")
        if info is None:
            raise HTTPException(401, detail={"error": "invalid_or_missing_api_key"})
        return info

    def guard(info: ApiKeyInfo) -> None:
        allowed, retry_after = limiter.allow(info.key_id)
        if not allowed:
            raise HTTPException(
                429,
                detail={"error": "rate_limited", "retry_after_seconds": retry_after},
                headers={"Retry-After": str(max(1, int(retry_after)))},
            )
        requests_used, tokens_used = usage_store.totals_for_key(info.key_id)
        if requests_used >= info.request_quota or tokens_used >= info.token_quota:
            raise HTTPException(
                429,
                detail={
                    "error": "quota_exceeded",
                    "requests_used": requests_used,
                    "request_quota": info.request_quota,
                    "tokens_used": tokens_used,
                    "token_quota": info.token_quota,
                },
            )

    def record(info: ApiKeyInfo, resp: ChatResponse) -> None:
        # Cache hits still count as a request, but cost 0 (no provider call).
        charged_cost = 0.0 if resp.cached else resp.cost_usd
        usage_store.record(
            info.key_id,
            resp.model,
            resp.usage.prompt_tokens,
            resp.usage.completion_tokens,
            charged_cost,
            resp.cached,
        )
        metrics.tokens[(resp.model, "prompt")] += resp.usage.prompt_tokens
        metrics.tokens[(resp.model, "completion")] += resp.usage.completion_tokens
        metrics.cost_usd_total = round(metrics.cost_usd_total + charged_cost, 8)

    async def handle_chat(request: ChatRequest, info: ApiKeyInfo, request_id: str) -> ChatResponse:
        key = cache_key(request)
        hit = cache.get(key)
        if hit is not None:
            metrics.cache["hit"] += 1
            resp = ChatResponse(**{**hit, "cached": True, "request_id": request_id})
            record(info, resp)
            log_event("cache_hit", key_id=info.key_id, model=request.model)
            return resp
        metrics.cache["miss"] += 1
        try:
            result = await router.complete(request)
        except ProviderError as exc:
            log_event("provider_failure", key_id=info.key_id, error=str(exc))
            raise HTTPException(502, detail={"error": "all_providers_failed", "message": str(exc)}) from exc
        resp = ChatResponse(
            id=f"chatcmpl-{uuid.uuid4().hex[:12]}",
            created=int(time.time()),
            model=request.model,
            provider=result.provider,
            choices=[Choice(message=ChatMessage(role="assistant", content=result.text))],
            usage=Usage(
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                total_tokens=result.prompt_tokens + result.completion_tokens,
            ),
            cost_usd=cost_usd(request.model, result.prompt_tokens, result.completion_tokens),
            cached=False,
            request_id=request_id,
        )
        cache.set(key, resp.model_dump())
        record(info, resp)
        return resp

    # -- routes ------------------------------------------------------------
    @app.get("/")
    async def root() -> dict:
        return {"service": settings.app_name, "docs": "/docs", "health": "/health"}

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/ready")
    async def ready() -> dict:
        return {
            "status": "ready",
            "providers": sorted(router.providers),
            "models": MODELS,
        }

    @app.get("/metrics", response_class=PlainTextResponse)
    async def metrics_endpoint() -> PlainTextResponse:
        return PlainTextResponse(
            metrics.render(), media_type="text/plain; version=0.0.4"
        )

    @app.get("/v1/models")
    async def models(
        x_api_key: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ) -> dict:
        authenticate(x_api_key, authorization)
        return {"object": "list", "data": [{"id": m, "object": "model"} for m in MODELS]}

    @app.post("/v1/chat/completions")
    async def chat(
        payload: ChatRequest,
        request: Request,
        x_api_key: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ):
        info = authenticate(x_api_key, authorization)
        guard(info)
        if payload.stream:
            return StreamingResponse(
                sse_stream(payload, info, request.state.request_id),
                media_type="text/event-stream",
            )
        resp = await handle_chat(payload, info, request.state.request_id)
        return JSONResponse(
            resp.model_dump(),
            headers={"X-Cache": "HIT" if resp.cached else "MISS"},
        )

    async def sse_stream(
        payload: ChatRequest, info: ApiKeyInfo, request_id: str
    ) -> AsyncIterator[str]:
        """Simulated SSE streaming (mock chunks a completed response)."""
        resp = await handle_chat(payload, info, request_id)
        text = resp.choices[0].message.content
        for word in text.split(" "):
            chunk = {
                "id": resp.id,
                "object": "chat.completion.chunk",
                "model": resp.model,
                "provider": resp.provider,
                "cached": resp.cached,
                "request_id": request_id,
                "choices": [{"index": 0, "delta": {"content": word + " "}}],
            }
            yield f"data: {json.dumps(chunk)}\n\n"
        yield f"data: {json.dumps({'usage': resp.usage.model_dump(), 'cost_usd': resp.cost_usd})}\n\n"
        yield "data: [DONE]\n\n"

    @app.post("/v1/chat/completions/stream")
    async def chat_stream(
        payload: ChatRequest,
        request: Request,
        x_api_key: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ) -> StreamingResponse:
        info = authenticate(x_api_key, authorization)
        guard(info)
        return StreamingResponse(
            sse_stream(payload, info, request.state.request_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/v1/usage")
    async def usage(
        all_keys: bool = False,
        x_api_key: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ) -> dict:
        info = authenticate(x_api_key, authorization)
        if all_keys and info.role != "admin":
            raise HTTPException(403, detail={"error": "admin_role_required"})
        return usage_store.report(key_id=None if all_keys else info.key_id)

    return app


app = create_app()
