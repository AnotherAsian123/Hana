"""A polite async HTTP client.

- When Hana shares Gluetun's network namespace (recommended), all traffic
  already exits through the VPN and ``proxy`` is empty. When Hana runs on a
  normal bridge network, set ``proxy`` to Gluetun's HTTP proxy instead.
- Per-domain courtesy rate limiting with jitter.
- Cookie persistence per provider via one ``httpx.AsyncClient`` each.
- ``trust_env=False`` so stray HTTP(S)_PROXY variables never leak traffic
  around the VPN or send LAN calls into it.
"""
from __future__ import annotations

import asyncio
import random
import time
from typing import Optional
from urllib.parse import urlsplit

import httpx

from .config import NetConfig


class RateLimiter:
    """Per-host minimum spacing with jitter, safe across tasks.

    Each host has its own lock so a slow host never stalls the others.
    """

    def __init__(self, min_interval: float, jitter: float):
        self.min_interval = min_interval
        self.jitter = jitter
        self._last: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def wait(self, host: str) -> None:
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            last = self._last.get(host, 0.0)
            gap = self.min_interval + random.uniform(0.0, self.jitter)
            delta = last + gap - now
            if delta > 0:
                await asyncio.sleep(delta)
            self._last[host] = time.monotonic()


def host_of(url: str) -> str:
    try:
        return urlsplit(url).hostname or url
    except ValueError:
        return url


class HttpClient:
    """Wrapper around one ``httpx.AsyncClient`` per provider."""

    def __init__(self, cfg: NetConfig):
        self.cfg = cfg
        self._clients: dict[str, httpx.AsyncClient] = {}
        self._imp_sessions: dict = {}
        self.limiter = RateLimiter(cfg.min_interval, cfg.jitter)

    def _client(self, provider: str) -> httpx.AsyncClient:
        if provider not in self._clients:
            self._clients[provider] = httpx.AsyncClient(
                proxy=(self.cfg.provider_proxies.get(provider, self.cfg.proxy)
                       if self.cfg.provider_proxies else self.cfg.proxy) or None,
                headers={
                    "User-Agent": self.cfg.user_agent,
                    "Accept-Language": "ja,en-US;q=0.8,en;q=0.6",
                    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                },
                timeout=httpx.Timeout(self.cfg.timeout, connect=15.0),
                follow_redirects=True,
                trust_env=False,
            )
        return self._clients[provider]

    async def get(self, provider: str, url: str, *,
                  headers: Optional[dict[str, str]] = None,
                  params: Optional[dict] = None) -> httpx.Response:
        await self.limiter.wait(host_of(url))
        return await self._client(provider).get(url, headers=headers or {}, params=params or None)

    @property
    def can_impersonate(self) -> bool:
        try:
            import curl_cffi  # noqa: F401
            return self.cfg.impersonate
        except Exception:
            return False

    async def get_impersonate(self, provider: str, url: str, *,
                              headers: Optional[dict[str, str]] = None,
                              params: Optional[dict] = None) -> tuple[int, bytes, str]:
        """GET with a real Chrome TLS/HTTP2 fingerprint (curl_cffi)."""
        from curl_cffi.requests import AsyncSession
        if provider not in self._imp_sessions:
            proxy = (self.cfg.provider_proxies.get(provider, self.cfg.proxy)
                     if self.cfg.provider_proxies else self.cfg.proxy) or None
            self._imp_sessions[provider] = AsyncSession(
                impersonate="chrome", timeout=self.cfg.timeout, allow_redirects=True,
                proxies={"http": proxy, "https": proxy} if proxy else None)
        await self.limiter.wait(host_of(url))
        hdrs = {"Accept-Language": "ja,en-US;q=0.8,en;q=0.6", **(headers or {})}
        r = await self._imp_sessions[provider].get(url, headers=hdrs, params=params)
        return r.status_code, r.content, str(r.url)

    async def post(self, provider: str, url: str, *,
                   headers: Optional[dict[str, str]] = None,
                   json: Optional[dict] = None,
                   data: Optional[dict] = None) -> httpx.Response:
        await self.limiter.wait(host_of(url))
        return await self._client(provider).post(url, headers=headers or {}, json=json, data=data)

    async def download(self, provider: str, url: str, *,
                       headers: Optional[dict[str, str]] = None) -> tuple[bytes, str]:
        """Return ``(body, final_url)``; raises on HTTP errors."""
        await self.limiter.wait(host_of(url))
        r = await self._client(provider).get(url, headers=headers or {})
        r.raise_for_status()
        return r.content, str(r.url)

    async def aclose(self) -> None:
        for c in self._clients.values():
            await c.aclose()
        self._clients.clear()
        for sess in self._imp_sessions.values():
            try:
                await sess.close()
            except Exception:  # pragma: no cover
                pass
        self._imp_sessions.clear()
