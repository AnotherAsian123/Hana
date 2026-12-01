"""JavBus provider — the verified workhorse source.

From the project notes (verified 2026-11-24, plain curl):
  - Detail:  https://www.javbus.com/ja/{ID}
             needs cookies ``dv=1``, ``existmag=all``, ``age=verified`` + a
             Referer, else it 302-redirects to /doc/driver-verify.
  - Search:  https://www.javbus.com/ja/search/{keyword}
  - No JSON endpoint; the detail page is HTML with the title, 11 genre tags,
    the star name, and 品番 / 発売日 / 監督 fields.
  - Covers JP + CN localized titles.

JavBus detail pages also offer an English version (``/en/{ID}``) whose title
and summary are already translated — we fetch that as a cheap second pass for
free reference English text.
"""
from __future__ import annotations

import re
from typing import Optional

from ..models import CanonicalId, ProviderResult, RawRecord, Verdict
from ..providers.base import Provider, register, urljoin


@register
class JavBusProvider(Provider):
    name = "javbus"
    base_url = "https://www.javbus.com"
    priority = 100  # highest priority: verified, clean, bilingual

    challenge_markers = ("driver-verify", "please enable cookies", "are you a robot")

    # cookie gate found in the notes
    _COOKIES = "dv=1; existmag=all; age=verified"

    def request_headers(self) -> dict[str, str]:
        return {
            "Cookie": self._COOKIES,
            "Referer": self.base_url + "/",
        }

    def detail_url(self, cid: CanonicalId) -> str:
        return f"{self.base_url}/ja/{cid.value}"

    def search_url(self, cid: CanonicalId) -> str:
        return f"{self.base_url}/ja/search/{cid.value}"

    # ---- parse --------------------------------------------------------

    def parse(self, cid: CanonicalId, body: bytes, final_url: str) -> Optional[ProviderResult]:
        html = body.decode("utf-8", "ignore")
        rec = RawRecord(provider=self.name, canonical_id=cid.value)

        # Title: JavBus puts it in <h1 class="cover"> ... </h1> and in og:title
        title = self._og_title(html) or self._tag(html, r'<h1[^>]*class="cover"[^>]*>(.*?)</h1>')
        if title:
            rec.title_original = self._clean(title)

        # Studio / label: <h1 class="cover"> contains the studio link
        m = re.search(r'<h1[^>]*class="cover"[^>]*>\s*(?:<a[^>]*>)?(.*?)(?:</a>)?\s*</h1>', html, re.S)
        if m:
            studio = self._clean(re.sub(r"<[^>]+>", " ", m.group(1)))
            if studio:
                rec.studio_original = studio

        # Genres: <ul class="genre"><li><a ...>tag</a></li>...
        g = re.search(r'<ul[^>]*class="genre"[^>]*>(.*?)</ul>', html, re.S)
        if g:
            for tag in re.findall(r'<a[^>]*>(.*?)</a>', g.group(1), re.S):
                t = self._clean(tag)
                if t:
                    rec.genres.append({"original": t, "lang": "ja"})

        # Star(s): <ul class="star"><li><a ...>name</a></li>
        s = re.search(r'<ul[^>]*class="star"[^>]*>(.*?)</ul>', html, re.S)
        if s:
            for name in re.findall(r'<a[^>]*>(.*?)</a>', s.group(1), re.S):
                n = self._clean(name)
                if n:
                    rec.people.append({"name": n, "name_lang": "ja", "role": "actor"})

        # 品番 (item number), 発売日 (release date), 監督 (director), label
        kv = self._detail_table(html)
        rec.release_date = kv.get("発売日") or kv.get("发行日期") or kv.get("Release")
        rec.director = kv.get("監督") or kv.get("导演") or kv.get("Director")
        if kv.get("品番") or kv.get("番号") or kv.get("Code"):
            # 品番 is our canonical id; record it as an alias if it differs
            pass
        rec.label = kv.get("レーベル") or kv.get("制作") or rec.studio_original

        # Poster images
        poster = self._cover(html, "x_b.jpg") or self._cover(html, "x.jpg")
        if poster:
            rec.images.append({"kind": "poster", "url": urljoin(self.base_url, poster)})
        banner = self._cover(html, "x_big.jpg")
        if banner:
            rec.images.append({"kind": "banner", "url": urljoin(self.base_url, banner)})

        # Summary (JP) — JavBus embeds it as JSON in the page
        summary = self._summary(html)
        if summary:
            rec.overview_original = summary

        if not (rec.title_original or rec.genres or rec.people):
            return None
        rec.raw = {"url": final_url, "title": rec.title_original,
                   "genres": [g["original"] for g in rec.genres]}
        return ProviderResult(verdict=Verdict.SUCCESS, canonical_id=cid.value, record=rec)

    async def fetch(self, cid: CanonicalId) -> ProviderResult:
        """Override: after the JP detail page, fetch the /en/ page for free
        reference English title + summary."""
        res = await super().fetch(cid)
        if res.ok and res.record is not None:
            en = await self._fetch_english(cid)
            if en is not None:
                if en.get("title") and not res.record.title_en:
                    res.record.title_en = en["title"]
                if en.get("summary") and not res.record.overview_en:
                    res.record.overview_en = en["summary"]
        return res

    async def _fetch_english(self, cid: CanonicalId) -> Optional[dict]:
        url = f"{self.base_url}/en/{cid.value}"
        try:
            r = await self.fetcher.http.get(self.name, url, headers=self.request_headers())
        except Exception:
            return None
        if r.status_code != 200:
            return None
        html = r.text
        out: dict = {}
        t = self._og_title(html) or self._tag(html, r'<h1[^>]*class="cover"[^>]*>(.*?)</h1>')
        if t:
            out["title"] = self._clean(t)
        s = self._summary(html)
        if s:
            out["summary"] = s
        return out or None

    # ---- helpers ------------------------------------------------------

    @staticmethod
    def _tag(html: str, pattern: str) -> Optional[str]:
        m = re.search(pattern, html, re.S)
        return m.group(1) if m else None

    @staticmethod
    def _clean(s: str) -> str:
        s = re.sub(r"<[^>]+>", " ", s)
        s = s.replace("\u3000", " ")
        return re.sub(r"\s+", " ", s).strip()

    @staticmethod
    def _og_title(html: str) -> Optional[str]:
        m = re.search(r'<meta[^>]*property="og:title"[^>]*content="([^"]*)"', html)
        if m:
            return m.group(1)
        m = re.search(r'<meta[^>]*content="([^"]*)"[^>]*property="og:title"', html)
        return m.group(1) if m else None

    @staticmethod
    def _cover(html: str, suffix: str) -> Optional[str]:
        # JavBus covers live under /cover/{...}x_b.jpg etc.
        m = re.search(r'(https?://[^"\']+?/cover/[^"\']+' + re.escape(suffix) + r')', html)
        if m:
            return m.group(1)
        m = re.search(r'(/cover/[^"\']+' + re.escape(suffix) + r')', html)
        return m.group(1) if m else None

    @staticmethod
    def _detail_table(html: str) -> dict[str, str]:
        """Parse the detail table (品番 / 発売日 / 監督 ...) into a dict."""
        out: dict[str, str] = {}
        m = re.search(r'<table[^>]*class="detail"[^>]*>(.*?)</table>', html, re.S)
        if not m:
            return out
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S):
            label_m = re.search(r"<th[^>]*>(.*?)</th>", row, re.S)
            value_m = re.search(r"<td[^>]*>(.*?)</td>", row, re.S)
            if label_m and value_m:
                label = re.sub(r"<[^>]+>", "", label_m.group(1)).strip()
                value = re.sub(r"<[^>]+>", "", value_m.group(1)).strip()
                if label:
                    out[label] = value
        return out

    @staticmethod
    def _summary(html: str) -> Optional[str]:
        # JavBus embeds the description in a JSON block: "summary":"..."
        m = re.search(r'"summary"\s*:\s*"((?:[^"\\]|\\.)*)"', html)
        if m:
            s = m.group(1).encode("utf-8").decode("unicode_escape", "ignore")
            return s.strip()
        m = re.search(r'<p[^>]*class="summary"[^>]*>(.*?)</p>', html, re.S)
        if m:
            return re.sub(r"<[^>]+>", "", m.group(1)).strip()
        return None
