"""JavDB provider — community-maintained credits, English tags, alias lists.

JavDB (javdb.com) matters most where the official sources are silent:
"amateur"-style labels (GESY, SIRO, 300MIUM, ...) are sold by FANZA without
an actress credit, but JavDB's users identify the performer. Its actor pages
also list every other stage name she has worked under, which feeds Hana's
people grouping.

Pages (English UI via ``locale=en``; age gate via the ``over18`` cookie):
  Search:  /search?q={ID}&f=all     -> div.movie-list a.box
                                        (.video-title strong == ID)
  Detail:  /v/{slug}
    h2.title strong.current-title        title (strong.origin-title if translated)
    img.video-cover                      jacket (~600 px wide)
    nav.movie-panel-info .panel-block    <strong>Label:</strong><span class="value">
       ID / Released Date / Duration / Director / Maker / Publisher /
       Series / Tags / Actor(s)   (Chinese UI: 番號 日期 時長 導演 片商 發行 系列 類別 演員)
    a.actor-female / a.actor-male        credits -> /actors/{slug}
    .preview-images a.tile-item          large scene shots
  Actor:   /actors/{slug}
    .actor-section-name                  "天馬唯, 天馬ゆい"   (names)
    .section-meta                        "上川星空, 戸田あおい, ..." (other names)
    .actor-avatar span.avatar            photo (background-image)

JavDB refuses some countries, **including Japan** (where FANZA needs you to
be); that is reported as GEO_BLOCK. Point this provider at a second Gluetun
in another country with ``HANA_PROXY_JAVDB`` / ``net.provider_proxies``.
"""
from __future__ import annotations

import re
from typing import Optional

from bs4 import BeautifulSoup

from ..models import CanonicalId, ProviderResult, RawRecord, Verdict, has_cjk
from .base import (Provider, clean_text, compact, iso_date, minutes, register,
                   strip_id_prefix, urljoin)

_LABELS = {
    "id": ("ID", "番號", "番号"),
    "release": ("Released Date", "Release Date", "日期"),
    "runtime": ("Duration", "時長", "时长"),
    "director": ("Director", "導演", "导演"),
    "studio": ("Maker", "片商"),
    "label": ("Publisher", "發行", "发行"),
    "series": ("Series", "系列"),
    "tags": ("Tags", "類別", "类别"),
    "actors": ("Actor(s)", "Actors", "演員", "演员"),
}
_URL_IN_STYLE = re.compile(r"url\(['\"]?([^'\")]+)['\"]?\)")
_SPLIT_NAMES = re.compile(r"\s*[,，、]\s*")


def parse_detail(html: str, page_url: str, base_url: str, *, include_male: bool = False) -> dict:
    soup = BeautifulSoup(html, "lxml")
    out: dict = {"fields": {}, "tags": [], "actors": [], "cover": None, "samples": []}
    h2 = soup.select_one("h2.title")
    if h2 is not None:
        cur = h2.select_one("strong.current-title")
        orig = h2.select_one("strong.origin-title, span.origin-title")
        out["title"] = clean_text((orig or cur or h2).get_text(" "))
        if orig is not None and cur is not None:
            out["title_translated"] = clean_text(cur.get_text(" "))
    img = soup.select_one("img.video-cover")
    if img is not None and img.get("src"):
        out["cover"] = urljoin(page_url or base_url, img["src"])
    for block in soup.select("nav.movie-panel-info .panel-block, .movie-panel-info .panel-block"):
        head = block.find("strong")
        value = block.select_one("span.value")
        if head is None or value is None:
            continue
        label = clean_text(head.get_text()).rstrip(":：").strip()
        key = next((k for k, names in _LABELS.items() if label in names), None)
        if key is None:
            continue
        if key == "tags":
            out["tags"] = [clean_text(a.get_text()) for a in value.find_all("a") if clean_text(a.get_text())]
        elif key == "actors":
            for a in value.find_all("a"):
                classes = a.get("class") or []
                female = "actor-female" in classes
                male = "actor-male" in classes
                sym = a.find_next_sibling("strong")
                if not (female or male) and sym is not None:   # older markup: ♀ / ♂ symbol
                    female = "female" in (sym.get("class") or []) or "♀" in sym.get_text()
                    male = "male" in (sym.get("class") or []) and not female
                if male and not include_male:
                    continue
                name = clean_text(a.get_text())
                if name:
                    out["actors"].append({"name": name, "url": urljoin(page_url or base_url, a.get("href") or ""),
                                          "female": female or not male})
        elif key == "director":
            out["fields"]["director"] = clean_text(value.get_text(" "))
        else:
            out["fields"][key] = clean_text(value.get_text(""))
    for a in soup.select(".preview-images a.tile-item"):
        href = a.get("href") or ""
        if href.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
            out["samples"].append(urljoin(page_url or base_url, href))
    return out


def parse_actor(html: str) -> dict:
    """Names, other names and photo from an actor page."""
    soup = BeautifulSoup(html, "lxml")
    names: list[str] = []
    sec = soup.select_one(".actor-section-name")
    if sec is not None:
        names += [n for n in _SPLIT_NAMES.split(clean_text(sec.get_text())) if n]
    for meta in soup.select(".section-meta"):
        text = clean_text(meta.get_text())
        if re.search(r"\d+\s*(movie|部|影片)", text, re.I):
            continue
        names += [n for n in _SPLIT_NAMES.split(text) if n and len(n) <= 30]
    photo = None
    av = soup.select_one(".actor-avatar span.avatar, .actor-avatar .avatar, span.avatar")
    if av is not None:
        m = _URL_IN_STYLE.search(av.get("style") or "")
        if m:
            photo = m.group(1)
    return {"names": list(dict.fromkeys(names)), "photo": photo}


@register
class JavDBProvider(Provider):
    name = "javdb"
    base_url = "https://javdb.com"
    challenge_markers = ("just a moment", "cf-chl", "challenge-platform", "/cdn-cgi/challenge",
                         "verify you are human")
    # JavDB refuses Japan (seen live on a Tokyo exit):
    # "Due to copyright restrictions, access to this site is prohibited in the
    #  country where your internet is located. 由於版權限制，本站禁止了你的網路所在國家的訪問。"
    geo_markers = ("access to this site is prohibited in the country",
                   "due to copyright restrictions", "由於版權限制", "由于版权限制",
                   "not available in your region", "not available in your country",
                   "unavailable in your region", "このサイトはお住まいの地域")
    wait_selector = ".movie-list, nav.movie-panel-info"
    search_expect = ("movie-list", "empty-message")
    max_actor_pages = 6

    def __init__(self, fetcher, settings=None):
        super().__init__(fetcher, settings)
        self._actor_cache: dict[str, dict] = {}

    def request_headers(self) -> dict[str, str]:
        return {"Cookie": "over18=1; locale=en", "Referer": self.base_url + "/",
                "Accept-Language": "en-US,en;q=0.8,ja;q=0.6"}

    def search_url(self, cid: CanonicalId) -> str:
        return f"{self.base_url}/search?q={cid.value}&f=all&locale=en"

    def extract_detail_link(self, cid: CanonicalId, html: str, page_url: str) -> Optional[str]:
        soup = BeautifulSoup(html, "lxml")
        want = compact(cid.value)
        for a in soup.select(".movie-list a.box, .movie-list .item a"):
            strong = a.select_one(".video-title strong")
            code = clean_text(strong.get_text()) if strong else ""
            if code and compact(code) == want:
                href = a.get("href") or ""
                return urljoin(self.base_url, href) + ("&" if "?" in href else "?") + "locale=en"
        return None

    def parse(self, cid: CanonicalId, body: bytes, final_url: str) -> Optional[ProviderResult]:
        d = parse_detail(body.decode("utf-8", "ignore"), final_url, self.base_url)
        page_id = d["fields"].get("id")
        if not d.get("title") or (page_id and compact(page_id) != compact(cid.value)):
            return None
        f = d["fields"]
        rec = RawRecord(provider=self.name, canonical_id=cid.value)
        title = strip_id_prefix(d["title"], cid)
        if has_cjk(title):
            rec.title_original, rec.title_lang = title, "ja"
        else:
            rec.title_en = title
        tr = d.get("title_translated")
        if tr and not has_cjk(tr):
            rec.title_en = rec.title_en or strip_id_prefix(tr, cid)
        rec.release_date = iso_date(f.get("release"))
        rec.runtime = minutes(f.get("runtime"))
        rec.director = f.get("director") or None
        rec.studio_original = f.get("studio") or None
        rec.label = f.get("label") or None
        rec.series = f.get("series") or None
        for t in d["tags"]:
            cjk = has_cjk(t)
            rec.genres.append({"original": t, "lang": "ja" if cjk else "en", **({} if cjk else {"en": t})})
        for a in d["actors"]:
            rec.people.append({"name": a["name"], "name_lang": "ja" if has_cjk(a["name"]) else "en",
                               "role": "actor", "javdb_actor": a["url"]})
        if rec.director:
            rec.people.append({"name": rec.director, "role": "director",
                               "name_lang": "ja" if has_cjk(rec.director) else "en"})
        ref = {"referer": self.base_url + "/"}
        if d["cover"]:
            rec.images.append({"kind": "cover", "url": d["cover"], **ref})
        for u in d["samples"][:30]:
            rec.images.append({"kind": "sample", "url": u, **ref})
        return self.ok(cid, rec, final_url, {"title": d["title"], "fields": f})

    async def fetch(self, cid: CanonicalId) -> ProviderResult:
        res = await super().fetch(cid)
        if not (res.ok and res.record is not None):
            return res
        # actor pages: every stage name + photo (cached per run)
        for p in [p for p in res.record.people if p.get("javdb_actor")][: self.max_actor_pages]:
            info = await self._actor(p["javdb_actor"])
            if not info:
                continue
            others = [n for n in info["names"] if n != p["name"]]
            if others:
                p["aliases"] = list(dict.fromkeys([*(p.get("aliases") or []), *others]))
            if info.get("photo"):
                p["image"] = info["photo"]
                p["image_referer"] = self.base_url + "/"
        return res

    async def _actor(self, url: str) -> Optional[dict]:
        if url in self._actor_cache:
            return self._actor_cache[url]
        try:
            verdict, body, _final, _tier = await self.fetcher.get_page(
                self.name, url + ("&" if "?" in url else "?") + "locale=en",
                challenge_markers=self.challenge_markers, geo_markers=self.geo_markers,
                headers=self.request_headers(), allow_browser=False)
        except Exception:
            return None
        if verdict is not Verdict.SUCCESS:
            return None
        info = parse_actor(body.decode("utf-8", "ignore"))
        if len(self._actor_cache) > 2000:
            self._actor_cache.clear()
        self._actor_cache[url] = info
        return info
