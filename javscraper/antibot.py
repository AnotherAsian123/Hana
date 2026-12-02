"""Anti-bot fallback ladder.

Each fetch returns a :class:`~javscraper.models.Verdict`. The fetcher
escalates tiers only when it needs to:

  1. HTTP + cookies + UA + referer          (cheap; covers JavBus, FANZA)
  2. one retry with backoff                  (soft blocks, transient 429s)
  3. Playwright headless Chromium (+stealth) (JS challenge / redirect)

Tier outcomes are counted per provider (``/v1/stats``) so you can see where a
wall sits. A GEO_BLOCK verdict short-circuits the ladder: no amount of
retrying fixes a VPN exit in the wrong country.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable, Optional
from urllib.parse import urlsplit

from .config import BrowserConfig, NetConfig
from .httpclient import HttpClient
from .models import ProviderResult, Verdict

log = logging.getLogger("javscraper.antibot")

TIER_NAMES = {1: "http", 2: "backoff", 3: "browser"}


def classify(status_code: int, final_url: str, body: bytes, *,
             challenge_markers: tuple[str, ...],
             geo_markers: tuple[str, ...] = ()) -> Verdict:
    """Turn a raw HTTP outcome into a :class:`Verdict`."""
    low = body[:6000].decode("utf-8", "ignore").lower()
    url = final_url.lower()
    if geo_markers and any(m.lower() in url or m.lower() in low for m in geo_markers):
        return Verdict.GEO_BLOCK
    if status_code == 404 or status_code == 410:
        return Verdict.NOT_FOUND
    hit = any(m.lower() in low or m.lower() in url for m in challenge_markers)
    if status_code in (403, 429, 503):
        return Verdict.CHALLENGE if hit else Verdict.SOFT_BLOCK
    if status_code >= 500 or status_code in (301, 302, 303, 307, 308):
        return Verdict.SOFT_BLOCK
    if hit:
        return Verdict.CHALLENGE
    return Verdict.SUCCESS


def _cookies_for(url: str, header: str) -> list[dict]:
    host = urlsplit(url).hostname or ""
    domain = "." + ".".join(host.split(".")[-2:]) if host.count(".") >= 1 else host
    out = []
    for part in header.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            out.append({"name": k, "value": v, "domain": domain, "path": "/"})
    return out


class BrowserTier:
    """Tier 3: Playwright headless Chromium (imported lazily)."""

    def __init__(self, cfg: BrowserConfig, net: NetConfig):
        self.cfg = cfg
        self.net = net
        self._pw = None
        self._browser = None
        self._stealth = None
        self._lock = asyncio.Lock()

    async def _ensure(self):
        async with self._lock:
            if self._browser is not None:
                return
            try:
                from playwright.async_api import async_playwright  # type: ignore
            except Exception as exc:  # pragma: no cover
                raise RuntimeError("Playwright is not installed; tier 3 unavailable") from exc
            self._stealth = None
            try:  # playwright-stealth >= 2.0
                from playwright_stealth import Stealth  # type: ignore
                self._stealth = Stealth().apply_stealth_async
            except Exception:  # pragma: no cover
                try:  # playwright-stealth 1.x
                    from playwright_stealth import stealth_async  # type: ignore
                    self._stealth = stealth_async
                except Exception:
                    log.info("playwright-stealth not available; browser tier runs without it")
            self._pw = await async_playwright().start()
            args = ["--no-sandbox", "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage", *self.cfg.extra_args]
            launch = {"headless": self.cfg.headless, "args": args}
            if self.net.proxy:
                launch["proxy"] = {"server": self.net.proxy}
            self._browser = await self._pw.chromium.launch(**launch)

    async def fetch(self, url: str, *, headers: Optional[dict[str, str]] = None,
                    wait_selector: Optional[str] = None) -> tuple[int, str, str]:
        await self._ensure()
        headers = dict(headers or {})
        cookie = headers.pop("Cookie", "")
        headers.pop("X-Wait-Selector", None)
        ctx = await self._browser.new_context(user_agent=self.net.user_agent,
                                              locale="ja-JP",
                                              extra_http_headers=headers)
        if cookie:
            await ctx.add_cookies(_cookies_for(url, cookie))
        page = await ctx.new_page()
        try:
            if self._stealth:
                await self._stealth(page)
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if wait_selector:
                try:
                    await page.wait_for_selector(wait_selector, timeout=20000)
                except Exception:
                    pass
            await page.wait_for_timeout(int(self.cfg.settle * 1000))
            html = await page.content()
            status = resp.status if resp is not None else 200
            return status, html, page.url
        finally:
            await ctx.close()

    async def aclose(self) -> None:
        if self._browser is not None:
            try:
                await self._browser.close()
            finally:
                await self._pw.stop()
            self._browser = None
            self._pw = None


class Fetcher:
    """Runs a provider fetch, escalating tiers on challenge."""

    def __init__(self, http: HttpClient, cfg: NetConfig, browser_cfg: BrowserConfig,
                 *, use_browser: bool = True):
        self.http = http
        self.cfg = cfg
        self.browser = BrowserTier(browser_cfg, cfg) if (use_browser and browser_cfg.enabled) else None
        self.tier_log: dict[str, dict[str, int]] = {}

    def _record(self, provider: str, tier: int, verdict: Verdict) -> None:
        d = self.tier_log.setdefault(provider, {})
        key = f"t{tier}:{verdict.value}"
        d[key] = d.get(key, 0) + 1

    async def get_page(self, provider: str, url: str, *,
                       challenge_markers: tuple[str, ...],
                       geo_markers: tuple[str, ...] = (),
                       headers: Optional[dict[str, str]] = None,
                       params: Optional[dict] = None,
                       allow_browser: bool = True,
                       wait_selector: Optional[str] = None
                       ) -> tuple[Verdict, bytes, str, int]:
        """Fetch a page through the ladder. Returns
        ``(verdict, body, final_url, tier)``."""
        verdict = Verdict.ERROR
        body, final = b"", url
        for tier in (1, 2):
            try:
                resp = await self.http.get(provider, url, headers=headers, params=params)
                body, final = resp.content, str(resp.url)
                verdict = classify(resp.status_code, final, body,
                                   challenge_markers=challenge_markers,
                                   geo_markers=geo_markers)
            except Exception as exc:  # network error
                log.info("%s tier %d network error for %s: %s", provider, tier, url, exc)
                verdict = Verdict.SOFT_BLOCK
            self._record(provider, tier, verdict)
            if verdict in (Verdict.SUCCESS, Verdict.NOT_FOUND, Verdict.GEO_BLOCK):
                return verdict, body, final, tier
            if verdict is Verdict.CHALLENGE:
                break                     # retrying plain HTTP will not help
            await asyncio.sleep(1.5 + tier)
        if allow_browser and self.browser is not None:
            try:
                status, html, final = await self.browser.fetch(
                    url, headers=headers, wait_selector=wait_selector)
                body = html.encode("utf-8", "ignore")
                verdict = classify(status, final, body,
                                   challenge_markers=challenge_markers,
                                   geo_markers=geo_markers)
                self._record(provider, 3, verdict)
                return verdict, body, final, 3
            except Exception as exc:  # pragma: no cover - network
                log.warning("browser tier failed for %s: %s", url, exc)
        return verdict, body, final, 2

    async def fetch(self, provider: str, url: str, *,
                    challenge_markers: tuple[str, ...],
                    geo_markers: tuple[str, ...] = (),
                    headers: Optional[dict[str, str]] = None,
                    params: Optional[dict] = None,
                    parse: Callable[[bytes, str], Optional[ProviderResult]],
                    canonical_id: str = "",
                    wait_selector: Optional[str] = None,
                    ) -> ProviderResult:
        """Fetch ``url`` and run the body through ``parse``."""
        verdict, body, final, tier = await self.get_page(
            provider, url, challenge_markers=challenge_markers,
            geo_markers=geo_markers, headers=headers, params=params,
            wait_selector=wait_selector)
        if verdict is Verdict.SUCCESS:
            try:
                result = parse(body, final)
            except Exception as exc:
                log.warning("%s parse error for %s: %s", provider, url, exc)
                result = None
            if result is not None:
                result.tier = tier
                return result
            return ProviderResult(verdict=Verdict.NOT_FOUND, canonical_id=canonical_id,
                                  error="page fetched but nothing parseable", tier=tier)
        if verdict is Verdict.GEO_BLOCK:
            log.warning("%s refuses this VPN exit country (%s) — pick a server in "
                        "the country this provider needs", provider, final)
        return ProviderResult(verdict=verdict, canonical_id=canonical_id,
                              error=f"{verdict.value} at {final}", tier=tier)

    async def aclose(self) -> None:
        if self.browser is not None:
            await self.browser.aclose()
        await self.http.aclose()
