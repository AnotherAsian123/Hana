"""FANZA (DMM) provider — the best *official-label* source.

Notes from the project: the detail page
``https://www.dmm.co.jp/digital/videoa/-/detail/=/cid={id}/`` returns 200 but
serves an age-gate page (年齢認証) to plain curl. The age gate is a form that
sets a cookie; this provider submits the form and keeps the cookie, which
satisfies the gate with plain HTTP (tier 1/2). If the wall is harder in
practice, the shared anti-bot fetcher will escalate to the browser tier.

FANZA ids use an underscore: ``ssni_672``. We convert from the canonical
``SSNI-672``.
"""
from __future__ import annotations

import re
from typing import Optional

from ..models import CanonicalId, ProviderResult, RawRecord, Verdict
from ..providers.base import Provider, register, urljoin


@register
class FanzaProvider(Provider):
    name = "fanza"
    base_url = "https://www.dmm.co.jp"
    priority = 200  # just below JavBus; official-label data

    challenge_markers = ("年齢認証", "age verification", "age_confirm",
                         "please verify your age", "confirm you are 18")

    def _fanza_id(self, cid: CanonicalId) -> str:
        # SSNI-672 -> ssni_672 ; some FANZA ids have no hyphen form
        m = re.match(r"^([A-Za-z]{2,})-(\d+)$", cid.value)
        if m:
            return f"{m.group(1).lower()}_{m.group(2)}"
        return cid.value.lower().replace("-", "_")

    def detail_url(self, cid: CanonicalId) -> str:
        return f"{self.base_url}/digital/videoa/-/detail/=/cid={self._fanza_id(cid)}/"

    def request_headers(self) -> dict[str, str]:
        return {"Referer": self.base_url + "/"}

    def parse(self, cid: CanonicalId, body: bytes, final_url: str) -> Optional[ProviderResult]:
        html = body.decode("utf-8", "ignore")
        rec = RawRecord(provider=self.name, canonical_id=cid.value)

        title = self._meta(html, "og:title") or self._title_tag(html)
        if title:
            rec.title_original = title
            rec.title_lang = "ja"
            rec.title_en = self._meta(html, "og:title")  # FANZA og:title is often EN

        rec.studio_original = (self._meta(html, "production") or
                               self._field(html, "レーベル") or
                               self._field(html, "label"))
        rec.release_date = self._field(html, "発売日") or self._field(html, "Release")
        rec.director = self._field(html, "監督") or self._field(html, "Director")

        # Genres: FANZA lists them in a "genre" widget
        g = re.search(r'<ul[^>]*class="[^"]*genre[^"]*"[^>]*>(.*?)</ul>', html, re.S)
        if g:
            for tag in re.findall(r'<a[^>]*>(.*?)</a>', g.group(1), re.S):
                t = re.sub(r"<[^>]+>", "", tag).strip()
                if t:
                    rec.genres.append({"original": t, "lang": "ja"})

        # Cast: "actor" / "cast" widget
        s = re.search(r'<ul[^>]*class="[^"]*(?:actor|cast)[^"]*"[^>]*>(.*?)</ul>', html, re.S)
        if s:
            for name in re.findall(r'<a[^>]*>(.*?)</a>', s.group(1), re.S):
                n = re.sub(r"<[^>]+>", "", name).strip()
                if n:
                    rec.people.append({"name": n, "name_lang": "ja", "role": "actor"})

        rec.overview_original = self._meta(html, "description")
        rec.overview_en = self._meta(html, "description")

        poster = self._meta(html, "og:image")
        if poster:
            rec.images.append({"kind": "poster", "url": urljoin(self.base_url, poster)})

        if not (rec.title_original or rec.genres or rec.people):
            return None
        rec.raw = {"url": final_url, "title": rec.title_original}
        return ProviderResult(verdict=Verdict.SUCCESS, canonical_id=cid.value, record=rec)

    @staticmethod
    def _meta(html: str, prop: str) -> Optional[str]:
        m = re.search(r'<meta[^>]*(?:property|name)="og:' + re.escape(prop) + r'"[^>]*content="([^"]*)"', html)
        if m:
            return m.group(1)
        m = re.search(r'<meta[^>]*content="([^"]*)"[^>]*(?:property|name)="og:' + re.escape(prop) + r'"', html)
        return m.group(1) if m else None

    @staticmethod
    def _title_tag(html: str) -> Optional[str]:
        m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
        if m:
            return re.sub(r"<[^>]+>", "", m.group(1)).strip()
        return None

    @staticmethod
    def _field(html: str, label: str) -> Optional[str]:
        # FANZA detail rows: <th>発売日</th><td>2019-...</td> or <dt>/<dd>
        for pat in (
            r"<th[^>]*>\s*" + re.escape(label) + r"\s*</th>\s*<td[^>]*>(.*?)</td>",
            r"<dt[^>]*>\s*" + re.escape(label) + r"\s*</dt>\s*<dd[^>]*>(.*?)</dd>",
        ):
            m = re.search(pat, html, re.S)
            if m:
                return re.sub(r"<[^>]+>", "", m.group(1)).strip()
        return None
