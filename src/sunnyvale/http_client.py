"""Shared async HTTP client with SSRF validation, retries, rate limiting, and SQLite caching."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx

from sunnyvale.config import Settings, get_settings
from sunnyvale.security import SecurityError, validate_public_url

logger = logging.getLogger("sunnyvale.http")

USER_AGENT = "Sunnyvale/0.1 (+https://github.com/mcdermatt/sunnyvale; self-hosted MCP agent infra)"


@dataclass
class HTTPResponseData:
    url: str
    status_code: int
    headers: dict[str, str]
    content: bytes
    from_cache: bool = False

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.content.decode("utf-8"))


class _TokenBucket:
    """Simple async per-provider rate limiter."""

    def __init__(self, rate_per_sec: float, capacity: float = 2.0) -> None:
        self._rate = rate_per_sec
        self._capacity = capacity
        self._tokens = capacity
        self._updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._updated
            self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
            self._updated = now
            if self._tokens < 1.0:
                wait = (1.0 - self._tokens) / self._rate
                await asyncio.sleep(wait)
                self._tokens = 0.0
                self._updated = time.monotonic()
            else:
                self._tokens -= 1.0


class _SQLiteCache:
    """Lightweight persistent SQLite HTTP cache (separate from user knowledge DB)."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS http_cache (
                    cache_key TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    headers_json TEXT NOT NULL,
                    body BLOB NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_http_cache_expires ON http_cache(expires_at)"
            )

    def get(self, key: str) -> HTTPResponseData | None:
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT url, status_code, headers_json, body, expires_at FROM http_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            if row[4] < now:
                conn.execute("DELETE FROM http_cache WHERE cache_key = ?", (key,))
                return None
            return HTTPResponseData(
                url=row[0],
                status_code=row[1],
                headers=json.loads(row[2]),
                content=bytes(row[3]),
                from_cache=True,
            )

    def set(self, key: str, resp: HTTPResponseData, ttl_seconds: int) -> None:
        expires_at = time.time() + ttl_seconds
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO http_cache
                (cache_key, url, status_code, headers_json, body, expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    resp.url,
                    resp.status_code,
                    json.dumps(resp.headers),
                    resp.content,
                    expires_at,
                ),
            )

    def clear_expired(self) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM http_cache WHERE expires_at < ?", (time.time(),))
            return cur.rowcount


# Default per-provider rate limits (requests/sec)
_DEFAULT_PROVIDER_RATES: dict[str, tuple[float, float]] = {
    "searxng": (5.0, 10.0),
    "web": (4.0, 8.0),
    "wikipedia": (5.0, 10.0),
    "stackoverflow": (2.0, 5.0),
    "github": (2.0, 5.0),
    "context7": (2.0, 4.0),
    "arxiv": (0.4, 1.0),  # arXiv asks for ~1 req per 3s
    "semantic_scholar": (0.8, 2.0),
    "openalex": (5.0, 10.0),
    "crossref": (5.0, 10.0),
}


class SafeHTTPClient:
    """Async HTTP client with SSRF guard, redirect validation, retries, rate limits, and cache."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._semaphore = asyncio.Semaphore(self._settings.max_concurrency)
        self._cache = _SQLiteCache(self._settings.cache_db_path)
        self._buckets: dict[str, _TokenBucket] = {
            name: _TokenBucket(rate, cap)
            for name, (rate, cap) in _DEFAULT_PROVIDER_RATES.items()
        }
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._settings.http_timeout_seconds),
            follow_redirects=False,  # We validate every redirect hop manually
            headers={"User-Agent": USER_AGENT},
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )

    async def close(self) -> None:
        await self._client.aclose()

    def _bucket(self, provider: str) -> _TokenBucket:
        if provider not in self._buckets:
            self._buckets[provider] = _TokenBucket(3.0, 6.0)
        return self._buckets[provider]

    @staticmethod
    def _cache_key(method: str, url: str, params: dict[str, Any] | None) -> str:
        raw = json.dumps({"m": method, "u": url, "p": params or {}}, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    async def request(
        self,
        method: str,
        url: str,
        *,
        provider: str = "web",
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        allow_private: bool = False,
        cache_ttl: int | None = None,
        max_bytes: int | None = None,
        max_retries: int = 2,
        timeout: float | None = None,
    ) -> HTTPResponseData:
        """Perform a safe HTTP request with optional caching, retries, and SSRF checks."""
        method_upper = method.upper()
        use_cache = method_upper == "GET" and (
            cache_ttl is None or cache_ttl > 0
        ) and json_body is None
        ttl = self._settings.cache_ttl_seconds if cache_ttl is None else cache_ttl
        byte_limit = max_bytes or self._settings.max_download_bytes

        cache_key = self._cache_key(method_upper, url, params) if use_cache else ""
        if use_cache:
            cached = await asyncio.to_thread(self._cache.get, cache_key)
            if cached is not None:
                return cached

        await self._bucket(provider).acquire()

        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                async with self._semaphore:
                    resp = await self._send_with_safe_redirects(
                        method_upper,
                        url,
                        params=params,
                        headers=headers,
                        json_body=json_body,
                        allow_private=allow_private,
                        max_bytes=byte_limit,
                        timeout=timeout,
                    )
                if resp.status_code in (429, 502, 503, 504) and attempt < max_retries:
                    backoff = min(6.0, (2**attempt) * 0.75)
                    logger.warning(
                        "Provider %s returned %s for %s; retrying in %.2fs",
                        provider,
                        resp.status_code,
                        url,
                        backoff,
                    )
                    await asyncio.sleep(backoff)
                    continue

                if use_cache and 200 <= resp.status_code < 300 and len(resp.content) <= 4 * 1024 * 1024:
                    await asyncio.to_thread(self._cache.set, cache_key, resp, ttl)
                return resp

            except SecurityError:
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt < max_retries:
                    backoff = min(6.0, (2**attempt) * 0.75)
                    logger.warning(
                        "Transient HTTP error for %s (%s): %s; retrying in %.2fs",
                        provider,
                        url,
                        exc,
                        backoff,
                    )
                    await asyncio.sleep(backoff)
                else:
                    raise

        assert last_exc is not None
        raise last_exc

    async def _send_with_safe_redirects(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None,
        headers: dict[str, str] | None,
        json_body: dict[str, Any] | None,
        allow_private: bool,
        max_bytes: int,
        timeout: float | None,
        max_redirects: int = 5,
    ) -> HTTPResponseData:
        current_url = url
        current_params = params
        req_timeout = httpx.Timeout(timeout) if timeout is not None else None

        for hop in range(max_redirects + 1):
            if not allow_private:
                await validate_public_url(current_url)

            async with self._client.stream(
                method,
                current_url,
                params=current_params if hop == 0 else None,
                headers=headers,
                json=json_body if hop == 0 else None,
                timeout=req_timeout,
            ) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if not location:
                        break
                    next_url = urljoin(str(response.url), location)
                    if not allow_private:
                        await validate_public_url(next_url)
                    current_url = next_url
                    if response.status_code == 303:
                        method = "GET"
                        json_body = None
                    continue

                content_length = response.headers.get("content-length")
                if content_length and content_length.isdigit() and int(content_length) > max_bytes:
                    raise SecurityError(
                        f"Response size ({content_length} bytes) exceeds limit ({max_bytes} bytes)."
                    )

                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise SecurityError(
                            f"Downloaded content exceeded maximum allowed size ({max_bytes} bytes)."
                        )
                    chunks.append(chunk)

                return HTTPResponseData(
                    url=str(response.url),
                    status_code=response.status_code,
                    headers={k.lower(): v for k, v in response.headers.items()},
                    content=b"".join(chunks),
                    from_cache=False,
                )

        raise SecurityError(f"Exceeded maximum redirect hops ({max_redirects}) for {url}.")

    async def get(self, url: str, **kwargs: Any) -> HTTPResponseData:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> HTTPResponseData:
        return await self.request("POST", url, **kwargs)
