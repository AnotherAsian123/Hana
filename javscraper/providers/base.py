"""Provider base class and registry.

A :class:`Provider` turns a canonical ID into a :class:`ProviderResult` for
one source. Providers are *adapters*: they know how to build the request URL
for their source and how to parse the response into a
:class:`~javscraper.models.RawRecord`. The anti-bot escalation is shared and
lives in :class:`~javscraper.antibot.Fetcher`, so a provider just declares its
challenge markers and hands the body to ``parse``.
"""
from __future__ import annotations

import logging
from typing import Callable, Optional

from ..antibot import Fetcher
from ..models import CanonicalId, ProviderResult, RawRecord, Verdict

log = logging.getLogger("javscraper.provider")

_REGISTRY: dict[str, type["Provider"]] = {}


def register(cls: type["Provider"]) -> type["Provider"]:
    _REGISTRY[cls.name] = cls
    return cls


def available_providers() -> list[str]:
    return sorted(_REGISTRY)


def get_provider_class(name: str) -> Optional[type["Provider"]]:
    return _REGISTRY.get(name)


class Provider:
    #: unique source name
    name: str = "base"
    #: base URL for the source
    base_url: str = ""
    #: case-insensitive substrings that mean "this is an anti-bot challenge"
    challenge_markers: tuple[str, ...] = ()
    #: a lower number = higher priority when merging
    priority: int = 500

    def __init__(self, fetcher: Fetcher):
        self.fetcher = fetcher

    # ---- URL helpers (override per source) ----------------------------

    def detail_url(self, cid: CanonicalId) -> Optional[str]:
        """Return the detail URL for a canonical id, or ``None`` if this
        provider cannot look this id up directly."""
        return None

    def search_url(self, cid: CanonicalId) -> Optional[str]:
        """Return a search-results URL (for sources without a clean detail
        URL). Defaults to None."""
        return None

    # ---- fetch --------------------------------------------------------

    async def fetch(self, cid: CanonicalId) -> ProviderResult:
        """Fetch metadata for ``cid``, escalating anti-bot tiers as needed.

        Subclasses override :meth:`parse` and, where they have a direct detail
        URL, :meth:`detail_url`. The default flow is: try the detail URL, then
        fall back to a search URL and pick the first matching result.
        """
        res: Optional[ProviderResult] = None
        url = self.detail_url(cid)
        if url is not None:
            res = await self._fetch_url(cid, url)
            if res.ok or res.verdict is Verdict.NOT_FOUND:
                return res
        # fall back to search-based lookup
        surl = self.search_url(cid)
        if surl is not None:
            res = await self._fetch_via_search(cid, surl)
            if res.ok or res.verdict is Verdict.NOT_FOUND:
                return res
        if res is not None:
            return res
        return ProviderResult(verdict=Verdict.NOT_FOUND, canonical_id=cid.value)

    async def _fetch_url(self, cid: CanonicalId, url: str) -> ProviderResult:
        parse: Callable = lambda body, final: self.parse(cid, body, final)
        return await self.fetcher.fetch(
            self.name, url,
            challenge_markers=self.challenge_markers,
            headers=self.request_headers(),
            parse=parse)

    async def _fetch_via_search(self, cid: CanonicalId, search_url: str) -> ProviderResult:
        """GET the search page, find the detail link for our id, then fetch it."""
        from .antibot import classify
        resp = await self.fetcher.http.get(self.name, search_url,
                                           headers=self.request_headers())
        verdict = classify(resp.status_code, str(resp.url), resp.content,
                           challenge_markers=self.challenge_markers)
        if verdict is not Verdict.SUCCESS:
            return ProviderResult(verdict=verdict, canonical_id=cid.value)
        detail = self.extract_detail_link(cid, resp.text)
        if not detail:
            return ProviderResult(verdict=Verdict.NOT_FOUND, canonical_id=cid.value)
        return await self._fetch_url(cid, detail)

    # ---- overrides ----------------------------------------------------

    def request_headers(self) -> dict[str, str]:
        """Per-request headers (cookies, referer). Empty by default."""
        return {}

    def parse(self, cid: CanonicalId, body: bytes, final_url: str
              ) -> Optional[ProviderResult]:
        """Parse a successful response body into a RawRecord, or return None
        if there is nothing usable. Must set ``record.canonical_id``."""
        raise NotImplementedError

    def extract_detail_link(self, cid: CanonicalId, html: str) -> Optional[str]:
        """From a search-results page, return the absolute detail URL for
        ``cid`` (first match). Default: search for the id in hrefs."""
        import re
        low_id = cid.value.lower()
        # match hrefs containing the id (letters-digits), tolerant of the
        # number being embedded
        for m in re.finditer(r'href="([^"]+)"', html):
            href = m.group(1)
            if low_id.lower().replace("-", "") in re.sub(r"[^0-9a-z]", "", href.lower()):
                return href if href.startswith("http") else urljoin(self.base_url, href)
        return None


def urljoin(base: str, path: str) -> str:
    if path.startswith("http://") or path.startswith("https://"):
        return path
    if path.startswith("/"):
        return base.rstrip("/") + path
    return base.rstrip("/") + "/" + path
