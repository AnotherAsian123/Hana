"""A polite, proxied async HTTP client.

- All traffic goes through the Gluetun proxy by default (the scraper is
  expected to run on the home LAN but *speak* through the VPN).
- Per-domain courtesy rate limiting with jitter: no two requests to the same
  host fire closer than ``min_interval`` seconds, plus a random jitter, so a
  burst of work does not look like a scanner.
- Cookie persistence per provider via a shared ``httpx.AsyncClient`` so
  JavBus-style cookie gates (dv=1 / age=verified) are retained.
"""
from __future__ import annotations

import asyncio
import random
import time
from typing import Optional

import httpx

from .config import NetConfig


class RateLimiter:
    """Per-host minimum spacing with jitter, safe across tasks."""

    def __init__(self, min_interval: float, jitter: float):
        self.min_interval = min_interval
        self.jitter = jitter
        self._last: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def wait(self, host: str) -> None:
        async with self._lock:
            now = time.monotonic()
            last = self._last.get(host, 0.0)
            gap = self.min_interval + random.uniform(0.0, self.jitter)
            delta = last + gap - now
            if delta > 0:
                await asyncio.sleep(delta)
            self._last[host] = time.monotonic()


class HttpClient:
    """Wrapper around one or more ``httpx.AsyncClient`` instances."""

    def __init__(self, cfg: NetConfig):
        self.cfg = cfg
        self._clients: dict[str, httpx.AsyncClient] = {}
        self.limiter = RateLimiter(cfg.min_interval, cfg.jitter)

    def _client(self, provider: str) -> httpx.AsyncClient:
        if provider not in self._clients:
            headers = {
                "User-Agent": self.cfg.user_agent,
                "Accept-Language": "en-US,en;q=0.9",
            }
            # provider-specific extra headers (cookies, referer) are set by
            # the provider on each request to keep this class generic
            self._clients[provider] = httpx.AsyncClient(
                proxy=self.cfg.proxy or None,
                headers=headers,
                timeout=httpx.Timeout(self.cfg.timeout, connect=15.0),
                follow_redirects=True,
                http2=False,
            )
        return self._clients[provider]

    async def get(
        self,
        provider: str,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        params: Optional[dict] = None,
    ) -> httpx.Response:
        client = self._client(provider)
        host = url.split("/")[2] if url.startswith("http") else provider
        await self.limiter.wait(host)
        return await client.get(url, headers=headers or {}, params=params or {})

    async def head(
        self,
        provider: str,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
    ) -> httpx.Response:
        client = self._client(provider)
        host = url.split("/")[2] if url.startswith("http") else provider
        await self.limiter.wait(host)
        return await client.head(url, headers=headers or {}, follow_redirects=True)

    async def download(
        self,
        provider: str,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
    ) -> bytes:
        client = self._client(provider)
        host = url.split("/")[2] if url.startswith("http") else provider
        await self.limiter.wait(host)
        r = await client.get(url, headers=headers or {})
        r.raise_for_status()
        return r.content

    async def aclose(self) -> None:
        for c in self._clients.values():
            await c.aclose()
        self._clients.clear()
