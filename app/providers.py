from __future__ import annotations

import asyncio
import hashlib
import json
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass

from .cost import estimate_tokens
from .models import ChatRequest


class ProviderError(Exception):
    """Provider failed (network, upstream error, not configured, timeout)."""


@dataclass
class ProviderResult:
    text: str
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int


class BaseProvider(ABC):
    name: str = "base"

    @abstractmethod
    async def complete(self, request: ChatRequest) -> ProviderResult:
        raise NotImplementedError

    async def stream(self, request: ChatRequest) -> AsyncIterator[str]:
        """Default: chunk a completed response. Honest simulated streaming."""
        result = await self.complete(request)
        for word in result.text.split(" "):
            yield word + " "
            await asyncio.sleep(0)


class MockProvider(BaseProvider):
    """Deterministic local provider. Works with no API key; not a real LLM."""

    name = "mock"

    async def complete(self, request: ChatRequest) -> ProviderResult:
        last_user = next(
            (m.content for m in reversed(request.messages) if m.role == "user"),
            request.messages[-1].content,
        )
        digest = hashlib.sha256(last_user.encode()).hexdigest()[:8]
        text = f"[mock:{request.model}:{digest}] Echo: {last_user}"
        prompt = sum(estimate_tokens(m.content) for m in request.messages)
        return ProviderResult(
            text=text,
            provider=self.name,
            model=request.model,
            prompt_tokens=prompt,
            completion_tokens=estimate_tokens(text),
        )


class OpenAICompatibleProvider(BaseProvider):
    """Stub/client for any OpenAI-compatible /chat/completions endpoint.

    Configured via env (see .env.example). Uses only the stdlib HTTP client
    to keep dependencies light. Raises ProviderError when not configured,
    which is exactly what triggers the router's fallback chain.
    """

    name = "openai-compatible"

    def __init__(self, base_url: str = "", api_key: str = "", timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def _complete_sync(self, request: ChatRequest) -> ProviderResult:
        if not self.configured:
            raise ProviderError("openai-compatible provider not configured")
        payload = json.dumps(
            {
                "model": request.model,
                "messages": [m.model_dump() for m in request.messages],
                "temperature": request.temperature,
                "max_tokens": request.max_tokens,
            }
        ).encode()
        http_request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=payload,
            headers={
                "Content-Type": "application/json",
                **({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}),
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(http_request, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode())
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ProviderError(f"openai-compatible request failed: {exc}") from exc
        try:
            text = data["choices"][0]["message"]["content"]
            usage = data.get("usage") or {}
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("unexpected openai-compatible response shape") from exc
        prompt = int(usage.get("prompt_tokens") or sum(
            estimate_tokens(m.content) for m in request.messages
        ))
        completion = int(usage.get("completion_tokens") or estimate_tokens(text))
        return ProviderResult(text, self.name, request.model, prompt, completion)

    async def complete(self, request: ChatRequest) -> ProviderResult:
        return await asyncio.to_thread(self._complete_sync, request)


@dataclass
class Router:
    """Model -> ordered provider chain, with retry + exponential backoff."""

    providers: dict[str, BaseProvider]
    routes: dict[str, list[str]]
    default_chain: list[str]
    max_retries: int = 2
    retry_base_delay_seconds: float = 0.05
    timeout_seconds: float = 10.0
    on_attempt: object = None  # optional callable(provider, outcome)

    def chain_for(self, model: str) -> list[str]:
        if model in self.routes:
            return self.routes[model]
        for prefix, chain in self.routes.items():
            if prefix.endswith("*") and model.startswith(prefix[:-1]):
                return chain
        return self.default_chain

    async def complete(self, request: ChatRequest) -> ProviderResult:
        errors: list[str] = []
        for provider_name in self.chain_for(request.model):
            provider = self.providers.get(provider_name)
            if provider is None:
                continue
            for attempt in range(self.max_retries + 1):
                try:
                    result = await asyncio.wait_for(
                        provider.complete(request), timeout=self.timeout_seconds
                    )
                    if self.on_attempt:
                        self.on_attempt(provider_name, "success")
                    return result
                except Exception as exc:  # ProviderError, TimeoutError, upstream
                    if self.on_attempt:
                        self.on_attempt(provider_name, "error")
                    errors.append(f"{provider_name}: {exc}")
                    if attempt < self.max_retries:
                        await asyncio.sleep(
                            self.retry_base_delay_seconds * (2**attempt)
                        )
            # retries exhausted for this provider -> fall through to next in chain
        raise ProviderError("all providers failed: " + "; ".join(errors))
