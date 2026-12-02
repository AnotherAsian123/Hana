"""FANZA (DMM) provider — the official source: best titles, plots and jackets.

Three layers, best first:

1. **Official DMM affiliate API** (``api.dmm.com/affiliate/v3/ItemList``) when
   ``dmm_api_id`` + ``dmm_affiliate_id`` are configured. Free to register,
   stable JSON, works from any country. Gives title, date, runtime, maker,
   label, series, director, actresses (+ kana reading), genres and jacket.
2. **HTML detail page** ``www.dmm.co.jp/digital/videoa/-/detail/=/cid={cid}/``
   with the ``age_check_done=1`` cookie. **Requires a Japanese VPN exit**:
   other countries are redirected to an area-error page, which is reported
   as GEO_BLOCK. Adds the plot (overview).
3. **Deterministic jacket URLs** on ``pics.dmm.co.jp`` built from the content
   id. These are served worldwide and are the highest-quality covers
   available for most censored titles (``{cid}pl.jpg`` = full jacket).

FANZA content ids are lowercase, zero-padded to 5 digits and sometimes carry
a numeric/label prefix: ``SSNI-672 -> ssni00672``, ``STAR-123 -> 1star00123``,
``h_1133ssni00672``. Ids are discovered via the API or the search page; the
padded guess is only the fallback.
"""
from __future__ import annotations

import re
from typing import Optional

from bs4 import BeautifulSoup

from ..models import CanonicalId, ProviderResult, RawRecord, Verdict
from .base import (Provider, clean_text, iso_date, minutes, register,
                   strip_id_prefix)

API = "https://api.dmm.com/affiliate/v3/ItemList"
PICS = "https://pics.dmm.co.jp"
AWS_PICS = "https://awsimgsrc.dmm.co.jp/pics_dig"


def guess_cid(cid: CanonicalId) -> Optional[str]:
    m = re.match(r"^(\d*)([A-Z]+)-(\d+)$", cid.value)
    if not m:
        return None
    prefix, letters, num = m.groups()
    return f"{prefix}{letters.lower()}{int(num):05d}"


def cid_matches(content_id: str, cid: CanonicalId) -> bool:
    """Does a FANZA content id (``1ssni00672``, ``h_1133ssni00672r``...)
    refer to this canonical id?"""
    m = re.match(r"^(\d*)([A-Z]+)-(\d+)$", cid.value)
    if not m:
        return False
    _p, letters, num = m.groups()
    pat = re.compile(r"(?:^|[0-9_])" + letters.lower() + r"0*" + str(int(num)) + r"[a-z]{0,2}$")
    return bool(pat.search((content_id or "").lower()))


def jacket_urls(content_id: str) -> list[dict]:
    """Candidate jacket URLs for a content id, best first."""
    c = content_id
    return [
        {"kind": "cover", "url": f"{AWS_PICS}/digital/video/{c}/{c}pl.jpg"},
        {"kind": "cover", "url": f"{PICS}/digital/video/{c}/{c}pl.jpg"},
        {"kind": "cover", "url": f"{PICS}/mono/movie/adult/{c}/{c}pl.jpg"},
        {"kind": "thumb", "url": f"{PICS}/digital/video/{c}/{c}ps.jpg"},
    ]


@register
class FanzaProvider(Provider):
    name = "fanza"
    base_url = "https://www.dmm.co.jp"
    challenge_markers = ("age_check", "年齢認証", "/age_check/")
    geo_markers = ("/error/area", "foreign", "not-available-in-your-region",
                   "お住まいの地域", "is not available in your country")
    wait_selector = "#title, h1"

    def supports(self, cid: CanonicalId) -> bool:
        # FANZA does not sell FC2 / Caribbean / 1pondo / HEYZO
        return guess_cid(cid) is not None

    def request_headers(self) -> dict[str, str]:
        return {"Cookie": "age_check_done=1; ckcy=1; cklg=ja",
                "Referer": self.base_url + "/"}

    # ---- entry ----------------------------------------------------------

    async def fetch(self, cid: CanonicalId) -> ProviderResult:
        if not self.supports(cid):
            return ProviderResult(verdict=Verdict.NOT_FOUND, canonical_id=cid.value,
                                  error="id family not on FANZA")
        api_rec: Optional[RawRecord] = None
        content_id: Optional[str] = None
        if self.settings and self.settings.dmm_api_id and self.settings.dmm_affiliate_id:
            api_rec, content_id = await self._from_api(cid)

        if content_id is None:
            content_id = await self._search_content_id(cid)
        content_id = content_id or guess_cid(cid)

        html_res = await self._fetch_url(cid, self._detail(content_id))
        html_rec = html_res.record if html_res.ok else None

        if api_rec is None and html_rec is None:
            # no metadata, but jackets are deterministic and served
            # worldwide: still contribute high-quality images
            if html_res.verdict is Verdict.GEO_BLOCK or content_id:
                rec = RawRecord(provider=self.name, canonical_id=cid.value)
                rec.images = [dict(i, optional=True) for i in jacket_urls(content_id)]
                res = self.ok(cid, rec, self._detail(content_id),
                              {"content_id": content_id, "images_only": True,
                               "html_verdict": html_res.verdict.value})
                res.error = f"images only (detail page: {html_res.verdict.value})"
                return res
            return html_res

        rec = api_rec or html_rec
        if api_rec is not None and html_rec is not None:
            rec = api_rec.merged(html_rec)   # API wins; HTML adds the plot
        rec.images = [*rec.images, *[dict(i, optional=True) for i in jacket_urls(content_id)]]
        return self.ok(cid, rec, self._detail(content_id), {"content_id": content_id})

    def _detail(self, content_id: str) -> str:
        return f"{self.base_url}/digital/videoa/-/detail/=/cid={content_id}/"

    # ---- official API ---------------------------------------------------

    async def _from_api(self, cid: CanonicalId) -> tuple[Optional[RawRecord], Optional[str]]:
        s = self.settings
        for service, floor in (("digital", "videoa"), ("digital", "videoc"), ("mono", "dvd")):
            params = {"api_id": s.dmm_api_id, "affiliate_id": s.dmm_affiliate_id,
                      "site": "FANZA", "service": service, "floor": floor,
                      "hits": 20, "keyword": cid.value, "output": "json"}
            try:
                r = await self.fetcher.http.get(self.name, API, params=params)
                data = r.json()
            except Exception:
                continue
            items = ((data or {}).get("result") or {}).get("items") or []
            for it in items:
                if cid_matches(it.get("content_id", ""), cid):
                    return self._rec_from_api(cid, it), it.get("content_id")
        return None, None

    def _rec_from_api(self, cid: CanonicalId, it: dict) -> RawRecord:
        rec = RawRecord(provider=self.name, canonical_id=cid.value)
        rec.title_original = strip_id_prefix(clean_text(it.get("title")), cid)
        rec.title_lang = "ja"
        rec.release_date = iso_date(it.get("date"))
        rec.runtime = minutes(it.get("volume"))
        info = it.get("iteminfo") or {}

        def names(key):
            return [clean_text(x.get("name")) for x in info.get(key) or [] if x.get("name")]

        rec.studio_original = (names("maker") or [None])[0]
        rec.label = (names("label") or [None])[0]
        rec.series = (names("series") or [None])[0]
        rec.director = (names("director") or [None])[0]
        for g in names("genre"):
            rec.genres.append({"original": g, "lang": "ja"})
        for a in info.get("actress") or []:
            if a.get("name"):
                rec.people.append({"name": clean_text(a["name"]), "name_lang": "ja",
                                   "reading": a.get("ruby") or None, "role": "actor"})
        for d in info.get("director") or []:
            if d.get("name"):
                rec.people.append({"name": clean_text(d["name"]), "name_lang": "ja",
                                   "reading": d.get("ruby") or None, "role": "director"})
        large = (it.get("imageURL") or {}).get("large")
        if large:
            rec.images.append({"kind": "cover", "url": large})
        samples = ((it.get("sampleImageURL") or {}).get("sample_l") or {}).get("image") or []
        for u in samples[:30]:
            if isinstance(u, str):
                rec.images.append({"kind": "sample", "url": u})
        return rec

    # ---- search for the real content id --------------------------------

    async def _search_content_id(self, cid: CanonicalId) -> Optional[str]:
        url = f"{self.base_url}/search/=/searchstr={cid.value.lower()}/limit=30/sort=ranking/"
        try:
            verdict, body, _final, _tier = await self.fetcher.get_page(
                self.name, url, challenge_markers=self.challenge_markers,
                geo_markers=self.geo_markers, headers=self.request_headers(),
                allow_browser=False)
        except Exception:
            return None
        if verdict is not Verdict.SUCCESS:
            return None
        html = body.decode("utf-8", "ignore")
        for m in re.finditer(r"(?:cid=|[?&]id=|/video/)([a-z0-9_]+)", html):
            if cid_matches(m.group(1), cid):
                return m.group(1)
        return None

    # ---- HTML detail page ---------------------------------------------

    def parse(self, cid: CanonicalId, body: bytes, final_url: str) -> Optional[ProviderResult]:
        html = body.decode("utf-8", "ignore")
        soup = BeautifulSoup(html, "lxml")
        rec = RawRecord(provider=self.name, canonical_id=cid.value)

        h1 = soup.select_one("h1#title") or soup.select_one("h1")
        og_title = soup.find("meta", attrs={"property": "og:title"})
        title = clean_text(h1.get_text()) if h1 else ""
        if not title and og_title:
            title = clean_text(og_title.get("content"))
        rec.title_original = strip_id_prefix(title, cid) or None
        rec.title_lang = "ja"

        rows: dict[str, object] = {}
        for tr in soup.select("table tr"):
            tds = tr.find_all("td")
            if len(tds) >= 2:
                key = clean_text(tds[0].get_text()).rstrip("：:").strip()
                rows[key] = tds[1]

        def txt(*keys):
            for k in keys:
                if k in rows:
                    v = clean_text(rows[k].get_text(" "))
                    if v and v not in ("----", "-"):
                        return v
            return None

        rec.release_date = iso_date(txt("配信開始日", "発売日", "商品発売日"))
        rec.runtime = minutes(txt("収録時間"))
        rec.director = txt("監督")
        rec.series = txt("シリーズ")
        rec.studio_original = txt("メーカー")
        rec.label = txt("レーベル")
        page_cid = txt("品番")
        if page_cid and not cid_matches(page_cid, cid):
            return None
        if "ジャンル" in rows:
            for a in rows["ジャンル"].find_all("a"):
                g = clean_text(a.get_text())
                if g:
                    rec.genres.append({"original": g, "lang": "ja"})
        performer = soup.select("#performer a") or (
            rows["出演者"].find_all("a") if "出演者" in rows else [])
        for a in performer:
            n = clean_text(a.get_text())
            if n and "▼" not in n and "すべて表示" not in n:
                rec.people.append({"name": n, "name_lang": "ja", "role": "actor"})
        if rec.director:
            rec.people.append({"name": rec.director, "name_lang": "ja", "role": "director"})

        desc = soup.select_one("div.mg-b20.lh4") or soup.select_one("div.mg-b20.lh4 p")
        if desc is not None:
            rec.overview_original = clean_text(desc.get_text("\n")).split("※")[0].strip() or None
        if not rec.overview_original:
            m = soup.find("meta", attrs={"property": "og:description"}) or \
                soup.find("meta", attrs={"name": "description"})
            if m and m.get("content"):
                rec.overview_original = clean_text(m["content"])
        pkg = soup.select_one('a[name="package-image"]') or soup.select_one("#sample-video a")
        if pkg is not None and pkg.get("href", "").endswith(".jpg"):
            rec.images.append({"kind": "cover", "url": pkg["href"]})

        if not rec.title_original:
            return None
        return self.ok(cid, rec, final_url)

