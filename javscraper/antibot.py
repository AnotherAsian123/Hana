"""Anti-bot fallback ladder.

Each fetch returns a :class:`~javscraper.models.Verdict`. The fetcher
escalates tiers only when it needs to:

  1.  HTTP + cookies + UA + referer          (cheap; covers JavBus, FANZA)
  2.  session retry with backoff             (soft blocks, transient 429s)
  3.  Playwright headless browser -stealth   (JS challenge / redirect)
  4.  FlareSolverr sidecar                   (hard Cloudflare)

The tier outcome is logged per domain so you can see where the wall actually
sits and decide where to invest. The HTTP tiers live here; the browser tier is
a thin, optional dependency (imported lazily so the scraper still runs without
Playwright installed).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Optional

from .config import BrowserConfig, NetConfig
from .httpclient import HttpClient
from .models import ProviderResult, Verdict

log = logging.getLogger("javscraper.anti-bot")

# tier -> name, for logging
TIER_NAMES = {1: "http", 2: "backoff", 3: "browser", 4: "flaresolverr"}


def classify(status_code: int, final_url: str, body: bytes, *,
             challenge_markers: tuple[str, ...]) -> Verdict:
    """Turn a raw HTTP outcome into a :class:`Verdict`.

    ``challenge_markers`` are case-insensitive substrings that indicate a
    JS/anti-bot challenge page (e.g. ``"js="``, ``"just a moment"``,
    ``"driver-verify"``).
    """
    if status_code == 404:
        return Verdict.NOT_FOUND
    if status_code in (403, 429, 503):
        # 403/503 *with* a marker is a challenge, otherwise a soft block
        low = body[:4000].decode("utf-8", "ignore").lower()
        if any(m.lower() in low for m in challenge_markers) or \
           any(m.lower() in final_url.lower() for m in challenge_markers):
            return Verdict.CHALLENGE
        return Verdict.SOFT_BLOCK
    if status_code == 302:  # follow_redirects=True rarely surfaces this
        return Verdict.SOFT_BLOCK
    if status_code >= 500:
        return Verdict.SOFT_BLOCK
    low = body[:4000].decode("utf-8", "ignore").lower()
    if any(m.lower() in low for m in challenge_markers) or \
       any(m.lower() in final_url.lower() for m in challenge_markers):
        return Verdict.CHALLENGE
    return Verdict.SUCCESS


class BrowserTier:
    """Tier 3: Playwright headless browser (optionally -stealth).

    Loaded lazily so the rest of the scraper works when Playwright is not
    installed. ``fetch`` takes a URL, loads it, waits for the page to settle,
    and returns ``(status, html)``.
    """

    def __init__(self, cfg: BrowserConfig):
        self.cfg = cfg
        self._pw = None
        self._browser = None

    async def _ensure(self):
        if self._browser is not None:
            return
        try:
            from playwright.async_api import async_playwright  # type: ignore
        except Exception as exc:  # pragma: no cover
            raise RuntimeError("Playwright is not installed; tier 3 unavailable") from exc
        try:
            from playwright_stealth import stealth_async  # type: ignore
            self._stealth = stealth_async
        except Exception:  # pragma: no cover - stealth optional
            self._stealth = None
        self._pw = await async_playwright().start()
        launch_args = ["--no-sandbox", "--disable-blink-features=AutomationControlled"]
        launch_args += self.cfg.extra_args
        self._browser = await self._pw.chromium.launch(
            headless=self.cfg.headless, args=launch_args)

    async def fetch(self, url: str, *,
                    wait_selector: Optional[str] = None) -> tuple[int, str]:
        await self._ensure()
        ctx = await self._browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/120.0 Safari/537.36")
        page = await ctx.new_page()
        try:
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if self._stealth:
                await self._stealth(page)
            if wait_selector:
                await page.wait_for_selector(wait_selector, timeout=20000)
            await page.wait_for_timeout(int(self.cfg.settle * 1000))
            html = await page.content()
            status = resp.status if resp is not None else 200
            return status, html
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
    """Runs a provider's HTTP fetch, escalating tiers on challenge."""

    def __init__(self, http: HttpClient, cfg: NetConfig, browser_cfg: BrowserConfig,
                 *, use_browser: bool = True,
                 flaresolverr_url: Optional[str] = None):
        self.http = http
        self.cfg = cfg
        self.browser = BrowserTier(browser_cfg) if use_browser else None
        self.use_browser = use_browser
        self.flaresolverr_url = flaresolverr_url
        self.tier_log: dict[str, dict[str, int]] = {}

    def _record(self, provider: str, tier: int, verdict: Verdict) -> None:
        d = self.tier_log.setdefault(provider, {})
        key = f"t{tier}:{verdict.value}"
        d[key] = d.get(key, 0) + 1

    async def fetch(self, provider: str, url: str, *,
                    challenge_markers: tuple[str, ...],
                    headers: Optional[dict[str, str]] = None,
                    params: Optional[dict] = None,
                    parse: Callable[[bytes, str], Optional[ProviderResult]]
                    ) -> ProviderResult:
        """Fetch ``url`` and run it through ``parse``.

        ``parse`` receives ``(body_bytes, final_url)`` and returns a
        ``ProviderResult`` on success (verdict SUCCESS) or ``None`` to signal
        "couldn't parse, treat as a failure". Escalation to the browser tier
        happens when the HTTP tier reports a challenge.
        """
        result: Optional[ProviderResult] = None
        for tier in (1, 2):
            resp = await self.http.get(provider, url, headers=headers, params=params)
            verdict = classify(resp.status_code, str(resp.url), resp.content,
                               challenge_markers=challenge_markers)
            self._record(provider, tier, verdict)
            if verdict is Verdict.SUCCESS:
                result = parse(resp.content, str(resp.url))
                if result is not None:
                    result.tier = tier
                    return result
                # parsed as success status but no usable data
                result = ProviderResult(verdict=verdict, canonical_id="",
                                        error="no parseable data")
                result.tier = tier
                return result
            if verdict is Verdict.NOT_FOUND:
                return ProviderResult(verdict=verdict, canonical_id="",
                                      tier=tier)
            # SOFT_BLOCK: one retry with backoff, then fall through
            if tier == 1:
                await asyncio.sleep(1.5)
        # escalate to browser tier on a challenge (or repeated soft block)
        if self.browser is not None:
            try:
                status, html = await self.browser.fetch(
                    url,
                    wait_selector=(headers or {}).get("X-Wait-Selector"))
                verdict = classify(status, url, html.encode("utf-8", "ignore"),
                                   challenge_markers=challenge_markers)
                self._record(provider, 3, verdict)
                if verdict is Verdict.SUCCESS:
                    result = parse(html.encode("utf-8", "ignore"), url)
                    if result is not None:
                        result.tier = 3
                        return result
            except Exception as exc:  # pragma: no cover - network
                log.warning("browser tier failed for %s: %s", url, exc)
        return result or ProviderResult(verdict=Verdict.ERROR, canonical_id="",
                                        error="all tiers failed")

    async def aclose(self) -> None:
        if self.browser is not None:
            await self.browser.aclose()
        await self.http.aclose()
