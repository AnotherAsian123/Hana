"""Anti-bot fallback ladder.

Each fetch returns a :class:`~hana.models.Verdict`. The fetcher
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
import re
from collections import deque
from typing import Callable, Optional
from urllib.parse import urlsplit

from .config import BrowserConfig, NetConfig
from .httpclient import HttpClient
from .models import ProviderResult, Verdict

log = logging.getLogger("hana.antibot")

TIER_NAMES = {1: "http", 2: "impersonate", 3: "browser", 4: "flaresolverr"}


_TITLE = re.compile(rb"<title[^>]*>(.*?)</title>", re.I | re.S)
# titles of generic bot-check pages (Cloudflare and friends)
_CHALLENGE_TITLES = ("just a moment", "attention required", "verify you are human",
                     "please wait", "checking your browser", "ddos-guard", "security check")


def page_snippet(body: bytes, n: int = 240) -> str:
    """First visible text of a page (for diagnostics)."""
    head = body[:4000].decode("utf-8", "replace")
    bad = sum(1 for c in head if c == "\ufffd" or (ord(c) < 32 and c not in "\r\n\t"))
    if head and bad / len(head) > 0.1:
        return f"<{len(body)} bytes of non-text data: compressed or binary?>"
    text = body[:60000].decode("utf-8", "ignore")
    text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:n]


def page_title(body: bytes) -> str:
    m = _TITLE.search(body[:20000])
    return m.group(1).decode("utf-8", "ignore").strip()[:200] if m else ""


def matched_marker(status_code: int, final_url: str, body: bytes,
                   challenge_markers: tuple[str, ...]) -> Optional[str]:
    """Which challenge sign fired (for diagnostics), or None.

    A 200 page counts as a challenge only when its *URL or title* says so:
    many normal pages embed Cloudflare's bot-detection script, so a word
    match anywhere in the body is not evidence of a wall. 403/429/503
    responses are checked against the page head as well.
    """
    url = final_url.lower()
    title = page_title(body).lower()
    for m in challenge_markers:
        ml = m.lower()
        if ml in url or (ml in title):
            return m
    for t in _CHALLENGE_TITLES:
        if t in title:
            return f"title:{t}"
    if status_code in (403, 429, 503):
        head = body[:8000].decode("utf-8", "ignore").lower()
        for m in challenge_markers + ("cf-chl", "cf_chl", "turnstile"):
            if m.lower() in head:
                return m
    return None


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
    hit = matched_marker(status_code, final_url, body, challenge_markers) is not None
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
                    wait_selector: Optional[str] = None,
                    proxy: Optional[str] = None) -> tuple[int, str, str]:
        await self._ensure()
        headers = dict(headers or {})
        cookie = headers.pop("Cookie", "")
        headers.pop("X-Wait-Selector", None)
        ctx_args: dict = {"user_agent": self.net.user_agent, "locale": "ja-JP",
                          "extra_http_headers": headers}
        if proxy:   # per-provider exit (e.g. JavDB via a non-Japanese Gluetun)
            ctx_args["proxy"] = {"server": proxy}
        ctx = await self._browser.new_context(**ctx_args)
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
        # last ladder trace per (provider, url) / per provider, for /v1/debug
        self.last_diag: dict[tuple[str, str], dict] = {}
        self.diag_log: dict[str, deque] = {}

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
                       wait_selector: Optional[str] = None,
                       expect: tuple[str, ...] = ()
                       ) -> tuple[Verdict, bytes, str, int]:
        """Fetch a page through the ladder. Returns
        ``(verdict, body, final_url, tier)``.

        1 http         httpx (+ one backoff retry on soft blocks)
        2 impersonate  curl_cffi with Chrome's TLS/HTTP2 fingerprint — gets
                       past most Cloudflare bot checks without a browser
        3 browser      headless Chromium (Playwright)
        4 flaresolverr FlareSolverr container, if ``net.flaresolverr_url``
        """
        trace: list[dict] = []
        diag = {"url": url, "tiers": trace}
        self.last_diag[(provider, url)] = diag
        if len(self.last_diag) > 500:
            self.last_diag.clear()
        self.diag_log.setdefault(provider, deque(maxlen=12)).append(diag)

        def note(tier: int, status: Optional[int], final: str, body: bytes, verdict: Verdict,
                 error: Optional[str] = None, headers_out: Optional[dict] = None) -> None:
            marker = matched_marker(status or 0, final, body, challenge_markers) if body else None
            if verdict is Verdict.CHALLENGE and marker is None and expect:
                marker = "unexpected-page"
            trace.append({"tier": tier, "via": TIER_NAMES.get(tier), "status": status,
                          "final_url": final, "title": page_title(body) if body else "",
                          "bytes": len(body or b""), "marker": marker, "verdict": verdict.value,
                          "snippet": page_snippet(body) if body else "",
                          **({"headers": headers_out} if headers_out else {}),
                          **({"error": error} if error else {})})
            self._record(provider, tier, verdict)

        def judge(status: int, final: str, body: bytes) -> Verdict:
            v = classify(status, final, body, challenge_markers=challenge_markers,
                         geo_markers=geo_markers)
            # a 200 that is not the page we asked for (no expected element):
            # treat as a wall so the ladder escalates instead of giving up
            if v is Verdict.SUCCESS and expect and not any(
                    e.encode() in body for e in expect):
                return Verdict.CHALLENGE
            return v

        done = (Verdict.SUCCESS, Verdict.NOT_FOUND, Verdict.GEO_BLOCK)
        verdict = Verdict.ERROR
        body, final = b"", url
        for attempt in (1, 2):
            try:
                resp = await self.http.get(provider, url, headers=headers, params=params)
                body, final = resp.content, str(resp.url)
                verdict = judge(resp.status_code, final, body)
                hdrs = {k: resp.headers.get(k) for k in ("content-type", "content-encoding",
                                                          "server", "cf-ray", "location")
                        if resp.headers.get(k)} if getattr(resp, "headers", None) is not None else None
                note(1, resp.status_code, final, body, verdict, headers_out=hdrs)
            except Exception as exc:  # network error
                verdict = Verdict.SOFT_BLOCK
                note(1, None, url, b"", verdict, str(exc))
            if verdict in done:
                return verdict, body, final, 1
            if verdict is Verdict.CHALLENGE or attempt == 2:
                break
            await asyncio.sleep(2.5)

        # tier 2: browser-grade TLS fingerprint
        if self.http.can_impersonate:
            try:
                status, b2, f2 = await self.http.get_impersonate(provider, url, headers=headers,
                                                                 params=params)
                v2 = judge(status, f2, b2)
                note(2, status, f2, b2, v2)
                if v2 in done:
                    return v2, b2, f2, 2
                verdict, body, final = v2, b2, f2
            except Exception as exc:
                note(2, None, url, b"", Verdict.ERROR, str(exc))

        # tier 3: real (headless) browser
        if allow_browser and self.browser is not None:
            try:
                status, html, f3 = await self.browser.fetch(
                    url, headers=headers, wait_selector=wait_selector,
                    proxy=self.cfg.provider_proxies.get(provider) or None)
                b3 = html.encode("utf-8", "ignore")
                v3 = judge(status, f3, b3)
                note(3, status, f3, b3, v3)
                if v3 in done:
                    return v3, b3, f3, 3
                verdict, body, final = v3, b3, f3
            except Exception as exc:  # pragma: no cover - network
                note(3, None, url, b"", Verdict.ERROR, str(exc))
                log.warning("browser tier failed for %s: %s", url, exc)

        # tier 4: FlareSolverr
        if self.cfg.flaresolverr_url:
            try:
                status, b4, f4 = await self._flaresolverr(url, headers=headers, params=params)
                v4 = judge(status, f4, b4)
                note(4, status, f4, b4, v4)
                if v4 in done:
                    return v4, b4, f4, 4
                verdict, body, final = v4, b4, f4
            except Exception as exc:
                note(4, None, url, b"", Verdict.ERROR, str(exc))
                log.warning("flaresolverr failed for %s: %s", url, exc)
        return verdict, body, final, trace[-1]["tier"] if trace else 1

    async def _flaresolverr(self, url: str, *, headers: Optional[dict[str, str]] = None,
                            params: Optional[dict] = None) -> tuple[int, bytes, str]:
        from urllib.parse import urlencode
        if params:
            url = url + ("&" if "?" in url else "?") + urlencode(params)
        cookies = []
        for part in (headers or {}).get("Cookie", "").split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                cookies.append({"name": k, "value": v})
        payload = {"cmd": "request.get", "url": url, "maxTimeout": 60000,
                   **({"cookies": cookies} if cookies else {})}
        r = await self.http.post("flaresolverr", self.cfg.flaresolverr_url.rstrip("/") + "/v1",
                                 json=payload)
        data = r.json()
        sol = data.get("solution") or {}
        if data.get("status") != "ok":
            raise RuntimeError(data.get("message") or "flaresolverr error")
        return int(sol.get("status") or 200), (sol.get("response") or "").encode("utf-8"), \
            sol.get("url") or url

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
