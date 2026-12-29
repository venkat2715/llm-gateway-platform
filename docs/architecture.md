# Architecture

> Local/demo project. The default provider is a deterministic mock; there is
> no production deployment and no production usage or metrics behind this.

## Request flow

```mermaid
flowchart LR
    Client -->|X-API-Key| MW[Observability middleware<br/>request/trace ID, timing, JSON log]
    MW --> Auth[API-key auth + roles]
    Auth --> Guard[Token-bucket rate limit<br/>+ request/token quotas]
    Guard --> Cache{TTL cache<br/>normalized hash}
    Cache -->|hit: X-Cache HIT| Resp[Response + usage/cost record]
    Cache -->|miss| Router[Model router]
    Router -->|mock-*| Mock[MockProvider<br/>deterministic, no key]
    Router -->|gpt-*| OAI[OpenAI-compatible provider<br/>env-configured stub/client]
    OAI -.->|error / timeout / unconfigured<br/>retry + backoff, then fallback| Mock
    Mock --> Resp
    OAI --> Resp
    Resp --> Metrics[/metrics Prometheus text/]
    Resp --> Usage[/v1/usage aggregation/]
```

## Components

| Module | Responsibility |
| --- | --- |
| `app/main.py` | FastAPI app factory, routes, auth/quota/rate-limit guards, SSE |
| `app/providers.py` | `BaseProvider`, `MockProvider`, `OpenAICompatibleProvider`, `Router` (retry + backoff + fallback chain, per-attempt timeout) |
| `app/config.py` | Env-based `Settings`, API keys with roles and quotas |
| `app/cache.py` | In-memory TTL cache keyed by SHA-256 of the normalized request |
| `app/ratelimit.py` | Per-key token bucket |
| `app/cost.py` | Token estimate heuristic, per-model pricing table, usage aggregation by key/model |
| `app/metrics.py` | Hand-rolled Prometheus text exposition |
| `app/observability.py` | Request/trace ID middleware, structured JSON logging, tracing hook (contextvars + headers) |
| `app/models.py` | Pydantic request/response schemas |

## Routing rules

- `mock-*` → `[mock]`
- `gpt-*` → `[openai-compatible, mock]` (falls back to mock when the
  OpenAI-compatible endpoint is unconfigured, errors, or times out)
- anything else → `[mock]`

Each provider in a chain is retried `PROVIDER_MAX_RETRIES` times with
exponential backoff (`PROVIDER_RETRY_BASE_DELAY_SECONDS * 2^attempt`) and a
per-attempt timeout (`PROVIDER_TIMEOUT_SECONDS`) before moving to the next
provider. If every provider fails, the gateway returns `502`.

## State and its limits

Cache, rate-limit buckets, quotas and usage are **in-memory, single-process**.
That is deliberate for a local demo: it keeps dependencies to
FastAPI/Uvicorn/Pydantic, but it means state resets on restart and is not
shared across replicas. In Kubernetes with >1 replica each pod enforces its
own limits. The production version of this design would move that state to
Redis (cache + rate limiting + quotas) and usage records to a database —
see the README roadmap.

## Observability

- Every response carries `X-Request-ID` and `X-Trace-ID` (echoed if the
  client sends them, generated otherwise).
- One structured JSON log line per request: event, IDs, method, path,
  status, latency.
- `/metrics` exposes request counts, provider attempts by outcome, cache
  hit/miss, tokens by model/kind, estimated cost, and a latency summary in
  Prometheus text format.
- `/health` (liveness) and `/ready` (readiness, lists providers/models)
  back the Kubernetes probes.

## Security notes

- Demo keys exist only for local runs (`ALLOW_DEMO_KEYS=true`); the k8s
  ConfigMap sets it to `false`, and real keys come from a Secret created
  out-of-band (`k8s/secret.example.yaml` is a placeholder).
- Key secrets are never logged or used as metric labels; only the stable
  `key_id` label is.
- Roles: `admin` may read usage for all keys (`/v1/usage?all_keys=true`);
  `user` sees only its own.
