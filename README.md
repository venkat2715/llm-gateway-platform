# LLM Gateway Platform

A small, runnable **LLM gateway** built with Python + FastAPI: one
OpenAI-shaped API in front of multiple providers, with routing and fallback,
API-key auth with quotas, rate limiting, response caching, cost/usage
tracking, SSE streaming, and Prometheus-style metrics. Ships with a
Dockerfile, docker-compose, Kubernetes manifests, and GitHub Actions CI.

> **Honest scope note:** this is a local/demo project. The default provider
> is a deterministic **mock** (it echoes your prompt; it is not a real LLM),
> streaming is **simulated** by chunking a completed mock response, token
> counts are a rough heuristic, prices are an illustrative table, and all
> state is in-memory. There is no production deployment and no production
> usage/metrics. It runs end-to-end with **no API key**.

## Features

- **Provider abstraction** — `MockProvider` (deterministic, no key) and
  `OpenAICompatibleProvider` (any `/chat/completions` endpoint, configured
  via env; stdlib HTTP client, no extra dependency).
- **Routing + fallback** — by model name (`mock-*` → mock; `gpt-*` →
  OpenAI-compatible, then mock). Per-provider retry with exponential
  backoff and timeout; `502` only if the whole chain fails.
- **API keys, roles, quotas** — per-key request + token budgets;
  `admin` vs `user` roles. Demo keys only in `.env.example`/local defaults.
- **Rate limiting** — per-key token bucket, `429` + `Retry-After`.
- **Response cache** — in-memory TTL cache keyed by a hash of the
  normalized request; `X-Cache: HIT|MISS` header and `cached` field.
  Cache hits cost $0 (no provider call) but still count as requests.
- **Cost tracking** — per-request token estimate + per-model pricing table;
  `GET /v1/usage` aggregates by key/model (admins can see all keys).
- **Streaming** — Server-Sent Events at `POST /v1/chat/completions/stream`
  (or `"stream": true`), ending with a usage chunk and `[DONE]`.
- **Observability** — `/health`, `/ready`, `/metrics` (hand-rolled
  Prometheus text), structured JSON logs, request/trace IDs on every
  response (`X-Request-ID`, `X-Trace-ID`) with a tracing hook in middleware.
- **Tests** — routing, fallback, retry, timeout, auth, rate-limit 429,
  quota exceeded, cache hit, cost/usage, streaming, metrics/health.
- **Deploy** — Dockerfile (non-root, healthcheck), docker-compose,
  `k8s/` manifests (namespace, ConfigMap, Secret placeholder, Deployment
  with probes/resources, Service, Ingress, HPA), GitHub Actions CI.

## Architecture

```mermaid
flowchart LR
    Client -->|X-API-Key| MW[Middleware: IDs, timing, JSON log]
    MW --> Guard[Auth + rate limit + quotas]
    Guard --> Cache{TTL cache}
    Cache -->|hit| Resp[Response + usage/cost]
    Cache -->|miss| Router[Model router: retry, backoff, fallback]
    Router --> Mock[MockProvider]
    Router --> OAI[OpenAI-compatible provider]
    OAI -.->|error/timeout| Mock
    Mock --> Resp
    OAI --> Resp
```

See [docs/architecture.md](docs/architecture.md) for component detail.

## Setup and run

Requires Python 3.11+.

```bash
cd llm-gateway-platform
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # optional; demo defaults work without it
uvicorn app.main:app --reload --port 8000
```

Or with Docker:

```bash
docker compose up --build
# or: docker build -t llm-gateway-platform . && docker run -p 8000:8000 llm-gateway-platform
```

Demo keys (local only): `demo-admin-key` (admin), `demo-user-key` (user),
`demo-limited-key` (tiny quota, handy for seeing `429 quota_exceeded`).

To use a real OpenAI-compatible endpoint, set `OPENAI_COMPATIBLE_BASE_URL`
(e.g. `https://api.openai.com/v1`) and `OPENAI_COMPATIBLE_API_KEY` in your
environment, then call a `gpt-*` model. Without them, `gpt-*` requests fall
back to the mock provider.

## API examples

Chat completion:

```bash
curl -s http://localhost:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: demo-user-key' \
  -d '{"model":"mock-fast","messages":[{"role":"user","content":"hello gateway"}]}'
```

Repeat the same request to see `X-Cache: HIT` (add `-i` to view headers).
Try `"model":"mock-smart"` for a non-zero demo cost, or `"model":"gpt-4o-mini"`
to exercise the fallback chain locally.

Streaming (SSE, simulated from the mock provider):

```bash
curl -N http://localhost:8000/v1/chat/completions/stream \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: demo-user-key' \
  -d '{"model":"mock-fast","messages":[{"role":"user","content":"stream hello"}]}'
```

Usage, models, health, metrics:

```bash
curl -s http://localhost:8000/v1/usage -H 'X-API-Key: demo-user-key'
curl -s 'http://localhost:8000/v1/usage?all_keys=true' -H 'X-API-Key: demo-admin-key'
curl -s http://localhost:8000/v1/models -H 'X-API-Key: demo-user-key'
curl -s http://localhost:8000/health
curl -s http://localhost:8000/ready
curl -s http://localhost:8000/metrics
```

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

## Kubernetes deploy

Manifests are in `k8s/`. The Secret file is a **placeholder** — create the
real secret out-of-band and never commit real keys. Demo keys are disabled
in the ConfigMap (`ALLOW_DEMO_KEYS=false`), so provide real gateway keys via
`API_KEYS_JSON` in the Secret.

```bash
docker build -t llm-gateway-platform:latest .
# For a local cluster (kind/minikube), load the image, e.g.:
#   kind load docker-image llm-gateway-platform:latest
#   minikube image load llm-gateway-platform:latest

kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/configmap.yaml
kubectl -n llm-gateway create secret generic llm-gateway-secrets \
  --from-literal=OPENAI_COMPATIBLE_API_KEY='<real-key-or-empty>' \
  --from-literal=API_KEYS_JSON='{"<gateway-key>":{"key_id":"admin","role":"admin"}}'
kubectl apply -f k8s/deployment.yaml -f k8s/service.yaml -f k8s/hpa.yaml
kubectl apply -f k8s/ingress.yaml   # needs an nginx ingress controller + DNS/hosts entry

kubectl -n llm-gateway rollout status deployment/llm-gateway
kubectl -n llm-gateway port-forward svc/llm-gateway 8000:80
curl -s http://localhost:8000/health
```

Note: with multiple replicas, cache/rate-limit/quota/usage state is per-pod
(in-memory). That is a known demo limitation, listed under tradeoffs.

## Design tradeoffs

- **Light dependencies** (FastAPI, Uvicorn, Pydantic only): the metrics
  exposition, token bucket, cache, and the OpenAI-compatible client are
  hand-rolled/stdlib. Fewer moving parts to run locally; a production build
  would use `prometheus_client`, a real HTTP client with connection pooling,
  and OpenTelemetry.
- **In-memory state** instead of Redis/Postgres: zero-setup demo, but state
  resets on restart and is not shared across replicas, so quotas/rate limits
  are per-process. The interfaces (`TTLCache`, `TokenBucketLimiter`,
  `UsageStore`) are small and swappable.
- **Token estimation** (~4 chars/token) instead of a real tokenizer:
  good enough to demonstrate cost accounting; wrong in detail per model.
- **Simulated streaming**: the mock chunks a completed response into SSE
  events, which exercises the client contract but not true token streaming
  or backpressure. The OpenAI-compatible provider currently also completes
  then chunks.
- **Fallback to mock** for `gpt-*` locally keeps the demo working with no
  key, at the risk of masking a misconfigured real provider — the response
  always names the `provider` that actually served it, and provider
  attempts are counted in `/metrics`.
- **Cache key** includes model/messages/temperature/max_tokens after
  whitespace normalization; it does not vary by API key, so identical
  prompts share entries across keys (fine for a demo, a policy decision in
  production).

## Roadmap

- Redis-backed cache, rate limiting, and quotas for multi-replica correctness
- Persistent usage/billing records (Postgres) and per-key budget alerts
- Real tokenizers per model and provider-reported usage reconciliation
- True upstream streaming with backpressure and client-disconnect handling
- OpenTelemetry tracing export; Grafana dashboard for `/metrics`
- More providers (Anthropic, local Ollama) and weighted/latency-based routing
- Request/response guardrails (PII redaction, prompt-size limits per role)

## Project layout

```
app/            FastAPI app: providers, router, cache, rate limit, cost, metrics
tests/          pytest + TestClient suite
k8s/            namespace, configmap, secret placeholder, deployment, service, ingress, HPA
docs/           architecture notes
Dockerfile, docker-compose.yml, .github/workflows/ci.yml, .env.example
```
