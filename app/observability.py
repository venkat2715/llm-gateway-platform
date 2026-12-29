from __future__ import annotations

import contextvars
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "request_id", default="-"
)
trace_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "trace_id", default="-"
)

logger = logging.getLogger("llm_gateway")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def log_event(event: str, **fields: object) -> None:
    """Structured JSON log line with request/trace correlation IDs."""
    logger.info(
        json.dumps(
            {
                "event": event,
                "request_id": request_id_var.get(),
                "trace_id": trace_id_var.get(),
                **fields,
            }
        )
    )


class ObservabilityMiddleware(BaseHTTPMiddleware):
    """Assign request/trace IDs, time the request, emit a JSON access log.

    Tracing hook: IDs are stored in contextvars and echoed as headers, so a
    real tracer (e.g. OpenTelemetry) can be dropped in here later without
    touching handlers.
    """

    def __init__(self, app, metrics) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self.metrics = metrics

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        trace_id = request.headers.get("x-trace-id") or uuid.uuid4().hex
        request_id_var.set(request_id)
        trace_id_var.set(trace_id)
        request.state.request_id = request_id
        request.state.trace_id = trace_id
        start = time.perf_counter()
        response = await call_next(request)
        elapsed = time.perf_counter() - start
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Trace-ID"] = trace_id
        path = request.url.path
        self.metrics.requests[(request.method, path, str(response.status_code))] += 1
        self.metrics.observe_latency(path, elapsed)
        log_event(
            "http_request",
            method=request.method,
            path=path,
            status=response.status_code,
            latency_ms=round(elapsed * 1000, 3),
        )
        return response
