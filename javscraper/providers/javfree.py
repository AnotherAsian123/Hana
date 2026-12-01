"""JavFree provider — FC2-PPV / FC2-DV aggregator (javfree.me).

From the MetaTube baseline: javfree.me, priority 993 in MetaTube's scheme.
It aggregates FC2-PPV (``fc2ppv-XXXXXXX``), FC2-DV (``fc2dv-XXXXXXX``) and a
few other series. The detail URL is ``/jav/{id}``; search is ``/?s={id}``.
"""
from __future__ import annotations

import re
from typing import Optional

from ..models import CanonicalId, ProviderResult, RawRecord, Verdict
from ..providers.base import Provider, register, urljoin


@register
class JavFreeProvider(Provider):
    name = "javfree"
    base_url = "https://www.javfree.me"
    priority = 300  # below JavBus/FANZA; covers the FC2 universe

    challenge_markers = ("captcha", "verify you are human", "unusual traffic")

    @staticmethod
    def _looks_like_fc2(raw: str) -> bool:
        return re.match(r"^(fc2[-_ ]?(ppv|dv)?[-_ ]?)?\d{5,8}$",
                        raw.strip().lower().replace(" ", "")) is not None

    def detail_url(self, cid: CanonicalId) -> Optional[str]:
        if self._looks_like_fc2(cid.value):
            return f"{self.base_url}/jav/{cid.value.lower()}"
        return None

    def search_url(self, cid: CanonicalId) -> Optional[str]:
        if self._looks_like_fc2(cid.value):
            return f"{self.base_url}/?s={cid.value}"
        return None

    def parse(self, cid: CanonicalId, body: bytes, final_url: str) -> Optional[ProviderResult]:
        html = body.decode("utf-8", "ignore")
        rec = RawRecord(provider=self.name, canonical_id=cid.value)

        title = self._meta(html, "og:title")
        if title:
            rec.title_original = title

        rec.studio_original = self._meta(html, "og:site_name") or "FC2"

        g = re.search(r'<ul[^>]*class="[^"]*genre[^"]*"[^>]*>(.*?)</ul>', html, re.S)
        if g:
            for tag in re.findall(r'<a[^>]*>(.*?)</a>', g.group(1), re.S):
                t = re.sub(r"<[^>]+>", "", tag).strip()
                if t:
                    rec.genres.append({"original": t, "lang": "en"})

        s = re.search(r'<ul[^>]*class="[^"]*actor[^"]*"[^>]*>(.*?)</ul>', html, re.S)
        if s:
            for name in re.findall(r'<a[^>]*>(.*?)</a>', s.group(1), re.S):
                n = re.sub(r"<[^>]+>", "", name).strip()
                if n:
                    rec.people.append({"name": n, "name_lang": "en", "role": "actor"})

        rec.overview_original = self._meta(html, "description")

        poster = self._meta(html, "og:image")
        if poster:
            rec.images.append({"kind": "poster", "url": urljoin(self.base_url, poster)})

        if not (rec.title_original or rec.genres):
            return None
        rec.raw = {"url": final_url, "title": rec.title_original}
        return ProviderResult(verdict=Verdict.SUCCESS, canonical_id=cid.value, record=rec)

    @staticmethod
    def _meta(html: str, prop: str) -> Optional[str]:
        m = re.search(r'<meta[^>]*property="og:' + re.escape(prop) + r'"[^>]*content="([^"]*)"', html)
        return m.group(1) if m else None
