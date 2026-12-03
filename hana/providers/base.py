"""Provider base class, registry and shared parsing helpers.

A :class:`Provider` turns a canonical ID into a :class:`ProviderResult` for
one source. Providers are adapters: they build request URLs and parse
responses into a :class:`~hana.models.RawRecord`. Anti-bot escalation
is shared and lives in :class:`~hana.antibot.Fetcher`.
"""
from __future__ import annotations

import html as htmllib
import logging
import re
from typing import TYPE_CHECKING, Callable, Optional
from urllib.parse import urljoin as _urljoin

from ..antibot import Fetcher
from ..models import CanonicalId, ProviderResult, RawRecord, Verdict

if TYPE_CHECKING:  # pragma: no cover
    from ..config import ProvidersConfig

log = logging.getLogger("hana.provider")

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
    #: case-insensitive substrings that mean "anti-bot challenge"
    challenge_markers: tuple[str, ...] = ()
    #: substrings (URL or body) that mean "not available in your country"
    geo_markers: tuple[str, ...] = ()
    #: CSS selector the browser tier waits for
    wait_selector: Optional[str] = None
    #: substrings a genuine search page contains (results or "no results");
    #: anything else is treated as a wall and the ladder escalates
    search_expect: tuple[str, ...] = ()

    def __init__(self, fetcher: Fetcher, settings: Optional["ProvidersConfig"] = None):
        self.fetcher = fetcher
        self.settings = settings

    # ---- capability ---------------------------------------------------

    def supports(self, cid: CanonicalId) -> bool:
        """Return False to skip ids this source never has (saves requests)."""
        return True

    def detail_url(self, cid: CanonicalId) -> Optional[str]:
        return None

    def search_url(self, cid: CanonicalId) -> Optional[str]:
        return None

    # ---- fetch --------------------------------------------------------

    async def fetch(self, cid: CanonicalId) -> ProviderResult:
        """Default flow: detail URL first, then search -> detail."""
        if not self.supports(cid):
            return ProviderResult(verdict=Verdict.NOT_FOUND, canonical_id=cid.value,
                                  error="id family not served by this provider")
        res: Optional[ProviderResult] = None
        url = self.detail_url(cid)
        if url is not None:
            res = await self._fetch_url(cid, url)
            if res.ok or res.verdict is Verdict.GEO_BLOCK:
                return res
        surl = self.search_url(cid)
        if surl is not None:
            sres = await self._fetch_via_search(cid, surl)
            if sres.ok or res is None:
                return sres
        return res or ProviderResult(verdict=Verdict.NOT_FOUND, canonical_id=cid.value)

    async def _fetch_url(self, cid: CanonicalId, url: str) -> ProviderResult:
        parse: Callable = lambda body, final: self.parse(cid, body, final)
        return await self.fetcher.fetch(
            self.name, url,
            challenge_markers=self.challenge_markers,
            geo_markers=self.geo_markers,
            headers=self.request_headers(),
            parse=parse, canonical_id=cid.value,
            wait_selector=self.wait_selector)

    async def _fetch_via_search(self, cid: CanonicalId, search_url: str) -> ProviderResult:
        verdict, body, final, tier = await self.fetcher.get_page(
            self.name, search_url,
            challenge_markers=self.challenge_markers,
            geo_markers=self.geo_markers,
            headers=self.request_headers(),
            expect=self.search_expect)
        if verdict is not Verdict.SUCCESS:
            return ProviderResult(verdict=verdict, canonical_id=cid.value,
                                  error=f"search {verdict.value}", tier=tier)
        detail = self.extract_detail_link(cid, body.decode("utf-8", "ignore"), final)
        if not detail:
            return ProviderResult(verdict=Verdict.NOT_FOUND, canonical_id=cid.value,
                                  error="no search hit")
        return await self._fetch_url(cid, detail)

    # ---- overrides ----------------------------------------------------

    def request_headers(self) -> dict[str, str]:
        return {}

    def parse(self, cid: CanonicalId, body: bytes, final_url: str
              ) -> Optional[ProviderResult]:
        raise NotImplementedError

    def extract_detail_link(self, cid: CanonicalId, html: str, page_url: str) -> Optional[str]:
        """Default: first href whose alphanumerics contain the id's."""
        want = compact(cid.value)
        for m in re.finditer(r'href="([^"#]+)"', html):
            href = htmllib.unescape(m.group(1))
            if want in compact(href):
                return _urljoin(page_url or self.base_url, href)
        return None

    def ok(self, cid: CanonicalId, rec: RawRecord, final_url: str,
           extra_raw: Optional[dict] = None) -> ProviderResult:
        rec.raw = {"url": final_url, **(extra_raw or {})}
        return ProviderResult(verdict=Verdict.SUCCESS, canonical_id=cid.value, record=rec)


# ---- shared helpers --------------------------------------------------------

def compact(s: str) -> str:
    """Lowercase alphanumerics only: ``SSNI-672`` -> ``ssni672``."""
    return re.sub(r"[^0-9a-z]", "", (s or "").lower())


def urljoin(base: str, path: str) -> str:
    if not path:
        return path
    if path.startswith("//"):
        return "https:" + path
    return _urljoin(base if base.endswith("/") else base + "/", path)


def clean_text(s: Optional[str]) -> str:
    if not s:
        return ""
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = htmllib.unescape(s).replace("　", " ").replace("\xa0", " ")
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n\s*", "\n", s)
    return s.strip()


def strip_id_prefix(title: str, cid: CanonicalId) -> str:
    """``SSNI-672 Some Title`` -> ``Some Title``."""
    if not title:
        return title
    pat = re.compile(r"^\s*[\[【(]?" + r"[-_ .]?".join(
        re.escape(ch) for ch in re.sub(r"[-_]", "", cid.value)) + r"[A-Z]*[\]】)]?\s*[-:：|]?\s*",
        re.I)
    out = pat.sub("", title, count=1).strip()
    return out or title.strip()


_DATE = re.compile(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})")


def iso_date(s: Optional[str]) -> Optional[str]:
    if not s:
        return None
    m = _DATE.search(s)
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    if not (1980 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31):
        return None
    return f"{y:04d}-{mo:02d}-{d:02d}"


def minutes(s: Optional[str]) -> Optional[str]:
    """``120分鐘`` / ``120 min`` / ``02:00:00`` / ``PT120M`` -> ``"120"``."""
    if not s:
        return None
    s = str(s)
    m = re.search(r"(\d{1,2}):(\d{2}):(\d{2})", s)
    if m:
        return str(int(m.group(1)) * 60 + int(m.group(2)))
    m = re.search(r"(\d{1,4})", s)
    if not m:
        return None
    v = int(m.group(1))
    if "sec" in s.lower() or v > 1000:   # seconds
        v = round(v / 60)
    return str(v) if v > 0 else None
