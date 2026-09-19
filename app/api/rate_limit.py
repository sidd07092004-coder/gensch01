"""Lightweight in-memory per-IP rate limiting (no external dependencies).

A small sliding-window limiter keyed by ``scope:ip``.  The dependency factory
`rate_limit(max_requests, window_seconds, scope=...)` is reusable on any route:

    from app.api.rate_limit import rate_limit

    @router.post("/login", dependencies=[Depends(rate_limit(10, 60, scope="login"))])
    async def login(...): ...

Deployment notes:
  * The store lives in this process only. With multiple uvicorn workers each
    worker keeps its own counter (acceptable for coarse abuse protection;
    move to Redis if stricter cross-worker limits are required).
  * Behind a proxy, ``X-Forwarded-For`` is honored (left-most entry). Only
    trust it when the proxy strips the client-supplied header, otherwise an
    attacker can rotate the header to bypass the limit.
"""
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status

# Small constant so callers do not have to import Starlette directly.
TOO_MANY_REQUESTS = status.HTTP_429_TOO_MANY_REQUESTS


class _InMemorySlidingWindowLimiter:
    """Thread-safe sliding-window counter per key."""

    def __init__(self) -> None:
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, window_seconds: float) -> None:
        cutoff = time.monotonic() - window_seconds
        dq = self._hits[key]
        while dq and dq[0] < cutoff:
            dq.popleft()
        if not dq:
            self._hits.pop(key, None)

    def allow(self, key: str, max_requests: int, window_seconds: float) -> bool:
        with self._lock:
            self._prune(key, window_seconds)
            dq = self._hits[key]
            if len(dq) >= max_requests:
                return False
            dq.append(time.monotonic())
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


_limiter = _InMemorySlidingWindowLimiter()


def client_ip(request: Request) -> str:
    """Best-effort client IP: honor `X-Forwarded-For` when present, else the
    direct connection address."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip() or "unknown"
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def rate_limit(max_requests: int, window_seconds: int, *, scope: str = ""):
    """FastAPI dependency factory.

    Allows at most `max_requests` requests per `window_seconds` per IP for
    the given `scope`.  Responds 429 when exceeded.
    """
    if max_requests <= 0 or window_seconds <= 0:
        raise ValueError("rate_limit requires positive max_requests and window_seconds")

    def _dependency(request: Request) -> None:
        key = f"{scope}:{client_ip(request)}"
        if not _limiter.allow(key, max_requests, float(window_seconds)):
            raise HTTPException(
                status_code=TOO_MANY_REQUESTS,
                detail="Too many requests. Please try again later.",
            )

    return _dependency